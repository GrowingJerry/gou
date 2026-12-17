from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import fakeredis
from django.core.cache import cache
from django.http import JsonResponse
from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import path

from apps.core.login_throttle import LoginThrottle


def login_stub(request):
    throttle = LoginThrottle(request, request.POST['username'])
    retry = throttle.check()
    if retry:
        response = JsonResponse({'message': '登录尝试过于频繁，请稍后重试'}, status=429)
        response['Retry-After'] = str(retry)
        return response
    if request.POST['password'] != 'correct':
        throttle.record_failure()
        return JsonResponse({'message': '密码错误'}, status=400)
    return JsonResponse({'message': 'Login success'})


urlpatterns = [path('login/', login_stub)]


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
class LoginThrottleAPITest(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = get_user_model().objects.create_user('api-throttle', password='correct-password')
        self.url = '/api/v1/auth/login/'

    def login(self, client=None, username='api-throttle', password='correct-password', ip='192.0.2.1'):
        return (client or self.client).post(self.url, {'username': username, 'password': password},
                                          content_type='application/json', REMOTE_ADDR=ip)

    def test_five_failures_lock_other_client_correct_password_until_expiry(self):
        with patch('apps.core.login_throttle.time.time', return_value=1000):
            for _ in range(5):
                self.assertEqual(self.login(password='wrong').status_code, 400)
            with patch('apps.core.views.authenticate') as authenticate:
                response = self.login(Client())
            authenticate.assert_not_called()
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response['Retry-After'], '900')
        with patch('apps.core.login_throttle.time.time', return_value=1901):
            self.assertEqual(self.login(Client()).status_code, 200)

    def test_account_lock_survives_ip_rotation(self):
        for index in range(5):
            self.assertEqual(self.login(password='wrong', ip=f'192.0.2.{index + 1}').status_code, 400)
        self.assertEqual(self.login(Client(), ip='198.51.100.1').status_code, 429)

    def test_ip_lock_survives_unknown_account_rotation(self):
        for index in range(5):
            self.assertEqual(self.login(username=f'unknown-{index}').status_code, 400)
        self.assertEqual(self.login(Client()).status_code, 429)
        self.assertEqual(self.login(Client(), ip='198.51.100.1').status_code, 200)

    def test_successes_do_not_reset_attempt_budget(self):
        for _ in range(5):
            self.assertEqual(self.login(Client()).status_code, 200)
        self.assertEqual(self.login(Client()).status_code, 429)

    def test_cache_failure_denies_authentication_with_service_unavailable(self):
        with patch('apps.core.login_throttle.cache.get', side_effect=ConnectionError), patch(
            'apps.core.views.authenticate',
        ) as authenticate:
            self.assertEqual(self.login().status_code, 503)
        authenticate.assert_not_called()

    def test_cache_failure_when_counting_failure_or_rechecking_lock_returns_503(self):
        with patch('apps.core.login_throttle.LoginThrottle.record_failure', side_effect=ConnectionError):
            self.assertEqual(self.login(username='unknown').status_code, 503)
            self.assertEqual(self.login(password='wrong').status_code, 503)
        with patch('apps.core.login_throttle.LoginThrottle.retry_after', side_effect=[0, 0, ConnectionError]):
            self.assertEqual(self.login().status_code, 503)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_lock_created_during_authentication_prevents_login(self):
        with patch('apps.core.login_throttle.LoginThrottle.retry_after', side_effect=[0, 0, 900]):
            response = self.login()
        self.assertEqual(response.status_code, 429)
        self.assertNotIn('_auth_user_id', self.client.session)



