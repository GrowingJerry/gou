"""监控防抖失真修复（#54）：trigger_type 打标 + 用例级连续失败计数。

- TestReport.trigger_type：scheduler（监控调度）/manual（手动）/batch（批量），默认 manual；
- 仅 scheduler 报告推进告警状态机，手动/批量执行不影响连续失败计数与告警；
- 连续失败计数在用例级（TestCase.consecutive_failures），同项目多用例互不影响；
- scheduler.monitor_task 派发的 run 自动打标 trigger_type='scheduler'（含前置链报告）；
- run_batch 派发的 run 打标 trigger_type='batch'。
"""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import ProjectConfig
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport
from apps.ui_auto.scheduler import monitor_task
from apps.ui_auto.services.email_notifier import ALERT_THRESHOLD, EmailNotifier
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import executor


class MonitorDebounceTestBase(TestCase):
    """公共 fixtures：监控开启的项目 + 指定来源 run 推进终态的辅助方法。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.config = ProjectConfig.objects.get(project=self.project)
        self.config.monitor_enabled = True
        self.config.monitor_email = 'a@example.com'
        self.config.monitor_host = 'https://example.com'
        self.config.save(update_fields=['monitor_enabled', 'monitor_email', 'monitor_host'])

    def _make_case(self, name, join_monitor=True):
        return UiTestCase.objects.create(
            project=self.project, name=name, join_monitor=join_monitor, created_by=self.user)

    def _run_terminal(self, case, status, trigger_type):
        """创建指定来源的 run 并推进到终态（on_commit 钩子真实触发告警判定）。"""
        run = ExecutionService.create_run(case.id, self.config.monitor_host)
        TestReport.objects.filter(id=run.id).update(trigger_type=trigger_type)
        ExecutionService.transition_status(run.id, 'running')
        with self.captureOnCommitCallbacks(execute=True):
            return ExecutionService.transition_status(
                run.id, status, total=3,
                passed=3 if status == 'success' else 0,
                failed=0 if status == 'success' else 3)


class TriggerTypeTaggingTest(MonitorDebounceTestBase):
    """trigger_type 打标：create_run 默认 manual；监控派发自动 scheduler（含前置链）。"""

    def setUp(self):
        super().setUp()
        self.case = self._make_case('监控用例')

    def test_create_run_defaults_to_manual(self):
        """未显式打标的入口（手动/试跑等）落默认 manual"""
        run = ExecutionService.create_run(self.case.id, 'https://example.com')
        self.assertEqual(run.trigger_type, 'manual')

    def test_monitor_task_dispatched_run_tagged_scheduler(self):
        """monitor_task 派发：创建的 run 打标 trigger_type='scheduler'"""
        with patch.object(executor, 'enqueue') as mock_enqueue:
            monitor_task(self.project.id)
            mock_enqueue.assert_called_once()
            run_id = mock_enqueue.call_args[0][0]
        run = TestReport.objects.get(id=run_id)
        self.assertEqual(run.trigger_type, 'scheduler')

    def _finish_on_enqueue(self, status):
        """enqueue 替身：被调即把该 run 置成指定终态（模拟执行器瞬时完成），返回调用序。"""
        calls = []

        def fake_enqueue(run_id, case_id, host, **kwargs):
            calls.append(run_id)
            TestReport.objects.filter(id=run_id).update(
                status=status, finished_at=timezone.now())

        return calls, fake_enqueue

    def test_monitor_pre_chain_all_tagged_scheduler(self):
        """监控触发的前置链全过：前置 run 与本用例 run 均打标 scheduler（口径一致）"""
        pre = self._make_case('公共前置', join_monitor=False)
        self.case.pre_cases = [pre.id]
        self.case.save(update_fields=['pre_cases'])
        calls, fake_enqueue = self._finish_on_enqueue('success')
        with patch.object(executor, 'enqueue', side_effect=fake_enqueue), \
                patch('apps.ui_auto.services.pre_case_runner.PRE_WAIT_INTERVAL', 0):
            monitor_task(self.project.id)
        self.assertEqual(len(calls), 2)  # 前置 + 本用例
        pre_run_id, main_run_id = calls
        self.assertEqual(TestReport.objects.get(id=pre_run_id).trigger_type, 'scheduler')
        main = TestReport.objects.get(id=main_run_id)
        self.assertEqual(main.trigger_type, 'scheduler')
        self.assertEqual(main.pre_runs[0]['run_id'], pre_run_id)

    def test_monitor_pre_failed_blocked_report_tagged_scheduler(self):
        """监控触发的前置失败：blocked 主报告与前置 run 均打标 scheduler"""
        pre = self._make_case('公共前置', join_monitor=False)
        self.case.pre_cases = [pre.id]
        self.case.save(update_fields=['pre_cases'])
        calls, fake_enqueue = self._finish_on_enqueue('failed')
        with patch.object(executor, 'enqueue', side_effect=fake_enqueue), \
                patch('apps.ui_auto.services.pre_case_runner.PRE_WAIT_INTERVAL', 0):
            monitor_task(self.project.id)
        self.assertEqual(len(calls), 1)  # 仅前置入队，本用例 blocked 不执行
        self.assertEqual(TestReport.objects.get(id=calls[0]).trigger_type, 'scheduler')
        blocked = TestReport.objects.get(case=self.case, status='blocked')
        self.assertEqual(blocked.trigger_type, 'scheduler')


class BatchTriggerTypeTest(TestCase):
    """run_batch 派发：批量报告打标 trigger_type='batch'（不推进监控告警状态机）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.c1 = UiTestCase.objects.create(
            project=self.project, name='C1', join_concurrency=True, created_by=self.user)
        self.c2 = UiTestCase.objects.create(
            project=self.project, name='C2', join_concurrency=True, created_by=self.user)
        self.client.force_authenticate(user=self.user)

    @patch.object(executor, 'enqueue')
    def test_batch_dispatched_runs_tagged_batch(self, mock_enqueue):
        """批量同步派发：两条 run 均打标 batch"""
        response = self.client.post(f'/api/v1/ui/projects/{self.project.id}/run-batch/',
                                    {'host': 'https://example.com'}, format='json')
        self.assertEqual(response.status_code, 202)
        run_ids = response.data['data']['run_ids']
        self.assertEqual(len(run_ids), 2)
        self.assertEqual(mock_enqueue.call_count, 2)
        for run_id in run_ids:
            self.assertEqual(TestReport.objects.get(id=run_id).trigger_type, 'batch')


