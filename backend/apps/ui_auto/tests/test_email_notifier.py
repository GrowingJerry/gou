"""邮件告警服务单元测试（P4-J2；#54 起：用例级连续失败计数 + 仅 scheduler 报告推进告警）。

注意：ProjectConfig 由 post_save 信号自动创建（OneToOne），测试只能改字段不能 create。
发送层统一 patch EmailNotifier._send_with_retry，不触碰真实邮件通道。
"""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import ProjectConfig
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport
from apps.ui_auto.services.email_notifier import (
    ALERT_THRESHOLD, EmailNotifier, handle_run_finished,
)
from apps.ui_auto.services.execution import ExecutionService


class EmailNotifierTest(TestCase):
    """收件人解析 / 用例级 DB 计数 / 防抖告警 / 恢复通知。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.config = ProjectConfig.objects.get(project=self.project)
        self.config.monitor_email = 'a@example.com, b@example.com'
        self.config.monitor_host = 'https://example.com'
        self.config.save(update_fields=['monitor_email', 'monitor_host'])
        self.case = UiTestCase.objects.create(
            project=self.project, name='监控用例', join_monitor=True, created_by=self.user)
        self.notifier = EmailNotifier(self.project.id)

    def test_parse_recipients(self):
        recipients = EmailNotifier._parse_recipients('a@x.com, b@x.com ,, c@x.com ')
        self.assertEqual(recipients, ['a@x.com', 'b@x.com', 'c@x.com'])

    def test_parse_recipients_empty(self):
        self.assertEqual(EmailNotifier._parse_recipients(''), [])
        self.assertEqual(EmailNotifier._parse_recipients(None), [])

    def test_failure_count_db_backed(self):
        """计数落 DB（用例级）：增加/读取/重置"""
        self.assertEqual(self.case.consecutive_failures, 0)
        self.notifier._increment_failure_count(self.case)
        self.notifier._increment_failure_count(self.case)
        self.case.refresh_from_db()
        self.assertEqual(self.case.consecutive_failures, 2)

        self.notifier._reset_failure_count(self.case)
        self.case.refresh_from_db()
        self.assertEqual(self.case.consecutive_failures, 0)

    def test_notify_failure_below_threshold_no_send(self):
        """连续失败 < 阈值：只计数不发邮件"""
        summary = {'total': 5, 'passed': 0, 'failed': 5, 'host': 'https://example.com'}
        with patch.object(EmailNotifier, '_send_with_retry') as mock_send:
            for _ in range(ALERT_THRESHOLD - 1):
                self.notifier.notify_failure(self.case, summary)
            mock_send.assert_not_called()
        self.case.refresh_from_db()
        self.assertEqual(self.case.consecutive_failures, ALERT_THRESHOLD - 1)

    def test_notify_failure_at_threshold_sends(self):
        """连续失败达到阈值：发送告警邮件（主题含项目名与用例名）"""
        summary = {'total': 5, 'passed': 0, 'failed': 5, 'host': 'https://example.com'}
        with patch.object(EmailNotifier, '_send_with_retry', return_value=True) as mock_send:
            for _ in range(ALERT_THRESHOLD):
                self.notifier.notify_failure(self.case, summary)
            mock_send.assert_called_once()
            subject = mock_send.call_args[0][0]
            self.assertIn('监控告警', subject)
            self.assertIn('Test Project', subject)
            self.assertIn('监控用例', subject)

    def test_notify_recovery_sends_and_resets(self):
        """有失败记录时恢复：发恢复通知 + 计数清零"""
        self.case.consecutive_failures = 3
        self.case.save(update_fields=['consecutive_failures'])
        notifier = EmailNotifier(self.project.id)
        with patch.object(EmailNotifier, '_send_with_retry', return_value=True) as mock_send:
            result = notifier.notify_recovery(self.case)
            self.assertTrue(result)
            mock_send.assert_called_once()
            self.assertIn('监控恢复', mock_send.call_args[0][0])
        self.case.refresh_from_db()
        self.assertEqual(self.case.consecutive_failures, 0)

    def test_notify_recovery_no_prior_failure(self):
        """无失败记录时恢复：不发邮件"""
        with patch.object(EmailNotifier, '_send_with_retry') as mock_send:
            result = self.notifier.notify_recovery(self.case)
            self.assertFalse(result)
            mock_send.assert_not_called()

    def test_send_skipped_without_recipients(self):
        """无收件人：不发邮件，返回 False"""
        self.config.monitor_email = ''
        self.config.save(update_fields=['monitor_email'])
        notifier = EmailNotifier(self.project.id)
        result = notifier._send_with_retry('主题', '<p>正文</p>')
        self.assertFalse(result)


class HandleRunFinishedTest(TestCase):
    """终态钩子：仅 scheduler 触发 + 监控用例 + 监控开启时介入。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.config = ProjectConfig.objects.get(project=self.project)
        self.config.monitor_enabled = True
        self.config.monitor_email = 'a@example.com'
        self.config.monitor_host = 'https://example.com'
        self.config.save(update_fields=['monitor_enabled', 'monitor_email', 'monitor_host'])
        self.monitor_case = UiTestCase.objects.create(
            project=self.project, name='监控用例', join_monitor=True, created_by=self.user)
        self.normal_case = UiTestCase.objects.create(
            project=self.project, name='普通用例', join_monitor=False, created_by=self.user)

    def _finish_run(self, case, status, trigger_type='scheduler'):
        run = ExecutionService.create_run(case.id, 'https://example.com')
        TestReport.objects.filter(id=run.id).update(trigger_type=trigger_type)
        ExecutionService.transition_status(run.id, 'running')
        return ExecutionService.transition_status(
            run.id, status, total=3, passed=3 if status == 'success' else 0,
            failed=0 if status == 'success' else 3)

    def test_failed_run_increments_count(self):
        report = self._finish_run(self.monitor_case, 'failed')
        handle_run_finished(report.id)
        self.monitor_case.refresh_from_db()
        self.assertEqual(self.monitor_case.consecutive_failures, 1)

    def test_timeout_run_counts_as_failure(self):
        report = self._finish_run(self.monitor_case, 'timeout')
        handle_run_finished(report.id)
        self.monitor_case.refresh_from_db()
        self.assertEqual(self.monitor_case.consecutive_failures, 1)

    def test_success_run_triggers_recovery(self):
        self.monitor_case.consecutive_failures = 2
        self.monitor_case.save(update_fields=['consecutive_failures'])
        report = self._finish_run(self.monitor_case, 'success')
        with patch.object(EmailNotifier, '_send_with_retry', return_value=True) as mock_send:
            handle_run_finished(report.id)
            mock_send.assert_called_once()
        self.monitor_case.refresh_from_db()
        self.assertEqual(self.monitor_case.consecutive_failures, 0)

    def test_manual_run_skipped(self):
        """手动执行（trigger_type='manual'）：不介入"""
        report = self._finish_run(self.monitor_case, 'failed', trigger_type='manual')
        handle_run_finished(report.id)
        self.monitor_case.refresh_from_db()
        self.assertEqual(self.monitor_case.consecutive_failures, 0)

    def test_batch_run_skipped(self):
        """批量执行（trigger_type='batch'）：不介入"""
        report = self._finish_run(self.monitor_case, 'failed', trigger_type='batch')
        handle_run_finished(report.id)
        self.monitor_case.refresh_from_db()
        self.assertEqual(self.monitor_case.consecutive_failures, 0)

    def test_normal_case_skipped(self):
        """非监控用例（join_monitor=False）：不介入"""
        report = self._finish_run(self.normal_case, 'failed')
        handle_run_finished(report.id)
        self.normal_case.refresh_from_db()
        self.assertEqual(self.normal_case.consecutive_failures, 0)

    def test_monitor_disabled_skipped(self):
        """项目监控关闭：不介入"""
        self.config.monitor_enabled = False
        self.config.save(update_fields=['monitor_enabled'])
        report = self._finish_run(self.monitor_case, 'failed')
        handle_run_finished(report.id)
        self.monitor_case.refresh_from_db()
        self.assertEqual(self.monitor_case.consecutive_failures, 0)

    def test_deleted_case_skipped(self):
        """用例已删（SET_NULL）：不报错不介入"""
        report = self._finish_run(self.monitor_case, 'failed')
        report.case = None
        report.save(update_fields=['case'])
        handle_run_finished(report.id)  # 不应抛异常
        self.monitor_case.refresh_from_db()
        self.assertEqual(self.monitor_case.consecutive_failures, 0)

    def test_alert_fires_via_transition_hook(self):
        """端到端钩子：transition_status 进入终态 → on_commit 触发告警"""
        with patch.object(EmailNotifier, '_send_with_retry', return_value=True) as mock_send:
            for _ in range(ALERT_THRESHOLD):
                run = ExecutionService.create_run(self.monitor_case.id, 'https://example.com')
                TestReport.objects.filter(id=run.id).update(trigger_type='scheduler')
                ExecutionService.transition_status(run.id, 'running')
                with self.captureOnCommitCallbacks(execute=True) as callbacks:
                    ExecutionService.transition_status(run.id, 'failed', total=3, passed=0, failed=3)
                self.assertEqual(len(callbacks), 1)  # 确认钩子已注册并执行
            mock_send.assert_called_once()  # 第 3 次失败触发告警
        self.monitor_case.refresh_from_db()
        self.assertEqual(self.monitor_case.consecutive_failures, ALERT_THRESHOLD)
