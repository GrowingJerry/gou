from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport
from apps.ui_auto.services.execution import ExecutionService


class ExecutionServiceTest(TestCase):
    """执行服务层（P4-H1）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='Login Test', created_by=self.user,
        )

    def test_create_run(self):
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        self.assertEqual(report.status, 'queued')
        self.assertEqual(report.case_id, self.case.id)
        self.assertEqual(report.host, 'https://example.com')
        self.assertIsNotNone(report.started_at)

    def test_create_run_duplicate(self):
        ExecutionService.create_run(self.case.id, 'https://example.com')
        with self.assertRaises(ValidationError) as ctx:
            ExecutionService.create_run(self.case.id, 'https://example.com')
        self.assertIn('正在执行', str(ctx.exception))

    def test_transition_status(self):
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        ExecutionService.transition_status(report.id, 'running')
        report.refresh_from_db()
        self.assertEqual(report.status, 'running')

        ExecutionService.transition_status(report.id, 'success')
        report.refresh_from_db()
        self.assertEqual(report.status, 'success')
        self.assertIsNotNone(report.finished_at)

    def test_transition_invalid(self):
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        with self.assertRaises(ValidationError):
            ExecutionService.transition_status(report.id, 'success')  # queued → success 非法

    def test_cleanup_stale(self):
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        ExecutionService.transition_status(report.id, 'running')
        TestReport.objects.filter(id=report.id).update(
            started_at=timezone.now() - timezone.timedelta(minutes=40),
        )
        count = ExecutionService.cleanup_stale_runs(timeout_minutes=30)
        self.assertEqual(count, 1)
        report.refresh_from_db()
        self.assertEqual(report.status, 'timeout')


class RunAPITest(TestCase):
    """单用例执行 API（P4-H1）。"""

    def setUp(self):
        self.enqueue_patcher = patch('apps.ui_auto.views.executor.enqueue')
        self.mock_enqueue = self.enqueue_patcher.start()
        self.addCleanup(self.enqueue_patcher.stop)
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='Login Test', created_by=self.user,
        )
        self.url = f'/api/v1/ui/cases/{self.case.id}/run/'

    def test_run_case_unauthenticated(self):
        """未登录返回 403（DRF 口径）"""
        response = self.client.post(self.url, {'host': 'https://example.com'}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_run_case_success(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {'host': 'https://example.com'}, format='json')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.data['code'], 0)
        self.assertIn('run_id', response.data['data'])

    def test_run_case_missing_host(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('host', response.data['message'])

    def test_run_case_duplicate(self):
        """同用例重复触发返回 409"""
        self.client.force_authenticate(user=self.user)
        self.client.post(self.url, {'host': 'https://example.com'}, format='json')
        response = self.client.post(self.url, {'host': 'https://example.com'}, format='json')
        self.assertEqual(response.status_code, 409)

    def test_run_case_non_member(self):
        self.client.force_authenticate(user=self.other)
        response = self.client.post(self.url, {'host': 'https://example.com'}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_run_case_invalid_host_400(self):
        """BUG-023：畸形环境地址 → 400，不产出执行记录"""
        self.client.force_authenticate(user=self.user)
        for bad in ('https://.com', 'not-a-url', 'ftp://x.com', ''):
            response = self.client.post(self.url, {'host': bad}, format='json')
            self.assertEqual(response.status_code, 400, f'{bad!r} 应被拦截')
        # 合法地址放行（含 IP/localhost/端口）
        for good in ('https://example.com', 'http://192.168.3.34:5173/', 'http://localhost:8000'):
            response = self.client.post(self.url, {'host': good}, format='json')
            self.assertIn(response.status_code, (202, 409), f'{good!r} 不应被格式拦截')


class RunBatchAPITest(TestCase):
    """并发执行 API（P4-H1 补充覆盖）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.c1 = UiTestCase.objects.create(
            project=self.project, name='C1', join_concurrency=True, created_by=self.user,
        )
        self.c2 = UiTestCase.objects.create(
            project=self.project, name='C2', join_concurrency=False, created_by=self.user,
        )
        self.url = f'/api/v1/ui/projects/{self.project.id}/run-batch/'

    def test_run_batch_success(self):
        """只对 join_concurrency=True 的用例建记录并 enqueue 派发（P4-L 终审补）"""
        self.client.force_authenticate(user=self.user)
        with patch('apps.ui_auto.views.executor.enqueue') as mock_enqueue:
            response = self.client.post(self.url, {'host': 'https://example.com'}, format='json')
        self.assertEqual(response.status_code, 202)
        data = response.data['data']
        self.assertEqual(len(data['run_ids']), 1)  # 只有 C1
        self.assertEqual(data['failed'], [])
        # 派发断言：enqueue 被调用 1 次，参数含 run_id/case_id/host/token
        mock_enqueue.assert_called_once()
        args, kwargs = mock_enqueue.call_args
        self.assertEqual(args[0], data['run_ids'][0])
        self.assertEqual(args[1], self.c1.id)
        self.assertEqual(args[2], 'https://example.com')
        self.assertTrue(kwargs.get('token'))

    def test_run_batch_partial_conflict_still_dispatches(self):
        """部分用例幂等冲突（已有活跃 run）时，其余用例照常建记录并派发"""
        # C1 先占一个 queued run → 批量时 C1 冲突跳过，另建 C3 正常派发
        ExecutionService.create_run(self.c1.id, 'https://example.com')
        c3 = UiTestCase.objects.create(
            project=self.project, name='C3', join_concurrency=True, created_by=self.user,
        )
        self.client.force_authenticate(user=self.user)
        with patch('apps.ui_auto.views.executor.enqueue') as mock_enqueue:
            response = self.client.post(self.url, {'host': 'https://example.com'}, format='json')
        self.assertEqual(response.status_code, 202)
        data = response.data['data']
        self.assertEqual(len(data['run_ids']), 1)  # 只有 C3
        self.assertEqual(len(data['failed']), 1)   # C1 冲突记录原因
        self.assertEqual(data['failed'][0]['case_id'], self.c1.id)
        mock_enqueue.assert_called_once()
        self.assertEqual(mock_enqueue.call_args[0][1], c3.id)

    def test_run_batch_no_concurrency_cases(self):
        """项目没有并发用例时返回 400"""
        UiTestCase.objects.filter(project=self.project).update(join_concurrency=False)
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {'host': 'https://example.com'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_run_batch_invalid_host_400(self):
        """BUG-023：批量执行同样拦截畸形环境地址"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {'host': 'https://.com'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_run_batch_non_member(self):
        other = User.objects.create_user(username='other2', password='12345')
        self.client.force_authenticate(user=other)
        response = self.client.post(self.url, {'host': 'https://example.com'}, format='json')
        self.assertEqual(response.status_code, 403)


class RunStatusAPITest(TestCase):
    """运行状态查询（前端轮询）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='C1', created_by=self.user)

    def test_get_run_status(self):
        self.client.force_authenticate(user=self.user)
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        response = self.client.get(f'/api/v1/ui/runs/{report.id}/')
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['status'], 'queued')
        self.assertEqual(data['case_name'], 'C1')

    def test_get_run_status_404(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.get('/api/v1/ui/runs/99999/')
        self.assertEqual(response.status_code, 404)

    def test_get_run_status_forbidden_for_non_member(self):
        """非项目成员查询运行状态返回 403（防 IDOR）"""
        other = User.objects.create_user(username='other', password='12345')
        self.client.force_authenticate(user=other)
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        response = self.client.get(f'/api/v1/ui/runs/{report.id}/')
        self.assertEqual(response.status_code, 403)
