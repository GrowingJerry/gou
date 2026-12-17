"""邮件告警服务（P4-J2）。

- 发送通道走 settings.MAILERS（Django 6.1）：dev 默认 console backend（邮件全文落日志），
  prod 配 SMTP_HOST/SMTP_PORT/SMTP_USER/SMTP_AUTH_CODE 环境变量即真实发送；
- 连续失败计数存 DB（TestCase.consecutive_failures，#54 起下沉到用例级），跨进程共享、重启不丢；
- 告警触发点：ExecutionService.transition_status 终态钩子（transaction.on_commit），
  由 handle_run_finished 统一判定——仅 trigger_type='scheduler'（监控调度）的报告推进
  告警状态机，手动/批量执行不影响连续失败计数与告警（#54 防抖失真修复）。
"""
import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.utils import timezone

from apps.ui_auto.models import ProjectConfig, TestCase, TestReport

logger = logging.getLogger(__name__)

ALERT_THRESHOLD = getattr(settings, 'MONITOR_ALERT_THRESHOLD', 3)  # 连续失败 N 次才告警
SEND_MAX_RETRY = 3


class EmailNotifier:
    """单个项目的邮件告警器（用例级失败防抖告警 / 恢复通知）。"""

    def __init__(self, project_id: int):
        self.project_id = project_id
        config = ProjectConfig.objects.select_related('project').filter(project_id=project_id).first()
        if config is None:
            raise ProjectConfig.DoesNotExist(f'项目 {project_id} 无配置')
        self.config = config
        self.project_name = config.project.name
        self.recipients = self._parse_recipients(config.monitor_email)

    @staticmethod
    def _parse_recipients(email_str: str) -> list[str]:
        """解析逗号分隔的收件人列表（去空白、去空项）。"""
        if not email_str:
            return []
        return [e.strip() for e in email_str.split(',') if e.strip()]

    # ---- 连续失败计数（用例级，DB 原子更新） ----

    def _increment_failure_count(self, case) -> int:
        with transaction.atomic():
            locked = TestCase.objects.select_for_update().get(pk=case.pk)
            locked.consecutive_failures += 1
            locked.save(update_fields=['consecutive_failures', 'updated_at'])
            case.consecutive_failures = locked.consecutive_failures
            return locked.consecutive_failures

    def _reset_failure_count(self, case):
        with transaction.atomic():
            locked = TestCase.objects.select_for_update().get(pk=case.pk)
            locked.consecutive_failures = 0
            locked.save(update_fields=['consecutive_failures', 'updated_at'])
            case.consecutive_failures = 0

    # ---- 发送 ----

    def _send_with_retry(self, subject: str, html_body: str) -> bool:
        """走 settings.MAILERS 发送 HTML 邮件，失败重试 SEND_MAX_RETRY 次。"""
        if not self.recipients:
            logger.warning(f'项目 {self.project_id} 未配置监控收件人，跳过邮件发送')
            return False

        msg = EmailMultiAlternatives(
            subject=subject,
            body='请使用支持 HTML 的邮件客户端查看。',
            from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', None) or 'monitor@localhost',
            to=self.recipients,
        )
        msg.attach_alternative(html_body, 'text/html')

        for attempt in range(1, SEND_MAX_RETRY + 1):
            try:
                msg.send()
                logger.info(f'邮件发送成功: project={self.project_name}, '
                            f'recipients={self.recipients}, subject={subject}')
                return True
            except Exception as e:
                logger.warning(f'邮件发送失败（第 {attempt}/{SEND_MAX_RETRY} 次）: {e}')
        logger.error(f'邮件发送最终失败: project={self.project_name}, subject={subject}')
        return False

    # ---- 告警 / 恢复 ----

    def notify_failure(self, case, summary: dict) -> bool:
        """失败告警（该用例连续失败达阈值才发送）。summary: {total, passed, failed, host}"""
        count = self._increment_failure_count(case)
        if count < ALERT_THRESHOLD:
            logger.info(f'用例 {case.id} 连续失败 {count}/{ALERT_THRESHOLD}，暂不发送告警')
            return False

        subject = f'【监控告警】{self.project_name} 用例「{case.name}」连续失败 {count} 次'
        body = f'''
        <h2>监控告警 - {self.project_name}</h2>
        <p><strong>监控用例：</strong>{case.name}</p>
        <p><strong>执行环境：</strong>{summary.get('host', 'N/A')}</p>
        <p><strong>总计：</strong>{summary.get('total', 0)}</p>
        <p><strong>通过：</strong>{summary.get('passed', 0)}</p>
        <p><strong>失败：</strong>{summary.get('failed', 0)}</p>
        <p><strong>连续失败次数：</strong>{count}</p>
        <p><strong>时间：</strong>{timezone.now().strftime('%Y-%m-%d %H:%M:%S')}</p>
        <p>请及时检查测试环境及脚本。</p>
        '''
        return self._send_with_retry(subject, body)

    def notify_recovery(self, case) -> bool:
        """恢复通知（该用例此前有失败记录才发，发完清零）。"""
        if case.consecutive_failures <= 0:
            return False
        previous = case.consecutive_failures
        subject = f'【监控恢复】{self.project_name} 用例「{case.name}」已恢复正常'
        body = f'''
        <h2>监控恢复 - {self.project_name}</h2>
        <p>监控用例「{case.name}」已恢复正常运行（此前连续失败 {previous} 次）。</p>
        <p><strong>时间：</strong>{timezone.now().strftime('%Y-%m-%d %H:%M:%S')}</p>
        '''
        sent = self._send_with_retry(subject, body)
        self._reset_failure_count(case)  # 无论发送成功与否都清零，避免重复骚扰
        return sent


def handle_run_finished(report_id: int):
    """run 进入终态后的告警判定钩子（由 transition_status 的 on_commit 触发）。

    仅监控调度触发（trigger_type='scheduler'）、用例参与监控（join_monitor）
    且项目监控开启时介入；手动/批量执行不推进告警状态机（#54）：
    - failed/timeout → 用例连续失败计数 +1，达阈值发告警
    - success → 有失败记录则发恢复通知并清零
    """
    try:
        report = TestReport.objects.select_related('case', 'project').get(id=report_id)
    except TestReport.DoesNotExist:
        return
    if report.trigger_type != 'scheduler':
        return
    if report.aborted:
        # #50 审核 P7：用户主动终止的监控 run 不推进告警状态机（「自己终止却收告警」）
        logger.info(f'监控告警跳过：run 被用户主动终止: run_id={report_id}')
        return
    case = report.case
    if case is None or not case.join_monitor:
        return
    config = ProjectConfig.objects.filter(project_id=report.project_id).first()
    if config is None or not config.monitor_enabled:
        return

    notifier = EmailNotifier(report.project_id)
    summary = {'total': report.total, 'passed': report.passed,
               'failed': report.failed, 'host': report.host}
    if report.status in ('failed', 'timeout'):
        notifier.notify_failure(case, summary)
    elif report.status == 'success':
        notifier.notify_recovery(case)
