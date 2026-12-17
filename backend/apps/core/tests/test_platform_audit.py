import json
import uuid
from django.contrib.auth.models import User
from django.core.cache import cache
from django.http import JsonResponse
from django.test import Client, RequestFactory, TestCase

from apps.core.audit_middleware import PlatformAuditMiddleware
from apps.core.audit_writer import write_audit_event
from apps.core.models import PlatformAccount, PlatformAuditEvent, Project


class PlatformAuditTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user('audit-member', password='audit-test-password')
        cls.other = User.objects.create_user('audit-other')
        cls.supervisor = User.objects.create_user('audit-supervisor')
        PlatformAccount.objects.create(user=cls.supervisor, role='supervisor')
        cls.project = Project.objects.create(name='Audit project', owner=cls.user)
        cls.hidden = Project.objects.create(name='Hidden project', owner=cls.other)

    def test_login_real_success_and_failure_without_credentials(self):
        client = Client(enforce_csrf_checks=True)
        token = client.get('/api/v1/auth/csrf/').json()['data']['csrfToken']
        for username, password, expected in [('audit-member', 'wrong-secret', 'failure'),
                                              ('does-not-exist', 'unknown-secret', 'failure'),
                                              ('audit-member', 'audit-test-password', 'success')]:
            response = client.post('/api/v1/auth/login/?token=query-secret',
                                   json.dumps({'username': username, 'password': password}),
                                   content_type='application/json', HTTP_X_CSRFTOKEN=token,
                                   HTTP_X_REQUEST_ID='attacker-trace', HTTP_AUTHORIZATION='Bearer header-secret')
            event = PlatformAuditEvent.objects.filter(action='login').latest('id')
            self.assertEqual(event.result, expected)
            self.assertEqual(event.trace_id, response['X-Request-ID'])
            self.assertEqual(uuid.UUID(hex=event.trace_id).hex, event.trace_id)
            self.assertNotEqual(event.trace_id, 'attacker-trace')
            self.assertEqual(event.actor_id, self.user.pk if expected == 'success' else None)
        stored = str(list(PlatformAuditEvent.objects.values()))
        for secret in ['wrong-secret', 'unknown-secret', 'audit-test-password', 'query-secret', 'header-secret']:
            self.assertNotIn(secret, stored)

    def test_csrf_and_anonymous_denial(self):
        response = Client(enforce_csrf_checks=True).post('/api/v1/auth/login/',
            json.dumps({'username': 'audit-member', 'password': 'body-secret'}), content_type='application/json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(PlatformAuditEvent.objects.filter(action='access_denied', trace_id=response['X-Request-ID']).count(), 1)
        self.assertEqual(PlatformAuditEvent.objects.get(action='login').result, 'failure')
        response = self.client.get('/api/v1/core/ping/')
        self.assertEqual(response.status_code, 403)
        self.assertTrue(PlatformAuditEvent.objects.filter(action='access_denied', trace_id=response['X-Request-ID']).exists())

    def test_authenticated_writes_denial_and_no_url_project_inference(self):
        self.client.force_login(self.user)
        response = self.client.post('/api/v1/auth/register/?project_id=' + str(self.project.pk),
                                    json.dumps({'password': 'private-body'}), content_type='application/json')
        self.assertEqual(response.status_code, 403)
        events = PlatformAuditEvent.objects.filter(trace_id=response['X-Request-ID'])
        self.assertEqual(set(events.values_list('action', flat=True)), {'access_denied', 'api_write'})
        self.assertEqual(events.get(action='api_write').result, 'failure')
        self.assertTrue(all(event.project_id is None for event in events))
        self.assertNotIn('private-body', str(list(events.values())))

    def assert_write_audit(self, response, status, project_id):
        self.assertEqual(response.status_code, status, response.content)
        events = PlatformAuditEvent.objects.filter(trace_id=response['X-Request-ID'])
        expected = [('api_write', 'success' if status < 400 else 'failure', project_id)]
        if status == 403:
            expected.append(('access_denied', 'denied', project_id))
        self.assertCountEqual(events.values_list('action', 'result', 'project_id'), expected)

    def test_member_and_nonmember_project_writes(self):
        self.client.force_login(self.other)
        for url, body, denial in [
            (f'/api/v1/ui/projects/{self.project.pk}/cases/', {'name': 'audit case'}, 403),
            (f'/api/v1/mgmt/{self.project.pk}/knowledge/', {'title': 'audit article'}, 404),
        ]:
            with self.subTest(url=url):
                self.assert_write_audit(self.client.post(url, body, content_type='application/json'), denial, None)
                self.project.members.add(self.other)
                self.assert_write_audit(self.client.post(url, body, content_type='application/json'), 201, self.project.pk)
                self.project.members.remove(self.other)

    def test_controlled_and_archived_project_writes(self):
        from apps.test_mgmt.models import PmState

        self.client.force_login(self.user)
        state = PmState.objects.create(project=self.project, code='AUDIT', revision=1,
                                       state={'project': {'classification': 'CONTROLLED'}})
        urls = [f'/api/v1/ui/projects/{self.project.pk}/cases/',
                f'/api/v1/mgmt/{self.project.pk}/knowledge/',
                f'/api/v1/mgmt/{self.project.pk}/actions/complete/']
        for url in urls:
            self.assert_write_audit(self.client.post(url), 403, None)
        state.state = {'project': {'archived': True}}
        state.save(update_fields=['state'])
        self.assert_write_audit(self.client.post(urls[0]), 403, None)
        for url in urls[1:]:
            self.assert_write_audit(self.client.post(url), 409, self.project.pk)

    def test_client_token_attributes_only_the_verified_project(self):
        from apps.core.token_service import generate_token

        url = f'/api/v1/ui/client/heal-candidates/?project_id={self.hidden.pk}'
        response = self.client.post(url, {}, content_type='application/json',
                                    HTTP_X_CLIENT_TOKEN=generate_token(self.project.pk))
        self.assert_write_audit(response, 400, self.project.pk)
        response = self.client.post(url, HTTP_X_CLIENT_TOKEN='invalid')
        self.assertEqual(response.status_code, 403)
        event = PlatformAuditEvent.objects.get(trace_id=response['X-Request-ID'])
        self.assertEqual((event.action, event.project_id), ('access_denied', None))

    def test_get_never_reads_body_and_trace_is_fresh(self):
        request = RequestFactory().generic('GET', '/api/v1/auth/me/?secret=query-secret', data='body-secret')
        request.user = self.user
        def respond(req):
            self.assertFalse(hasattr(req, '_body'))
            return JsonResponse({'ok': True})
        response = PlatformAuditMiddleware(respond)(request)
        self.assertFalse(hasattr(request, '_body'))
        self.assertEqual(PlatformAuditEvent.objects.count(), 0)
        self.assertEqual(len(response['X-Request-ID']), 32)

    def test_writer_whitelist_limits_ip_and_explicit_project(self):
        request = RequestFactory().get('/', REMOTE_ADDR='192.0.2.10', HTTP_X_FORWARDED_FOR='203.0.113.2',
                                       HTTP_USER_AGENT='Mozilla/5.0 Chrome/130.0 secret-user-agent-' + 'x' * 500)
        request.audit_trace_id = uuid.uuid4().hex
        event = write_audit_event(request, action='api_write', result='success', actor=self.user,
                                 project=self.project, detail={'route': 'r' * 500, 'password': 'secret',
                                 'method': 'POST', 'status_code': 201, 'nested': {'token': 'secret'}})
        self.assertEqual(event.ip, '192.0.2.10')
        self.assertEqual(event.project_id, self.project.pk)
        self.assertEqual(set(event.detail), {'route', 'method', 'status_code'})
        self.assertEqual(len(event.detail['route']), 200)
        self.assertEqual(event.user_agent, 'Chrome')
        self.assertNotIn('secret-user-agent', str(event.__dict__))
        request.META['HTTP_USER_AGENT'] = 'unknown-client secret'
        event = write_audit_event(request, action='api_write', result='success')
        self.assertEqual(event.user_agent, '')

    def test_query_scope_pagination_and_read_only(self):
        for project in [self.project, self.project, self.hidden, None]:
            PlatformAuditEvent.objects.create(project=project, action='api_write', result='success',
                                             object_type='http_request', trace_id=uuid.uuid4().hex)
        url = '/api/v1/auth/audit-events/'
        self.client.force_login(self.user)
        data = self.client.get(url + '?page_size=1').json()['data']
        self.assertEqual(data['count'], 2)
        self.assertEqual(len(data['results']), 1)
        next_data = self.client.get(url + '?page_size=1&page=2').json()['data']
        self.assertNotEqual(data['results'][0]['id'], next_data['results'][0]['id'])
        self.assertEqual(data['results'][0]['project_id'], self.project.pk)
        self.assertEqual(self.client.get(url + '?page=invalid').status_code, 400)
        self.assertEqual(self.client.get(url + '?page=0').status_code, 400)
        self.assertEqual(self.client.get(url + '?page=99').status_code, 400)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).json()['data']['count'], 1)
        self.project.members.add(self.other)
        self.assertEqual(self.client.get(url).json()['data']['count'], 3)
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.get(url).json()['data']['count'], 4)
        self.assertEqual(self.client.get(url + '?page_size=500').json()['data']['page_size'], 100)
        self.assertEqual(self.client.post(url).status_code, 405)

    def test_exact_filters_apply_after_visibility(self):
        visible = PlatformAuditEvent.objects.create(project=self.project, action='api_write',
            result='success', object_type='http_request', trace_id=uuid.uuid4().hex)
        hidden = PlatformAuditEvent.objects.create(project=self.hidden, action='api_write',
            result='success', object_type='http_request', trace_id=uuid.uuid4().hex)
        system = PlatformAuditEvent.objects.create(action='login', result='success',
            object_type='http_request', trace_id=uuid.uuid4().hex)
        url = '/api/v1/auth/audit-events/'
        self.client.force_login(self.user)
        response = self.client.get(url, {'project_id': self.project.pk, 'trace_id': visible.trace_id})
        self.assertEqual([row['id'] for row in response.json()['data']['results']], [visible.pk])
        for filters in [{'project_id': self.hidden.pk}, {'trace_id': hidden.trace_id},
                        {'trace_id': system.trace_id}, {'project_id': self.project.pk, 'trace_id': hidden.trace_id}]:
            self.assertEqual(self.client.get(url, filters).json()['data']['count'], 0)
        for filters in [{'project_id': ''}, {'project_id': '-1'}, {'project_id': 'x'},
                        {'project_id': '9' * 30}, {'trace_id': ''}, {'trace_id': 'x' * 32},
                        {'trace_id': visible.trace_id + 'a'}]:
            self.assertEqual(self.client.get(url, filters).status_code, 400)
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.get(url, {'project_id': self.hidden.pk}).json()['data']['count'], 1)
        self.assertEqual(self.client.get(url, {'trace_id': system.trace_id}).json()['data']['count'], 1)

    def test_middleware_401_and_successful_write(self):
        for status, expected in [(401, {'access_denied', 'api_write'}), (201, {'api_write'})]:
            request = RequestFactory().post('/api/example/')
            request.user = self.user
            request.audit_project = self.project
            response = PlatformAuditMiddleware(lambda req: JsonResponse({}, status=status))(request)
            events = PlatformAuditEvent.objects.filter(trace_id=response['X-Request-ID'])
            self.assertEqual(set(events.values_list('action', flat=True)), expected)
            self.assertTrue(all(event.project_id == self.project.pk for event in events))
