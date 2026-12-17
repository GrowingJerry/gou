from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.tests.factories import create_supervisor

URL = '/api/v1/core/health/config/'


class ConfigHealthTests(TestCase):
    def test_supervisor_reads_items_and_ordinary_user_is_denied(self):
        supervisor = create_supervisor('health-supervisor')
        tester = User.objects.create_user('health-tester')
        self.client.force_login(supervisor)
        response = self.client.get(URL)
        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        keys = {item['key'] for item in data['items']}
        self.assertIn('QUALITY_HTTP_TARGETS', keys)
        self.assertIn('REDIS_URL', keys)
        self.assertEqual(data['summary']['total'], len(data['items']))
        self.client.force_login(tester)
        self.assertEqual(self.client.get(URL).status_code, 403)

    def test_redis_health_tracks_outage_and_recovery(self):
        self.client.force_login(create_supervisor('health-redis'))
        with self.settings(REDIS_URL='redis://private-host/0'), patch(
            'apps.ui_auto.services.redis_runtime.is_available', side_effect=[False, True],
        ) as probe:
            for available in (False, True):
                data = self.client.get(URL).json()['data']
                item = next(row for row in data['items'] if row['key'] == 'REDIS_URL')
                self.assertEqual(item['ok'], available)
                self.assertNotIn('private-host', str(item))
            self.assertEqual(probe.call_count, 2)
            probe.assert_called_with(refresh=True)

    def test_anonymous_and_non_get(self):
        self.assertEqual(self.client.get(URL).status_code, 403)
        supervisor = create_supervisor('health-post')
        self.client.force_login(supervisor)
        self.assertEqual(self.client.post(URL).status_code, 405)
