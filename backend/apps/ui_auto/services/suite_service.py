"""测试集运行服务（US-SUITE-01）：发起集运行、聚合回算。

口径：
- 环境定值 BR-3：Suite.environment 覆盖发起时的已激活环境；
- 登录态 BR-4：TestCase.auth_profile > Suite.auth_profile > 环境默认 > 匿名（解析在执行器）；
- 聚合 BR-1：queued → running → success/failed/partial；timeout 计入失败；
- 并发 AC 边界 2：集运行跳过「同用例执行中」守卫（allow_duplicate），同集可并发多轮。
- US-PLAN-02：计划阶段运行（trigger_source='plan'）进入终态后经 on_commit 回推计划推进。
- US-PLAN-03：计划阶段失败项重跑（trigger_source='retry'）复用同一聚合与回推链路，
  计划侧按门禁规则重放（见 plan_service._replay_gate_after_retry）。
"""
import logging

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.utils import timezone

from apps.core.utils.validators import is_valid_host
from apps.ui_auto.models import PlanRun, SuiteRun, TestCase, TestReport, TestSuite
from apps.ui_auto.services.execution import ExecutionService

logger = logging.getLogger(__name__)


def member_cases(suite):
    """集内有效成员用例（排除试跑临时用例；跨项目脏数据一并过滤）。"""
    case_ids = suite.members.values_list('case_id', flat=True)
    return list(
        TestCase.objects
        .filter(id__in=case_ids, project_id=suite.project_id, is_temp=False)
        .select_related('project')
        .order_by('id')
    )


def resolve_run_host(suite, host: str = None) -> str:
    """BR-3：Suite.environment 优先，其次发起时传入的已激活环境。"""
    value = (suite.environment or host or '').strip()
    if not value:
        raise ValidationError('缺少执行环境：请为测试集设置环境，或在运行对话框选择环境')
    if not is_valid_host(value):
        raise ValidationError(
            '环境地址格式不正确（需 http(s):// 完整 URL，如 https://example.com）')
    return value


class SuiteRunConflict(Exception):
    """并发发起集运行时轮次分配冲突（重试后仍撞唯一约束）——视图转 409。"""


def _create_run_records(suite, cases, user, run_host, trigger_source='single',
                        plan_run_id=None, stage_no=None):
    """建 SuiteRun + 逐条 TestReport（事务内），撞 run_no 唯一约束时重试。

    select_for_update 在 PostgreSQL 串行化，但 SQLite 下是 no-op；唯一约束是最终兜底，
    这里把兜底从「IntegrityError → 500」收敛成一次可重试的竞争。
    """
    for attempt in range(3):
        try:
            with transaction.atomic():
                locked = TestSuite.objects.select_for_update().get(pk=suite.pk)
                last_no = (SuiteRun.objects.filter(suite=locked)
                           .order_by('-run_no').values_list('run_no', flat=True).first())
                suite_run = SuiteRun.objects.create(
                    suite=locked,
                    run_no=(last_no or 0) + 1,
                    status='queued',
                    total=len(cases),
                    trigger_source=trigger_source,
                    plan_run_id=plan_run_id,
                    stage_no=stage_no,
                    started_at=timezone.now(),
                    created_by=user,
                )
                pending = []
                for case in cases:
                    report = ExecutionService.create_run(
                        case.id, run_host, created_by=user, trigger_type='batch',
                        allow_duplicate=True, suite_run=suite_run)
                    pending.append((case, report))
            return suite_run, pending
        except IntegrityError:
            logger.warning(f'集运行轮次冲突，重试 {attempt + 1}/3: suite={suite.id}')
    raise SuiteRunConflict('测试集运行并发冲突，请稍后重试')


def start_suite_run(suite: TestSuite, user=None, host: str = None, *,
                    trigger_source: str = 'single', plan_run_id: int = None,
                    stage_no: int = None, allow_empty: bool = False,
                    case_ids=None):
    """发起一轮集运行：建 SuiteRun + 逐条 TestReport 并发入队。

    返回 (suite_run, run_ids)。空集/环境缺失抛 ValidationError（视图转 400）；
    轮次分配重试耗尽抛 SuiteRunConflict（视图转 409）。

    US-PLAN-02 扩展（single 路径行为不变）：trigger_source='plan' 时登记计划运行与
    阶段号，供聚合收口后回推计划推进；allow_empty=True 允许空集发起（建 total=0 的
    SuiteRun，聚合自然判 failed，交给阶段门禁裁定）。
    US-PLAN-03：case_ids 非空时只跑给定用例（保持集内成员顺序），供「重跑失败项」
    复用；None=跑全集成员（single/plan 路径零变化）。
    """
    run_host = resolve_run_host(suite, host)
    cases = member_cases(suite)
    if case_ids is not None:
        selected = set(case_ids)
        cases = [case for case in cases if case.id in selected]
    if not cases and not allow_empty:
        raise ValidationError('请先添加用例')

    suite_profile = suite.auth_profile
    profile_id = suite_profile.id if suite_profile else None

    suite_run, pending = _create_run_records(
        suite, cases, user, run_host, trigger_source=trigger_source,
        plan_run_id=plan_run_id, stage_no=stage_no)
    # 事务提交后再派发：worker 必须在 DB 里能读到 queued 报告，否则会「状态异常跳过」
    # （Redis 队列不感知事务，事务内入队会先被消费，只能等 processing 恢复重投）
    run_ids = []
    for case, report in pending:
        try:
            _dispatch(case, report, run_host, user, profile_id)
        except Exception as e:  # 单条派发失败不拖垮整轮：置 failed 参与聚合
            logger.exception(f'集运行派发失败: suite_run={suite_run.id}, '
                             f'case={case.id}, run={report.id}: {e}')
            try:
                ExecutionService.transition_status(report.id, 'failed')
            except Exception as transition_error:
                logger.warning(f'派发失败兜底置终态异常: run={report.id}, {transition_error}')
        run_ids.append(report.id)
    # 统一回算：仍有 queued/running 则 running，全部终态则直接收口
    suite_run = recompute_suite_run(suite_run.id) or suite_run

    logger.info(f'测试集运行已发起: suite={suite.id}, suite_run={suite_run.id}, '
                f'run_no={suite_run.run_no}, cases={len(cases)}, host={run_host}')
    return suite_run, run_ids