class SchedulerOnlyAlertTest(MonitorDebounceTestBase):
    """仅 scheduler 报告推进告警状态机；manual/batch 不污染计数与告警。"""

    def setUp(self):
        super().setUp()
        self.case = self._make_case('监控用例')

    def test_manual_run_does_not_advance_alert(self):
        """手动执行连续失败达阈值：不计数、不发告警"""
        with patch.object(EmailNotifier, '_send_with_retry', return_value=True) as mock_send:
            for _ in range(ALERT_THRESHOLD):
                self._run_terminal(self.case, 'failed', 'manual')
            mock_send.assert_not_called()
        self.case.refresh_from_db()
        self.assertEqual(self.case.consecutive_failures, 0)

    def test_batch_run_does_not_advance_alert(self):
        """批量执行连续失败达阈值：不计数、不发告警"""
        with patch.object(EmailNotifier, '_send_with_retry', return_value=True) as mock_send:
            for _ in range(ALERT_THRESHOLD):
                self._run_terminal(self.case, 'failed', 'batch')
            mock_send.assert_not_called()
        self.case.refresh_from_db()
        self.assertEqual(self.case.consecutive_failures, 0)

    def test_manual_success_does_not_reset_or_notify(self):
        """调度失败累积后手动跑成功：不复位计数、不发恢复通知"""
        with patch.object(EmailNotifier, '_send_with_retry', return_value=True) as mock_send:
            for _ in range(ALERT_THRESHOLD - 1):
                self._run_terminal(self.case, 'failed', 'scheduler')
            self._run_terminal(self.case, 'success', 'manual')
            mock_send.assert_not_called()
        self.case.refresh_from_db()
        self.assertEqual(self.case.consecutive_failures, ALERT_THRESHOLD - 1)

    def test_scheduler_failures_reach_threshold_alert(self):
        """调度触发连续失败达阈值：告警邮件发出（主题含用例名）"""
        with patch.object(EmailNotifier, '_send_with_retry', return_value=True) as mock_send:
            for _ in range(ALERT_THRESHOLD):
                self._run_terminal(self.case, 'failed', 'scheduler')
            mock_send.assert_called_once()
            subject = mock_send.call_args[0][0]
            self.assertIn('监控告警', subject)
            self.assertIn('监控用例', subject)
        self.case.refresh_from_db()
        self.assertEqual(self.case.consecutive_failures, ALERT_THRESHOLD)

    def test_scheduler_success_triggers_recovery(self):
        """调度触发成功且有失败记录：发恢复通知并清零"""
        self.case.consecutive_failures = 2
        self.case.save(update_fields=['consecutive_failures'])
        with patch.object(EmailNotifier, '_send_with_retry', return_value=True) as mock_send:
            self._run_terminal(self.case, 'success', 'scheduler')
            mock_send.assert_called_once()
            self.assertIn('监控恢复', mock_send.call_args[0][0])
        self.case.refresh_from_db()
        self.assertEqual(self.case.consecutive_failures, 0)

    def test_mixed_sources_only_scheduler_counts(self):
        """manual/batch 失败穿插不计数：仅 scheduler 失败累加到达阈值才告警"""
        with patch.object(EmailNotifier, '_send_with_retry', return_value=True) as mock_send:
            self._run_terminal(self.case, 'failed', 'scheduler')  # 1
            self._run_terminal(self.case, 'failed', 'manual')     # 不计
            self._run_terminal(self.case, 'failed', 'batch')      # 不计
            self._run_terminal(self.case, 'failed', 'scheduler')  # 2
            mock_send.assert_not_called()
            self._run_terminal(self.case, 'failed', 'scheduler')  # 3 → 告警
            mock_send.assert_called_once()
        self.case.refresh_from_db()
        self.assertEqual(self.case.consecutive_failures, ALERT_THRESHOLD)


