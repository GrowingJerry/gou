"""执行引擎服务层：创建运行记录、状态机管理、幂数防护、超时清理。"""
import logging
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.ui_auto.models import TestCase, TestReport

logger = logging.getLogger(__name__)


def _burn_pre_context_file(run_id: int):
    """P4 即焚物理化：删除 client_runtime/reports/run_<id>/pre_context.json。

    best-effort：文件不存在/删除失败均不报错（凭证文件不随 run 滞留磁盘）。
    """
    try:
        (Path(settings.BASE_DIR) / 'client_runtime' / 'reports'
         / f'run_{run_id}' / 'pre_context.json').unlink(missing_ok=True)
    except OSError as e:
        logger.warning(f'编排上下文文件删除失败（忽略）: run_id={run_id}, {e}')

# 合法状态流转：queued → running → success/failed/timeout；queued → failed（启动失败）；
# queued → blocked（US-REUSE-01 前置未通过，本用例不执行直接置终态）
ALLOWED_TRANSITIONS = {
    'queued': ['running', 'failed', 'blocked'],
    'running': ['success', 'failed', 'timeout'],
    'success': [],
    'failed': [],
    'timeout': [],
    'blocked': [],
}


def _safe_recompute_suite_run(suite_run_id: int):
    """集运行聚合是派生数据：重算异常只记日志，不得影响回传/终止等主链路响应。"""
    try:
        from apps.ui_auto.services.suite_service import recompute_suite_run
        recompute_suite_run(suite_run_id)
    except Exception:
        logger.exception(f'集运行聚合重算失败（不影响主流程）: suite_run={suite_run_id}')


