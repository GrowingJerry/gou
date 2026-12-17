"""执行派发 Token、启动恢复与原子认领回归测试。"""
import sys
from datetime import timedelta
from unittest.mock import mock_open, patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.core.models import Project
from apps.core.token_service import generate_token, verify_token
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import ExecutionQueue

HOST = 'https://example.com'


def _fresh_queue():
    queue = object.__new__(ExecutionQueue)
    queue._initialized = False
    queue.__init__()
    return queue


@override_settings(EXECUTION_TIMEOUT_MINUTES=30)
class ExecutionQueueRecoveryTokenTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='Login Test', created_by=self.user)
        self.queue = _fresh_queue()

    def tearDown(self):
        self.queue.stop()

    def _new_report(self):
        return ExecutionService.create_run(self.case.id, HOST, created_by=self.user)

    def _dispatch_and_get_cmd(self, task):
        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen') as popen, \
                patch('builtins.open', mock_open()):
            popen.return_value.pid = 12345
            popen.return_value.poll.return_value = None
            self.queue._execute_task(task)
        return popen.call_args[0][0]

    def test_leading_dash_token_uses_single_argument_and_real_parser(self):
        report = self._new_report()
        raw_token = '-_leading_dash_token'

        cmd = self._dispatch_and_get_cmd({
            'run_id': report.id,
            'case_id': self.case.id,
            'host': HOST,
            'retry_count': 1,
            'token': raw_token,
        })

        self.assertEqual(
            [arg for arg in cmd if arg.startswith('--token')],
            [f'--token={raw_token}'])
        self.assertNotIn(raw_token, cmd)

        from client_runtime.public.tools import parse_args
        with patch.object(sys, 'argv', [cmd[1], *cmd[2:]]):
            args = parse_args()
        self.assertEqual(args.token, raw_token)
        self.assertEqual(args.run_id, report.id)
        self.assertEqual(args.case_id, self.case.id)

    def test_startup_recovery_reissues_usable_run_token_without_logging_it(self):
        report = self._new_report()
        long_token = generate_token(
            self.project.id, subsystem='ui', created_by=self.user)
        before = timezone.now()

        with patch.object(self.queue, '_use_redis', return_value=False), \
                patch.object(self.queue, 'ensure_started'), \
                self.assertLogs(level='INFO') as logs:
            self.queue.recover_on_startup()
            task = self.queue.queue.get_nowait()
            raw_token = task['token']
            cmd = self._dispatch_and_get_cmd(task)
        after = timezone.now()

        self.assertTrue(raw_token)
        self.assertIn(f'--token={raw_token}', cmd)
        issued = verify_token(raw_token)
        self.assertIsNotNone(issued)
        self.assertEqual(issued.project_id, self.project.id)
        self.assertEqual(issued.run_id, report.id)
        self.assertEqual(issued.created_by_id, self.user.id)
        self.assertGreaterEqual(issued.expired_at, before + timedelta(minutes=60))
        self.assertLessEqual(issued.expired_at, after + timedelta(minutes=60))
        self.assertIsNotNone(verify_token(long_token))
        self.assertNotIn(raw_token, '\n'.join(logs.output))

    def test_claim_refreshes_started_at_and_preserves_queue_time(self):
        report = self._new_report()
        stale = timezone.now() - timedelta(hours=2)
        TestReport.objects.filter(id=report.id).update(
            created_at=stale, started_at=stale, updated_at=stale)

        before = timezone.now()
        self.assertTrue(self.queue._claim_queued_run(report.id))
        after = timezone.now()

        report.refresh_from_db()
        self.assertEqual(report.status, 'running')
        self.assertEqual(report.created_at, stale)
        self.assertGreaterEqual(report.started_at, before)
        self.assertLessEqual(report.started_at, after)
        claimed_at = report.started_at

        self.assertFalse(self.queue._claim_queued_run(report.id))
        report.refresh_from_db()
        self.assertEqual(report.status, 'running')
        self.assertEqual(report.created_at, stale)
        self.assertEqual(report.started_at, claimed_at)