@override_settings(
    ROOT_URLCONF=__name__,
    CACHES={'default': {
        'BACKEND': 'django.core.cache.backends.redis.RedisCache',
        'LOCATION': 'redis://test-only.invalid/15',
    }},
)
class LoginThrottleTest(SimpleTestCase):
    def setUp(self):
        self.redis = fakeredis.FakeRedis(server=fakeredis.FakeServer())
        self.client_patch = patch(
            'django.core.cache.backends.redis.RedisCacheClient.get_client',
            return_value=self.redis,
        )
        self.client_patch.start()
        self.addCleanup(self.client_patch.stop)
        self.addCleanup(self.redis.close)
        self.factory = RequestFactory()

    def throttle(self, username='alice', ip='192.0.2.1', **headers):
        return LoginThrottle(self.factory.post('/', REMOTE_ADDR=ip, **headers), username)

    def fail_five(self, username='alice', ip='192.0.2.1'):
        for _ in range(5):
            throttle = self.throttle(username, ip)
            self.assertEqual(throttle.check(), 0)
            throttle.record_failure()

    def test_five_attempts_allowed_sixth_denied(self):
        for _ in range(5):
            self.assertEqual(self.throttle().check(), 0)
        self.assertEqual(self.throttle().check(), 60)
        self.assertEqual(self.throttle().retry_after(), 0)

    def test_attempt_window_expires(self):
        with patch('time.time', return_value=1000):
            for _ in range(5):
                self.assertEqual(self.throttle().check(), 0)
            self.assertEqual(self.throttle().check(), 60)
        with patch('time.time', return_value=1061):
            self.assertEqual(self.throttle().check(), 0)

    def test_fifth_failure_locks_for_fifteen_minutes(self):
        with patch('time.time', return_value=1000):
            self.fail_five()
            self.assertEqual(self.throttle().check(), 900)
        with patch('time.time', return_value=1061):
            self.assertEqual(self.throttle().check(), 839)
        with patch('time.time', return_value=1901):
            self.assertEqual(self.throttle().check(), 0)

    def test_failure_window_expires_before_fifth_failure(self):
        with patch('time.time', return_value=1000):
            for _ in range(4):
                self.assertEqual(self.throttle().check(), 0)
                self.throttle().record_failure()
        with patch('time.time', return_value=1061):
            self.assertEqual(self.throttle().check(), 0)
            self.throttle().record_failure()
            self.assertEqual(self.throttle().retry_after(), 0)

    def test_account_lock_survives_ip_rotation(self):
        for number in range(5):
            throttle = self.throttle(ip=f'192.0.2.{number + 1}')
            self.assertEqual(throttle.check(), 0)
            throttle.record_failure()
        self.assertGreater(self.throttle(ip='198.51.100.1').check(), 0)
        self.assertEqual(self.throttle('other', '198.51.100.1').check(), 0)

    def test_ip_lock_survives_account_rotation_including_unknown_accounts(self):
        for number in range(5):
            throttle = self.throttle(username=f'unknown-{number}')
            self.assertEqual(throttle.check(), 0)
            throttle.record_failure()
        self.assertGreater(self.throttle('another').check(), 0)
        self.assertEqual(self.throttle('another', '198.51.100.1').check(), 0)

    def test_clients_share_lock_and_correct_password_cannot_bypass(self):
        first, second = Client(), Client()
        for _ in range(5):
            self.assertEqual(first.post('/login/', {
                'username': 'alice', 'password': 'wrong',
            }).status_code, 400)
        response = second.post('/login/', {'username': 'alice', 'password': 'correct'})
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response['Retry-After']), 0)

    def test_successes_still_consume_attempt_budget(self):
        client = Client()
        for _ in range(5):
            self.assertEqual(client.post('/login/', {
                'username': 'alice', 'password': 'correct',
            }).status_code, 200)
        self.assertEqual(client.post('/login/', {
            'username': 'alice', 'password': 'correct',
        }).status_code, 429)

    def test_forwarded_header_cannot_rotate_ip_budget(self):
        for number in range(5):
            self.assertEqual(self.throttle(
                username=f'user-{number}', HTTP_X_FORWARDED_FOR=f'203.0.113.{number}',
            ).check(), 0)
        self.assertEqual(self.throttle('other', HTTP_X_FORWARDED_FOR='203.0.113.99').check(), 60)

    def test_cache_keys_do_not_contain_account_or_ip(self):
        self.fail_five(username='sensitive-account', ip='203.0.113.42')
        keys = self.redis.keys('*')
        self.assertTrue(keys)
        for key in keys:
            self.assertNotIn(b'sensitive-account', key)
            self.assertNotIn(b'203.0.113.42', key)
        self.assertNotEqual(self.throttle('alice').keys[0], self.throttle('bob').keys[0])

    def test_concurrent_shared_ip_reservations_admit_only_five(self):
        def attempt(number):
            return self.throttle(username=f'user-{number}').check()

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(attempt, range(30)))
        self.assertEqual(results.count(0), 5)
        self.assertEqual(cache.get(self.throttle().keys[1] + ':attempts'), 30)

    def test_concurrent_failures_preserve_all_increments_and_lock(self):
        with ThreadPoolExecutor(max_workers=12) as pool:
            list(pool.map(lambda _: self.throttle().record_failure(), range(30)))
        self.assertEqual(cache.get(self.throttle().keys[0] + ':failures'), 30)
        self.assertEqual(cache.get(self.throttle().keys[1] + ':failures'), 30)
        self.assertGreater(self.throttle().check(), 0)

    def test_cache_failure_does_not_allow_authentication(self):
        with patch('apps.core.login_throttle.cache.get', side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                self.throttle().check()
        with patch('apps.core.login_throttle.cache.add', side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                self.throttle().check()
            with self.assertRaises(ConnectionError):
                self.throttle().record_failure()

    def test_expiry_race_retries_atomic_counter_creation(self):
        with patch('apps.core.login_throttle.cache.add', side_effect=[False, True, True]), patch(
            'apps.core.login_throttle.cache.incr', side_effect=ValueError,
        ):
            self.assertEqual(self.throttle().check(), 0)
