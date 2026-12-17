"""2026-10-09 审计修复（执行队列族）：

- issue #38：cleanup_stale_runs 纳入超时 queued 记录；队列首次启动扫描修复历史残留
- issue #47：子进程 exit 0 但未回传时兜底置 failed（消除 30 分钟看门狗前的锁死窗口）
"""
import threading
from queue import Queue
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from apps.core.models import Project
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import ExecutionQueue


def _new_queue():
    """独立实例（绕开全局单例，不触碰其线程）。"""
    q = object.__new__(ExecutionQueue)
    q._initialized = False
    q.__init__()
    q.max_concurrent = 2
    return q


class StaleQueuedCleanupTest(TestCase):
    """issue #38：超时 queued 记录按 running 同口径置 timeout。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='C1', created_by=self.user,
        )
        self.case2 = UiTestCase.objects.create(
            project=self.project, name='C2', created_by=self.user,
        )

    def _queued_report(self, case, minutes_ago=0):
        report = ExecutionService.create_run(case.id, 'https://example.com')
        if minutes_ago:
            TestReport.objects.filter(id=report.id).update(
                created_at=timezone.now() - timezone.timedelta(minutes=minutes_ago),
            )
        return report

    def test_stale_queued_cleaned(self):
        """超时滞留的 queued（created_at 超 cutoff）→ timeout 终态 + finished_at"""
        report = self._queued_report(self.case, minutes_ago=40)
        count = ExecutionService.cleanup_stale_runs(timeout_minutes=30)
        self.assertEqual(count, 1)
        report.refresh_from_db()
        self.assertEqual(report.status, 'timeout')
        self.assertIsNotNone(report.finished_at)

    def test_fresh_queued_untouched(self):
        """未超时的 queued（正常排队中）不受影响"""
        report = self._queued_report(self.case)
        count = ExecutionService.cleanup_stale_runs(timeout_minutes=30)
        self.assertEqual(count, 0)
        report.refresh_from_db()
        self.assertEqual(report.status, 'queued')

    def test_mixed_stale_running_and_queued(self):
        """超时 running 与超时 queued 一并清理"""
        running = self._queued_report(self.case)
        ExecutionService.transition_status(running.id, 'running')
        TestReport.objects.filter(id=running.id).update(
            started_at=timezone.now() - timezone.timedelta(minutes=40),
        )
        queued = self._queued_report(self.case2, minutes_ago=40)
        count = ExecutionService.cleanup_stale_runs(timeout_minutes=30)
        self.assertEqual(count, 2)
        running.refresh_from_db()
        queued.refresh_from_db()
        self.assertEqual(running.status, 'timeout')
        self.assertEqual(queued.status, 'timeout')


class StartupRepairTest(TestCase):
    """issue #38：队列首次启动（ensure_started）扫描修复历史残留，每进程一次。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='C1', created_by=self.user,
        )
        self.case2 = UiTestCase.objects.create(
            project=self.project, name='C2', created_by=self.user,
        )
        self.q = _new_queue()
        # 线程桩（is_alive=True 跳过真实拉起）：只验证启动扫描逻辑，不起线程
        thread_patcher = patch(
            'apps.ui_auto.services.execution_queue.threading.Thread')
        self.addCleanup(thread_patcher.stop)
        mock_thread = thread_patcher.start()
        mock_thread.return_value.is_alive.return_value = True

    def test_startup_scan_repairs_stale_queued(self):
        """启动扫描把重启残留的超时 queued 收敛 timeout；新建排队任务不误伤"""
        stale = ExecutionService.create_run(self.case.id, 'https://example.com')
        TestReport.objects.filter(id=stale.id).update(
            created_at=timezone.now() - timezone.timedelta(minutes=40),
        )
        fresh = ExecutionService.create_run(self.case2.id, 'https://example.com')

        self.q.ensure_started()

        stale.refresh_from_db()
        fresh.refresh_from_db()
        self.assertEqual(stale.status, 'timeout')
        self.assertEqual(fresh.status, 'queued')  # 刚入队的正常任务保留

    def test_startup_scan_runs_once_per_process(self):
        """幂等：重复 ensure_started（看门狗重启线程等）不重复扫描"""
        with patch.object(ExecutionService, 'cleanup_stale_runs', return_value=0) as spy:
            self.q.ensure_started()
            self.q.ensure_started()
        self.assertEqual(spy.call_count, 1)

    def test_startup_scan_failure_does_not_block_boot(self):
        """扫描异常（如 DB 暂不可用）不阻断队列启动"""
        with patch.object(ExecutionService, 'cleanup_stale_runs',
                          side_effect=Exception('db down')):
            self.q.ensure_started()  # 不抛异常


class ProcessExitReconcileTest(TestCase):
    """issue #47：exit 0 未回传 → 兜底 failed；已回传终态不受影响。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='C1', created_by=self.user,
        )
        self.q = _new_queue()

    def test_exit_zero_without_report_marks_failed(self):
        """running 中 exit 0 但结果未回传 → failed 并留「未回传」日志"""
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        ExecutionService.transition_status(report.id, 'running', run_pid=111)
        with self.assertLogs('apps.ui_auto.services.execution_queue', level='WARNING') as cm:
            self.q._handle_process_exit(report.id, 0)
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')
        self.assertIsNotNone(report.finished_at)
        self.assertTrue(any('未回传' in line for line in cm.output))
        # 未回传时报告无 HTML/统计，必须落结构化原因供报告页展示
        self.assertIn('未回传执行结果', report.error_info['message'])
        self.assertIn('exit_code=0', report.error_info['message'])
        self.assertIn(f'run_{report.id}.log', report.error_info['message'])

    def test_exit_zero_still_queued_marks_failed(self):
        """仍 queued（进程拉起前脚本即退出等）exit 0 → failed（queued → failed 合法流转）"""
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        self.q._handle_process_exit(report.id, 0)
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')

    def test_exit_zero_already_terminal_untouched(self):
        """回传已先落 success：exit 0 到达时不重复转换"""
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        ExecutionService.transition_status(report.id, 'running')
        ExecutionService.transition_status(report.id, 'success', total=1, passed=1)
        self.q._handle_process_exit(report.id, 0)
        report.refresh_from_db()
        self.assertEqual(report.status, 'success')
        self.assertEqual(report.passed, 1)