class ExecutionService:
    """执行服务类，管理运行记录的生命周期"""

    @staticmethod
    def create_run(case_id: int, host: str, created_by=None, trigger_type='manual',
                   allow_duplicate=False, suite_run=None) -> TestReport:
        """创建单次运行记录（queued）。同用例已有 queued/running 记录时抛 409 语义异常。
        trigger_type 打标触发来源（#54）：manual/scheduler/batch，仅 scheduler 推进告警。

        allow_duplicate：US-SUITE-01 AC 边界 2 专用——集运行允许同用例并发（同集可并发
        多个 SuiteRun），因此跳过「同用例执行中」守卫；手动/批量执行保持原守卫。
        suite_run：写入 TestReport.suite_run_id，供集聚合回算。
        """
        case = TestCase.objects.select_related('project').get(id=case_id)

        if not allow_duplicate:
            existing = TestReport.objects.filter(
                case_id=case_id, status__in=['queued', 'running']
            ).exists()
            if existing:
                raise ValidationError('该用例已有正在执行的任务，请勿重复触发')

        with transaction.atomic():
            report = TestReport.objects.create(
                project=case.project,
                case=case,
                host=host,
                status='queued',
                started_at=timezone.now(),
                created_by=created_by,
                trigger_type=trigger_type,
                suite_run=suite_run,
            )
            logger.info(f'创建运行记录: run_id={report.id}, case_id={case_id}, host={host}, '
                        f'suite_run={getattr(suite_run, "id", None)}')
            try:
                from apps.test_mgmt.models import ActivityLog

                ActivityLog.objects.create(
                    project=case.project,
                    actor=created_by,
                    created_by=created_by,
                    module='ui-auto',
                    action='execute',
                    target=f'用例 {case.name}'[:200],
                    detail={
                        'run_id': report.id,
                        'case_id': case.pk,
                        'trigger': trigger_type,
                        'host': host,
                    },
                )
            except Exception:  # 审计失败不影响执行
                logger.exception('UI 自动化执行操作记录写入失败: run_id=%s', report.id)
            return report

    @staticmethod
    def transition_status(report_id: int, new_status: str, **kwargs) -> TestReport:
        """状态机转换（select_for_update 必须在 atomic 内才生效）。"""
        with transaction.atomic():
            report = TestReport.objects.select_for_update().get(id=report_id)

            if report.status not in ALLOWED_TRANSITIONS:
                raise ValidationError(f'非法状态: {report.status}')
            if new_status not in ALLOWED_TRANSITIONS[report.status]:
                raise ValidationError(f'不允许从 {report.status} 转换到 {new_status}')

            report.status = new_status
            # blocked 与 success/failed/timeout 同为终态：写 finished_at
            if new_status in ('success', 'failed', 'timeout', 'blocked'):
                report.finished_at = timezone.now()
            for field in ('run_pid', 'total', 'passed', 'failed', 'html_path', 'pre_runs',
                          'aborted', 'error_info'):
                if field in kwargs:
                    setattr(report, field, kwargs[field])

            report.save(update_fields=['status', 'finished_at', 'run_pid', 'total',
                                       'passed', 'failed', 'html_path', 'pre_runs',
                                       'aborted', 'error_info', 'updated_at'])
            logger.info(f'运行状态变更: run_id={report_id} → {new_status}')
            if new_status in ('success', 'failed', 'timeout', 'blocked'):
                # #53：进终态即时吊销随该 run 签发的执行临时 Token；
                # 回传链路（report_result）中统计/报告已先于状态收口落库，吊销不影响本次回传
                from apps.core.token_service import revoke_tokens_by_run
                revoke_tokens_by_run(report_id)
                # P4：编排上下文临时文件随终态物理删除（四终态同口径）；
                # 注意 DB 的 session_state_export 不在此清——前置 run 终态时编排尚未消费，
                # 清了会断链，DB 清理保持「派发后即焚」时点
                _burn_pre_context_file(report_id)
            if new_status in ('success', 'failed', 'timeout'):
                # 监控告警钩子：事务提交后再判定（发邮件等慢操作不能放在事务里）；
                # 覆盖手动执行/监控派发/进程超时经状态机收口的终态路径
                #（cleanup_stale_runs 滞留收割走 bulk update，不经本钩子）
                from apps.ui_auto.services.email_notifier import handle_run_finished
                transaction.on_commit(lambda: handle_run_finished(report_id))
            if new_status in ('success', 'failed', 'timeout', 'blocked') and report.suite_run_id:
                # US-SUITE-01：集运行聚合触发点（回传即算，R-2）；事务提交后再重算，
                # 避免读到本事务未提交的终态；派生数据异常不影响主链路
                suite_run_id = report.suite_run_id
                transaction.on_commit(lambda: _safe_recompute_suite_run(suite_run_id))
            return report

    @staticmethod
    def get_running_count() -> int:
        """当前正在运行的任务数（用于全局执行预算 MAX_GLOBAL_RUNS）。"""
        return TestReport.objects.filter(status__in=['queued', 'running']).count()

    @staticmethod
    def cleanup_stale_runs(timeout_minutes: int = 30):
        """清理超时记录（调度巡检 + 队列启动扫描共用）：running 按 started_at、
        滞留 queued（重启后内存队列已空无人消费）按 created_at，统一置 timeout。
        bulk update 不经 transition_status 钩子，此处旁路补做终态清理：
        删 pre_context.json + 清空滞留 run 的 session_state_export（永不派发的导出不留滞）。
        返回清理条数。"""
        cutoff = timezone.now() - timezone.timedelta(minutes=timeout_minutes)
        now = timezone.now()
        stale_ids = list(TestReport.objects.filter(
            status='running', started_at__lt=cutoff,
        ).values_list('id', flat=True))
        stale_ids += list(TestReport.objects.filter(
            status='queued', created_at__lt=cutoff,
        ).values_list('id', flat=True))
        # US-SUITE-01：bulk update 不经 transition_status，先记住涉及的集运行，更新后补聚合
        suite_run_ids = set(TestReport.objects.filter(
            id__in=stale_ids, suite_run__isnull=False,
        ).values_list('suite_run_id', flat=True))
        count = TestReport.objects.filter(
            status='running', started_at__lt=cutoff,
        ).update(status='timeout', finished_at=now)
        count += TestReport.objects.filter(
            status='queued', created_at__lt=cutoff,
        ).update(status='timeout', finished_at=now)
        if suite_run_ids:
            for suite_run_id in suite_run_ids:
                _safe_recompute_suite_run(suite_run_id)
        if stale_ids:
            for rid in stale_ids:
                _burn_pre_context_file(rid)
            TestReport.objects.filter(
                id__in=stale_ids, session_state_export__isnull=False,
            ).update(session_state_export=None, updated_at=now)
        if count:
            logger.info(f'清理超时运行/滞留排队记录: {count} 条')
        return count