class CaseLevelCounterTest(MonitorDebounceTestBase):
    """计数器用例级隔离：同项目多监控用例互不影响。"""

    def setUp(self):
        super().setUp()
        self.case_a = self._make_case('监控用例A')
        self.case_b = self._make_case('监控用例B')

    def test_counters_isolated_per_case(self):
        """A/B 各自计数：A 达阈值告警时 B 不受影响、不误报"""
        with patch.object(EmailNotifier, '_send_with_retry', return_value=True) as mock_send:
            for _ in range(ALERT_THRESHOLD - 1):
                self._run_terminal(self.case_a, 'failed', 'scheduler')
            self._run_terminal(self.case_b, 'failed', 'scheduler')
            mock_send.assert_not_called()  # A=2、B=1 均未达阈值
            self._run_terminal(self.case_a, 'failed', 'scheduler')  # A=3 → 告警
            mock_send.assert_called_once()
            self.assertIn('监控用例A', mock_send.call_args[0][0])
        self.case_a.refresh_from_db()
        self.case_b.refresh_from_db()
        self.assertEqual(self.case_a.consecutive_failures, ALERT_THRESHOLD)
        self.assertEqual(self.case_b.consecutive_failures, 1)

    def test_recovery_only_resets_that_case(self):
        """A 恢复只清 A 的计数：B 的失败记录保留"""
        self.case_a.consecutive_failures = 3
        self.case_a.save(update_fields=['consecutive_failures'])
        self.case_b.consecutive_failures = 2
        self.case_b.save(update_fields=['consecutive_failures'])
        with patch.object(EmailNotifier, '_send_with_retry', return_value=True) as mock_send:
            self._run_terminal(self.case_a, 'success', 'scheduler')
            mock_send.assert_called_once()
            self.assertIn('监控用例A', mock_send.call_args[0][0])
        self.case_a.refresh_from_db()
        self.case_b.refresh_from_db()
        self.assertEqual(self.case_a.consecutive_failures, 0)
        self.assertEqual(self.case_b.consecutive_failures, 2)
