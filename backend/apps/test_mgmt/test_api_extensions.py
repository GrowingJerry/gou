from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase

from apps.api_test.models import ApiCollection, ApiEnvironment, ApiRun
from apps.api_test.runner import probe
from apps.core.models import PlatformAccount, Project


class ManualApiExtensions(TestCase):
    """接口集合支持 PUT/PATCH/DELETE 与后台执行。"""

    def setUp(self):
        self.owner = User.objects.create_user('api-owner', password='x' * 20)
        PlatformAccount.objects.create(user=self.owner, role='supervisor')
        self.project = Project.objects.create(owner=self.owner, name='接口扩展')
        self.collection = ApiCollection.objects.create(project=self.project, name='订单写操作')
        self.env = ApiEnvironment.objects.create(
            project=self.project, name='本地', base_url='https://app.example.test', enabled=True)

    def test_probe_sends_body_for_write_methods(self):
        class Response:
            status_code = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch('apps.api_test.runner.requests.Session.request', return_value=Response()) as request:
            result = probe('https://app.example.test/orders/1', 'PUT', 200, body={'name': 'x'})
        self.assertTrue(result['passed'])
        self.assertEqual(request.call_args.args[0], 'PUT')
        self.assertEqual(request.call_args.kwargs['json'], {'name': 'x'})

    def test_background_execution_is_queued_and_scheduled(self):
        self.client.force_login(self.owner)
        with patch('apps.test_mgmt.api_background.schedule_api_execution') as schedule, \
                self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                f'/api/v1/mgmt/{self.project.pk}/actions/api/',
                {'id': self.collection.pk, 'environment_id': self.env.pk, 'background': True},
                content_type='application/json',
            )
        self.assertEqual(response.status_code, 202, response.content[:400])
        run = ApiRun.objects.get(pk=response.json()['data']['run_id'])
        self.assertEqual(run.status, 'queued')
        schedule.assert_called_once()
        args = schedule.call_args.args
        self.assertEqual(args[0], run.pk)
        self.assertEqual(args[3], self.env.pk)