def _dispatch(case, report, host, user, suite_auth_profile_id):
    """按用例是否有前置链选择编排/直投，口径与 run_batch 一致。"""
    from apps.ui_auto.services.execution_queue import executor

    if case.pre_cases:
        executor.enqueue_orchestration(
            report.id, case.id, host, user_id=getattr(user, 'id', None),
            trigger_type='batch', suite_auth_profile_id=suite_auth_profile_id,
            allow_duplicate=True)
        return

    from apps.core.token_service import generate_token
    run_token = generate_token(case.project_id, subsystem='ui', created_by=user,
                               deactivate_existing=False, run_id=report.id)
    executor.enqueue(
        report.id, case.id, host, retry_count=case.retry_counts, token=run_token,
        ignore_https_errors=case.project.ignore_https_errors,
        viewport=case.viewport,
        suite_auth_profile_id=suite_auth_profile_id)


def recompute_suite_run(suite_run_id: int):
    """按集内报告重算 SuiteRun 计数与终态（回传即算 + 超时收割兜底共用）。

    终态判定：全部 success → success；无 success → failed；其余 → partial。
    US-PLAN-02（BR-4）：本次重算刚好从 queued/running 进入终态的计划阶段运行，
    在事务提交后回推计划推进——避免计划读到未提交终态；US-PLAN-03 的失败重跑
    （trigger_source='retry'）同样回推，由计划侧重放门禁。
    """
    with transaction.atomic():
        suite_run = (SuiteRun.objects.select_for_update()
                     .filter(pk=suite_run_id).first())
        if suite_run is None:
            return None

        was_active = suite_run.status in ('queued', 'running')
        counts = {row['status']: row['n'] for row in
                  TestReport.objects.filter(suite_run_id=suite_run_id)
                  .values('status').annotate(n=Count('id'))}
        pass_count = counts.get('success', 0)
        # timeout 与 failed 同属未通过（超时即失败语义）
        fail_count = counts.get('failed', 0) + counts.get('timeout', 0)
        blocked_count = counts.get('blocked', 0)
        active = counts.get('queued', 0) + counts.get('running', 0)
        total = suite_run.total or (pass_count + fail_count + blocked_count)

        now = timezone.now()
        suite_run.pass_count = pass_count
        suite_run.fail_count = fail_count
        suite_run.blocked_count = blocked_count
        suite_run.pass_rate = round(pass_count / total * 100, 2) if total else 0.0

        if active:
            suite_run.status = 'running'
        elif pass_count == total and total:
            suite_run.status = 'success'
        elif pass_count == 0:
            suite_run.status = 'failed'
        else:
            suite_run.status = 'partial'
        if not active:
            suite_run.finished_at = suite_run.finished_at or now
            if suite_run.started_at:
                suite_run.duration = max(
                    0, int((suite_run.finished_at - suite_run.started_at).total_seconds()))
        suite_run.save(update_fields=[
            'status', 'pass_count', 'fail_count', 'blocked_count', 'pass_rate',
            'duration', 'finished_at', 'updated_at'])

    if was_active and not active and suite_run.trigger_source in ('plan', 'retry') \
            and suite_run.plan_run_id:
        # 事务外登记：提交后才允许计划侧读到终态；重复重算不再回推（已离开活动态）
        suite_run_id_value = suite_run.id
        transaction.on_commit(lambda: _notify_plan_stage(suite_run_id_value))
    return suite_run


def _notify_plan_stage(suite_run_id: int):
    """计划阶段推进钩子（US-PLAN-02 BR-4 / US-PLAN-03 重跑重放）：计划编排是派生
    数据，异常不得反噬主链路。

    兜底：推进抛错时尽力把该轮 PlanRun 置 failed 并留痕，避免计划永久卡在 running
    （与 _safe_recompute_suite_run 同族「派生数据异常不影响回传/聚合」口径）。
    """
    try:
        from apps.ui_auto.services import plan_service
        plan_service.handle_stage_finished(suite_run_id)
    except Exception:
        logger.exception(f'计划阶段推进失败（不影响集运行/回传）: suite_run={suite_run_id}')
        try:
            plan_run_id = (SuiteRun.objects.filter(id=suite_run_id)
                           .values_list('plan_run_id', flat=True).first())
            if plan_run_id:
                now = timezone.now()
                PlanRun.objects.filter(
                    id=plan_run_id, status__in=('running', 'paused')).update(
                    status='failed', error='阶段推进异常', finished_at=now,
                    updated_at=now)
        except Exception:
            logger.exception(f'计划运行兜底置 failed 失败（忽略）: suite_run={suite_run_id}')
