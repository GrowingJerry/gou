"""US-REUSE-01 前置用例编排（pre_case_runner）单测。

enqueue/轮询等待均 mock 或 patch 模块常量加速，不启动执行器线程。
"""
from unittest.mock import Mock, patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from apps.core.models import Project
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.pre_case_runner import run_with_pre_cases

RUNNER = 'apps.ui_auto.services.pre_case_runner'


class PreCaseRunnerTest(TestCase):
    """前置用例编排 run_with_pre_cases。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.host = 'https://example.com'
        self.p1 = UiTestCase.objects.create(
            project=self.project, name='前置1', created_by=self.user)
        self.p2 = UiTestCase.objects.create(
            project=self.project, name='前置2', created_by=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='本用例', created_by=self.user)

    def _finish_on_enqueue(self, status):
        """构造 enqueue 替身：被调用即把对应 run 置成指定终态（模拟执行器瞬时完成）。

        返回 (调用序列表, 替身函数)；调用序按 case_id 记录。
        """
        calls = []

        def fake_enqueue(run_id, case_id, host, **kwargs):
            calls.append(case_id)
            TestReport.objects.filter(id=run_id).update(
                status=status, finished_at=timezone.now())

        return calls, fake_enqueue

    def test_no_pre_cases_direct_run(self):
        """pre_cases 为空 → 直跑 run_fn（零回归），完全不触碰执行器"""
        report = ExecutionService.create_run(self.case.id, self.host, created_by=self.user)
        run_fn = Mock(return_value=report)
        with patch(f'{RUNNER}.executor.enqueue') as mock_enqueue:
            result = run_with_pre_cases(self.case, self.host, self.user, run_fn)
        self.assertIs(result, report)
        run_fn.assert_called_once_with()
        mock_enqueue.assert_not_called()

    def test_pre_cases_run_in_order(self):
        """两前置按序执行：enqueue 调用序与 pre_runs 留痕顺序均为 [p1, p2]"""
        self.case.pre_cases = [self.p1.id, self.p2.id]
        calls, fake_enqueue = self._finish_on_enqueue('success')
        main_report = ExecutionService.create_run(self.case.id, self.host)
        with patch(f'{RUNNER}.executor.enqueue', side_effect=fake_enqueue), \
                patch(f'{RUNNER}.generate_token', return_value='tok'), \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0):
            result = run_with_pre_cases(
                self.case, self.host, self.user, Mock(return_value=main_report))
        self.assertEqual(calls, [self.p1.id, self.p2.id])
        self.assertIs(result, main_report)
        self.assertEqual([e['case_id'] for e in result.pre_runs], [self.p1.id, self.p2.id])

    def test_pre_failed_blocks_main(self):
        """前置 failed → 本用例 blocked：后续前置不再跑、pre_runs 含失败 error"""
        self.case.pre_cases = [self.p1.id, self.p2.id]
        calls, fake_enqueue = self._finish_on_enqueue('failed')
        run_fn = Mock()
        with patch(f'{RUNNER}.executor.enqueue', side_effect=fake_enqueue), \
                patch(f'{RUNNER}.generate_token', return_value='tok'), \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0):
            result = run_with_pre_cases(self.case, self.host, self.user, run_fn)
        self.assertEqual(result.status, 'blocked')
        self.assertEqual(result.case_id, self.case.id)
        self.assertEqual(result.project_id, self.project.id)
        self.assertIsNotNone(result.started_at)
        self.assertIsNotNone(result.finished_at)
        run_fn.assert_not_called()
        self.assertEqual(calls, [self.p1.id])  # p2 未执行
        self.assertEqual(len(result.pre_runs), 1)
        entry = result.pre_runs[0]
        self.assertEqual(entry['case_id'], self.p1.id)
        self.assertEqual(entry['name'], '前置1')
        self.assertEqual(entry['status'], 'failed')
        self.assertTrue(entry['error'])
        self.assertIsNotNone(entry['run_id'])

    def test_pre_timeout_blocks_main(self):
        """前置 timeout → 本用例 blocked，留痕 status=timeout 且含 error"""
        self.case.pre_cases = [self.p1.id]
        calls, fake_enqueue = self._finish_on_enqueue('timeout')
        with patch(f'{RUNNER}.executor.enqueue', side_effect=fake_enqueue), \
                patch(f'{RUNNER}.generate_token', return_value='tok'), \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0):
            result = run_with_pre_cases(self.case, self.host, self.user, Mock())
        self.assertEqual(result.status, 'blocked')
        self.assertEqual(calls, [self.p1.id])
        entry = result.pre_runs[0]
        self.assertEqual(entry['status'], 'timeout')
        self.assertTrue(entry['error'])

    def test_wait_terminal_timeout_blocks_main(self):
        """前置迟迟不达终态 → 等待超时，本用例 blocked"""
        self.case.pre_cases = [self.p1.id]
        with patch(f'{RUNNER}.executor.enqueue'), \
                patch(f'{RUNNER}.generate_token', return_value='tok'), \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0), \
                patch(f'{RUNNER}.PRE_WAIT_TIMEOUT', 0.01):
            result = run_with_pre_cases(self.case, self.host, self.user, Mock())
        self.assertEqual(result.status, 'blocked')
        self.assertEqual(result.pre_runs[0]['status'], 'timeout')
        self.assertIn('超时', result.pre_runs[0]['error'])

    def test_create_run_conflict_retry_success(self):
        """create_run 撞 409 → 等待重试后成功，前置照常执行"""
        self.case.pre_cases = [self.p1.id]
        calls, fake_enqueue = self._finish_on_enqueue('success')
        real_create = ExecutionService.create_run
        state = {'n': 0}

        def flaky_create(case_id, host, created_by=None, **kwargs):
            state['n'] += 1
            if state['n'] == 1:
                raise ValidationError('该用例已有正在执行的任务，请勿重复触发')
            return real_create(case_id, host, created_by=created_by, **kwargs)

        main_report = ExecutionService.create_run(self.case.id, self.host)
        with patch(f'{RUNNER}.ExecutionService.create_run', side_effect=flaky_create), \
                patch(f'{RUNNER}.executor.enqueue', side_effect=fake_enqueue), \
                patch(f'{RUNNER}.generate_token', return_value='tok'), \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0), \
                patch(f'{RUNNER}.PRE_CONFLICT_RETRY_INTERVAL', 0):
            result = run_with_pre_cases(
                self.case, self.host, self.user, Mock(return_value=main_report))
        self.assertEqual(state['n'], 2)  # 撞一次 409 后重试成功
        self.assertIs(result, main_report)
        self.assertEqual(calls, [self.p1.id])

    def test_create_run_conflict_exhausted_blocks(self):
        """409 重试耗尽 → 本用例 blocked「前置执行冲突超时」，前置不入队"""
        self.case.pre_cases = [self.p1.id]
        run_fn = Mock()
        with patch(f'{RUNNER}.ExecutionService.create_run',
                   side_effect=ValidationError('该用例已有正在执行的任务，请勿重复触发')), \
                patch(f'{RUNNER}.executor.enqueue') as mock_enqueue, \
                patch(f'{RUNNER}.PRE_CONFLICT_RETRY_INTERVAL', 0), \
                patch(f'{RUNNER}.PRE_CONFLICT_RETRY_LIMIT', 0):
            result = run_with_pre_cases(self.case, self.host, self.user, run_fn)
        self.assertEqual(result.status, 'blocked')
        run_fn.assert_not_called()
        mock_enqueue.assert_not_called()
        self.assertIn('前置执行冲突超时', result.pre_runs[0]['error'])
        self.assertIsNone(result.pre_runs[0]['run_id'])

    def test_pre_runs_saved_to_main_run(self):
        """前置全成功 → pre_runs 留痕落到本用例 run（含 run_id/case_id/name/status）"""
        self.case.pre_cases = [self.p1.id, self.p2.id]
        calls, fake_enqueue = self._finish_on_enqueue('success')
        main_report = ExecutionService.create_run(
            self.case.id, self.host, created_by=self.user)
        with patch(f'{RUNNER}.executor.enqueue', side_effect=fake_enqueue), \
                patch(f'{RUNNER}.generate_token', return_value='tok'), \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0):
            result = run_with_pre_cases(
                self.case, self.host, self.user, Mock(return_value=main_report))
        main_report.refresh_from_db()
        self.assertEqual(len(main_report.pre_runs), 2)
        self.assertEqual([e['case_id'] for e in main_report.pre_runs],
                         [self.p1.id, self.p2.id])
        self.assertEqual([e['name'] for e in main_report.pre_runs], ['前置1', '前置2'])
        self.assertTrue(all(e['status'] == 'success' for e in main_report.pre_runs))
        self.assertTrue(all(e['run_id'] for e in main_report.pre_runs))
        # 返回对象上同步可见
        self.assertEqual(result.pre_runs, main_report.pre_runs)

    def test_blocked_report_does_not_enqueue_main_case(self):
        """blocked 链路 executor.enqueue 仅用于前置本身，本用例不入队"""
        self.case.pre_cases = [self.p1.id]
        calls, fake_enqueue = self._finish_on_enqueue('failed')
        with patch(f'{RUNNER}.executor.enqueue', side_effect=fake_enqueue) as mock_enqueue, \
                patch(f'{RUNNER}.generate_token', return_value='tok'), \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0):
            result = run_with_pre_cases(self.case, self.host, self.user, Mock())
        self.assertEqual(result.status, 'blocked')
        self.assertEqual(mock_enqueue.call_count, 1)  # 仅前置 p1 入队一次
        self.assertEqual(mock_enqueue.call_args[0][1], self.p1.id)
