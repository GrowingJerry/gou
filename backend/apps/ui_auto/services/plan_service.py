"""计划执行服务（US-PLAN-02 启动/门禁推进；US-PLAN-03 重跑与人工门禁动作）。

口径：
- 推进事务边界（R-1）：集运行进入终态后由 recompute_suite_run 的 on_commit 回推
  handle_stage_finished，本模块再按门禁决定暂停 / 推进下一阶段 / 收口；
- 互斥（R-3）：应用层检查给友好 409，PlanRun 部分唯一约束兜住并发启动；
- 状态推进一律条件 UPDATE（CAS），不做读-改-写：重复回调、迟到终态天然幂等；
- manual 门禁总是 paused（含最后一阶段），继续后无下一阶段则按合并结果收口；
- US-PLAN-03 合并口径：阶段结果按用例合并全部轮次（plan + retry），报告 id 递增覆盖
  取最新一条；重跑收口后按门禁规则重放（manual 保持 paused / strict 非全过 failed /
  其余推进），终态判定以合并结果 + known_issues 覆盖关系为准。
"""
import logging
from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.ui_auto.models import PlanRun, PlanStage, SuiteRun, TestCase, TestPlan, TestReport
from apps.ui_auto.serializers import PlanRunSerializer, PlanRunStageProgressSerializer
from apps.ui_auto.services.suite_service import SuiteRunConflict, start_suite_run

logger = logging.getLogger(__name__)

# 进行中（占位互斥）与终态口径；conditional/aborted 由 US-PLAN-03 写入
PLAN_RUN_RUNNING_STATUSES = ('running', 'paused')
PLAN_RUN_TERMINAL_STATUSES = ('passed', 'failed', 'conditional', 'aborted')
SUITE_TERMINAL_STATUSES = ('success', 'failed', 'partial')
SUITE_ACTIVE_STATUSES = ('queued', 'running')
# 未通过口径：timeout 与 failed 同属未通过，blocked（前置未通过）同样计入
CASE_FAIL_STATUSES = ('failed', 'timeout', 'blocked')
CASE_STATUS_LABELS = {
    'queued': '排队中',
    'running': '执行中',
    'success': '通过',
    'failed': '失败',
    'timeout': '超时',
    'blocked': '前置失败',
}
# 合并后的阶段状态（stage_result）→ 进度行状态（A-2）
_STAGE_STATUS_MAP = {
    'running': 'running',
    'passed': 'passed',
    'partial': 'partial',
    'failed': 'failed',
}
# SuiteRun 聚合状态 → 合并后的阶段状态（无逐用例数据时的回退映射）
_SUITE_STATUS_MAP = {
    'queued': 'running',
    'running': 'running',
    'success': 'passed',
    'partial': 'partial',
    'failed': 'failed',
}

ERROR_MAX_LENGTH = 500
MSG_PLAN_NOT_ACTIVE = '仅进行中的计划可启动'
MSG_ACTIVE_RUN_EXISTS = '该计划有进行中的运行'
MSG_RUN_NO_CONFLICT = '计划运行并发冲突，请稍后重试'
MSG_NOT_CONTINUABLE = '当前状态不可继续'
MSG_STAGES_NOT_ALL_PASSED = '存在未通过阶段'
MSG_RETRY_NOT_PAUSED = '当前状态不可重跑'
MSG_RETRY_IN_PROGRESS = '有进行中的重跑'
MSG_RETRY_NO_FAILED = '当前阶段没有需要重跑的失败用例'
MSG_CONDITIONAL_EMPTY = '请选择需要标记为已知问题的用例'
MSG_CONDITIONAL_MISMATCH = '已知问题必须覆盖当前阶段全部失败项'
MSG_CONDITIONAL_DELETED = '存在已删除用例的失败项，无法登记已知问题，请重跑或终止'
MSG_ABORT_NOT_ALLOWED = '当前状态不可终止'


class PlanRunConflict(Exception):
    """计划启动互斥/轮次冲突（视图转 409）。"""


class PlanRunStateError(Exception):
    """计划运行状态不允许该操作（如非 paused 继续，视图转 409）。"""


def _clip_error(message) -> str:
    """错误文案截断到 PlanRun.error 的列宽（500）。"""
    return str(message)[:ERROR_MAX_LENGTH]


def _finish(plan_run, status: str, error: str = '') -> bool:
    """按显式状态收口（passed/failed/conditional）：仅 running/paused 命中（CAS）。"""
    now = timezone.now()
    return bool(
        PlanRun.objects
        .filter(id=plan_run.id, status__in=PLAN_RUN_RUNNING_STATUSES)
        .update(status=status, finished_at=now, error=_clip_error(error), updated_at=now)
    )


def _fail(plan_run, error) -> bool:
    """置 PlanRun failed 并留痕（仅 running/paused 命中），返回是否命中。"""
    return _finish(plan_run, 'failed', error)


def _pause(plan_run, stage_no) -> bool:
    """人工门禁：running 且停在当前阶段才置 paused（CAS，迟到/重复回调不误改）。"""
    return bool(
        PlanRun.objects
        .filter(id=plan_run.id, status='running', current_stage_no=stage_no)
        .update(status='paused', updated_at=timezone.now())
    )


def _next_stage_no(plan_id, from_stage_no):
    return (PlanStage.objects
            .filter(plan_id=plan_id, stage_no__gt=from_stage_no)
            .order_by('stage_no').values_list('stage_no', flat=True).first())


# ============ US-PLAN-03：阶段结果合并（plan + retry 多轮按用例取最新） ============

def _case_names(case_ids) -> dict:
    """{case_id: 用例名}（一次 in_bulk；不存在的用例 id 不出现）。"""
    ids = [case_id for case_id in case_ids if isinstance(case_id, int)]
    if not ids:
        return {}
    return {case.id: case.name for case in TestCase.objects.in_bulk(ids).values()}


def _case_key(row):
    """合并键：正常用例用 case_id；用例已删（case_id 为空）按报告 id 单列，避免互相覆盖。"""
    return row['case_id'] if row['case_id'] is not None else f'report-{row["id"]}'


def _report_rows(run_ids):
    """该阶段全部轮次的报告行（id 递增，供按用例覆盖取最新）。"""
    return list(
        TestReport.objects
        .filter(suite_run_id__in=list(run_ids))
        .order_by('id')
        .values('id', 'case_id', 'status', 'suite_run_id', 'duration_ms',
                'error_info', 'aborted', 'started_at', 'finished_at')
    )


def _duration_ms(row):
    """单条报告耗时：优先执行端回传，缺失时用起止时间兜底。"""
    if row['duration_ms'] is not None:
        return row['duration_ms']
    if row['started_at'] and row['finished_at']:
        delta = (row['finished_at'] - row['started_at']).total_seconds()
        return max(0, int(delta * 1000))
    return None


def _error_message(status, error_info, aborted=False) -> str:
    """失败原因文案：error_info.message > 状态兜底；非失败状态为空。"""
    info = error_info if isinstance(error_info, dict) else {}
    message = str(info.get('message') or '').strip()
    if message:
        return message[:500]
    if status == 'blocked':
        return '前置用例未通过'
    if status == 'timeout':
        return '执行超时'
    if status in CASE_FAIL_STATUSES:
        return '用户主动终止' if aborted else '执行失败'
    return ''


def _merge_stage_runs(runs, reports, name_map) -> dict:
    """把阶段全部轮次的结果按用例合并成最新快照（R-2 应用层合并）。

    计数/状态口径与 SuiteRun 聚合一致（timeout 计入 failed，blocked 单列）：
    有排队/执行中 → running；全 success → passed；无 success → failed；其余 partial。
    无逐用例数据（空集，或历史运行只有聚合行）时回退最近一轮的聚合计数与状态。
    """
    last = runs[-1]
    run_map = {run.id: run for run in runs}
    latest = {}
    for row in reports:
        latest[_case_key(row)] = row

    cases = {}
    counts = defaultdict(int)
    for key, row in latest.items():
        status = row['status']
        counts[status] += 1
        run = run_map.get(row['suite_run_id'])
        cases[key] = {
            'case_id': row['case_id'],
            'case_name': name_map.get(row['case_id'], '用例已删除'),
            'status': status,
            'status_display': CASE_STATUS_LABELS.get(status, status),
            'report_id': row['id'],
            'suite_run_id': row['suite_run_id'],
            'trigger_source': run.trigger_source if run is not None else 'plan',
            'duration_ms': _duration_ms(row),
            'error_info': row['error_info'],
            'error_message': _error_message(status, row['error_info'], row['aborted']),
        }

    active = (counts['queued'] + counts['running']) > 0 or any(
        run.status in SUITE_ACTIVE_STATUSES for run in runs)
    total = len(cases)
    result = {
        'run_ids': [run.id for run in runs],
        'last_run_id': last.id,
        'retry_rounds': sum(1 for run in runs if run.trigger_source == 'retry'),
        'duration': sum(run.duration or 0 for run in runs),
        'started_at': runs[0].started_at,
        'active': active,
    }
    if total:
        pass_count = counts['success']
        result.update({
            'total': total,
            'pass_count': pass_count,
            'fail_count': counts['failed'] + counts['timeout'],
            'blocked_count': counts['blocked'],
            'pass_rate': round(pass_count / total * 100, 2),
            'status': ('running' if active
                       else 'passed' if pass_count == total
                       else 'failed' if pass_count == 0 else 'partial'),
            'finished_at': None if active else last.finished_at,
            'cases': cases,
        })
        return result

    # 无逐用例数据：回退最近一轮聚合（空集阶段 → total=0/failed 与聚合口径一致）
    result.update({
        'total': last.total,
        'pass_count': last.pass_count,
        'fail_count': last.fail_count,
        'blocked_count': last.blocked_count,
        'pass_rate': last.pass_rate,
        'status': _SUITE_STATUS_MAP.get(last.status, 'failed'),
        'finished_at': last.finished_at if last.status not in SUITE_ACTIVE_STATUSES else None,
        'cases': cases,
    })
    return result


def stage_result(plan_run_id, stage_no):
    """单阶段合并结果（重跑/门禁重放用）；该阶段没有任何运行为 None。"""
    runs = list(SuiteRun.objects
                .filter(plan_run_id=plan_run_id, stage_no=stage_no).order_by('id'))
    if not runs:
        return None
    reports = _report_rows([run.id for run in runs])
    return _merge_stage_runs(runs, reports, _case_names(
        [row['case_id'] for row in reports]))


def stage_results(plan_run) -> dict:
    """批量合并：全部阶段各 2 次查询（SuiteRun + TestReport）+ 1 次用例名。"""
    runs = list(SuiteRun.objects
                .filter(plan_run_id=plan_run.id, stage_no__isnull=False).order_by('id'))
    if not runs:
        return {}
    reports = _report_rows([run.id for run in runs])
    name_map = _case_names([row['case_id'] for row in reports])
    stage_of_run = {run.id: run.stage_no for run in runs}
    grouped = defaultdict(list)
    for run in runs:
        grouped[run.stage_no].append(run)
    reports_by_stage = defaultdict(list)
    for row in reports:
        reports_by_stage[stage_of_run[row['suite_run_id']]].append(row)
    return {stage_no: _merge_stage_runs(stage_runs, reports_by_stage[stage_no], name_map)
            for stage_no, stage_runs in grouped.items()}


def _known_issue_counts(plan_run) -> dict:
    """{stage_no: 已知问题条数}（进度行/报告的数量列）。"""
    counts = defaultdict(int)
    for entry in plan_run.known_issues or []:
        if isinstance(entry, dict):
            counts[entry.get('stage_no')] += 1
    return counts


def _uncovered_failures(result, covered_case_ids) -> list:
    """该阶段未被 known_issues 覆盖的失败/阻断用例（已知问题只覆盖已登记用例）。"""
    return [
        case for case in result['cases'].values()
        if case['status'] in CASE_FAIL_STATUSES
        and case['case_id'] not in covered_case_ids
    ]


def _final_verdict(plan_run):
    """终态判定（BR-4/BR-2）：返回 (status, error)。

    任一阶段未跑完或存在未被 known_issues 覆盖的失败 → failed；全部阶段跑完且
    known_issues 非空 → conditional；否则 passed。空集阶段没有可登记的失败项，
    按未通过处理（不能靠「无失败用例」蒙过验收）。
    """
    stage_nos = list(PlanStage.objects.filter(plan_id=plan_run.plan_id)
                     .order_by('stage_no').values_list('stage_no', flat=True))
    results = stage_results(plan_run)
    covered = defaultdict(set)
    for entry in plan_run.known_issues or []:
        if isinstance(entry, dict):
            covered[entry.get('stage_no')].add(entry.get('case_id'))
    if not stage_nos:
        return 'failed', MSG_STAGES_NOT_ALL_PASSED
    for stage_no in stage_nos:
        result = results.get(stage_no)
        if result is None or result['active']:
            return 'failed', MSG_STAGES_NOT_ALL_PASSED
        if not result['total'] or _uncovered_failures(result, covered[stage_no]):
            return 'failed', MSG_STAGES_NOT_ALL_PASSED
    return ('conditional' if plan_run.known_issues else 'passed'), ''


def _advance(plan_run, from_stage_no):
    """推进到下一阶段；无下一阶段则按合并结果与 known_issues 收口。

    CAS 命中（仍停在 from_stage_no 的 running）才触发下一阶段：重复调用/迟到回调
    第二次必然 0 行，天然幂等。
    """
    next_no = _next_stage_no(plan_run.plan_id, from_stage_no)
    if next_no is None:
        status, error = _final_verdict(plan_run)
        _finish(plan_run, status, error)
        return
    changed = (PlanRun.objects
               .filter(id=plan_run.id, status='running', current_stage_no=from_stage_no)
               .update(current_stage_no=next_no, updated_at=timezone.now()))
    if not changed:
        return
    plan_run.current_stage_no = next_no
    trigger_stage(plan_run, next_no)


def trigger_stage(plan_run, stage_no):
    """触发指定阶段的集运行；阶段/测试集/环境不可用时终止计划并留痕。

    返回本轮阶段 SuiteRun（失败时为 None）。
    """
    stage = (PlanStage.objects.select_related('suite')
             .filter(plan_id=plan_run.plan_id, stage_no=stage_no).first())
    if stage is None:
        _fail(plan_run, f'阶段 {stage_no} 不存在（计划已变更）')
        return None
    if stage.suite is None:
        _fail(plan_run, f'阶段 {stage_no} 的测试集已删除，运行终止')
        return None
    try:
        suite_run, _run_ids = start_suite_run(
            stage.suite, user=plan_run.trigger_by, trigger_source='plan',
            plan_run_id=plan_run.id, stage_no=stage_no, allow_empty=True)
    except ValidationError as exc:
        messages = getattr(exc, 'messages', None) or [str(exc)]
        _fail(plan_run, f'阶段 {stage_no} 启动失败：{messages[0]}')
        return None
    except Exception as exc:
        logger.exception(f'计划阶段启动异常: plan_run={plan_run.id}, stage={stage_no}')
        _fail(plan_run, f'阶段 {stage_no} 启动失败：{exc}')
        return None
    return suite_run


def _replay_gate_after_retry(plan_run, stage_no):
    """重跑收口后重放门禁（BR-3）：manual 保持 paused（前端刷新合并结果），

    strict 合并结果非全过直接收口 failed，其余（auto）CAS paused→running 后推进。
    """
    stage = (PlanStage.objects
             .filter(plan_id=plan_run.plan_id, stage_no=stage_no).first())
    gate_rule = stage.gate_rule if stage is not None else 'strict'
    if gate_rule == 'manual':
        return
    result = stage_result(plan_run.id, stage_no)
    if gate_rule == 'strict' and (result is None or result['status'] != 'passed'):
        _finish(plan_run, 'failed', f'阶段 {stage_no} 未通过（严格阻断）')
        return
    changed = (PlanRun.objects
               .filter(id=plan_run.id, status='paused', current_stage_no=stage_no)
               .update(status='running', updated_at=timezone.now()))
    if not changed:
        return
    plan_run.status = 'running'
    _advance(plan_run, stage_no)


def handle_stage_finished(suite_run_id):
    """BR-4 钩子：阶段集运行收口后按门禁暂停或推进（迟到/重复回调直接返回）。

    retry 轮次（US-PLAN-03）走门禁重放：要求计划仍 paused 且停在同阶段；原 plan 轮次
    要求计划 running，二者互不干扰（迟到终态因状态不符自动忽略）。
    """
    suite_run = SuiteRun.objects.filter(id=suite_run_id).first()
    if suite_run is None:
        return
    if suite_run.plan_run_id is None or suite_run.stage_no is None:
        return
    if suite_run.status not in SUITE_TERMINAL_STATUSES:
        return

    plan_run = PlanRun.objects.filter(id=suite_run.plan_run_id).first()
    if plan_run is None:
        return
    if suite_run.trigger_source == 'retry':
        if plan_run.status != 'paused' or plan_run.current_stage_no != suite_run.stage_no:
            return
        _replay_gate_after_retry(plan_run, suite_run.stage_no)
        return
    if suite_run.trigger_source != 'plan':
        return
    # 计划已收口/已终止，或该阶段不是当前阶段（迟到/重复）→ 不再推进
    if plan_run.status != 'running':
        return
    if plan_run.current_stage_no != suite_run.stage_no:
        return

    stage_no = suite_run.stage_no
    stage = (PlanStage.objects
             .filter(plan_id=plan_run.plan_id, stage_no=stage_no).first())
    gate_rule = stage.gate_rule if stage is not None else 'strict'

    if gate_rule == 'manual':
        _pause(plan_run, stage_no)
        return
    if gate_rule == 'strict' and suite_run.status != 'success':
        _finish(plan_run, 'failed', f'阶段 {stage_no} 未通过（严格阻断）')
        return
    _advance(plan_run, stage_no)


def start_plan_run(plan, user=None):
    """启动一轮计划运行并触发首个阶段（A-1），返回 (plan_run, suite_run|None)。"""
    if plan.status != 'active':
        raise PlanRunConflict(MSG_PLAN_NOT_ACTIVE)

    plan_run = None
    for attempt in range(3):
        try:
            with transaction.atomic():
                locked = TestPlan.objects.select_for_update().get(pk=plan.pk)
                if locked.status != 'active':
                    raise PlanRunConflict(MSG_PLAN_NOT_ACTIVE)
                if locked.runs.filter(status__in=PLAN_RUN_RUNNING_STATUSES).exists():
                    raise PlanRunConflict(MSG_ACTIVE_RUN_EXISTS)
                last_no = (PlanRun.objects.filter(plan=locked).order_by('-run_no')
                           .values_list('run_no', flat=True).first())
                plan_run = PlanRun.objects.create(
                    plan=locked, run_no=(last_no or 0) + 1, status='running',
                    current_stage_no=1, started_at=timezone.now(),
                    trigger_by=user, created_by=user)
            break
        except IntegrityError:
            # run_no 唯一约束或 active 部分唯一约束兜底：整轮重试（含互斥复查）
            logger.warning(f'计划运行轮次冲突，重试 {attempt + 1}/3: plan={plan.id}')
            plan_run = None
    if plan_run is None:
        raise PlanRunConflict(MSG_RUN_NO_CONFLICT)

    # 派发必须在事务提交后（redis 队列不感知事务），与集运行同口径
    suite_run = trigger_stage(plan_run, 1)
    plan_run.refresh_from_db()
    logger.info(f'计划运行已启动: plan={plan.id}, plan_run={plan_run.id}, '
                f'run_no={plan_run.run_no}, status={plan_run.status}')
    return plan_run, suite_run


def _active_retry_run(plan_run, stage_no=None):
    """该计划运行（可限定阶段）正在进行中的重跑轮次；无则 None。"""
    qs = SuiteRun.objects.filter(
        plan_run_id=plan_run.id, trigger_source='retry',
        status__in=SUITE_ACTIVE_STATUSES)
    if stage_no is not None:
        qs = qs.filter(stage_no=stage_no)
    return qs.order_by('-id').first()


def continue_plan_run(plan_run):
    """人工确认继续：paused → running 后推进下一阶段（无下一阶段则收口）。

    US-PLAN-03：有进行中的重跑时 409——避免普通继续与重跑结果互相覆盖。
    """
    from_stage_no = plan_run.current_stage_no
    if from_stage_no is None:
        raise PlanRunStateError(MSG_NOT_CONTINUABLE)
    if _active_retry_run(plan_run) is not None:
        raise PlanRunStateError(MSG_RETRY_IN_PROGRESS)
    changed = (PlanRun.objects
               .filter(id=plan_run.id, status='paused', current_stage_no=from_stage_no)
               .update(status='running', updated_at=timezone.now()))
    if not changed:
        plan_run.refresh_from_db()
        raise PlanRunStateError(MSG_NOT_CONTINUABLE)
    plan_run.refresh_from_db()
    _advance(plan_run, from_stage_no)
    plan_run.refresh_from_db()
    return plan_run


def retry_failed_stage(plan_run, user=None):
    """重跑当前阶段失败项（US-PLAN-03 BR-1）：仅 paused 且无进行中的重跑。

    只跑失败/超时/blocked 的用例子集（trigger_source='retry' 登记 plan_run_id +
    stage_no），返回本轮 SuiteRun；无失败项 400，状态不符/重跑中 409。
    """
    plan_run.refresh_from_db(fields=['status', 'current_stage_no', 'known_issues'])
    stage_no = plan_run.current_stage_no
    if plan_run.status != 'paused' or not stage_no:
        raise PlanRunStateError(MSG_RETRY_NOT_PAUSED)
    if _active_retry_run(plan_run, stage_no) is not None:
        raise PlanRunStateError(MSG_RETRY_IN_PROGRESS)
    stage = (PlanStage.objects.select_related('suite')
             .filter(plan_id=plan_run.plan_id, stage_no=stage_no).first())
    result = stage_result(plan_run.id, stage_no)
    case_ids = [case['case_id'] for case in (result or {}).get('cases', {}).values()
                if case['status'] in CASE_FAIL_STATUSES and case['case_id'] is not None]
    if not case_ids:
        raise ValidationError(MSG_RETRY_NO_FAILED)
    if stage is None or stage.suite_id is None:
        raise ValidationError('阶段测试集已删除，无法重跑')
    try:
        suite_run, _run_ids = start_suite_run(
            stage.suite, user=user, trigger_source='retry',
            plan_run_id=plan_run.id, stage_no=stage_no, case_ids=case_ids)
    except SuiteRunConflict:
        # SuiteRun 部分唯一约束兜底（uniq_plan_stage_active_retry）撞上并发重跑
        raise PlanRunStateError(MSG_RETRY_IN_PROGRESS)
    logger.info(f'计划阶段重跑已发起: plan_run={plan_run.id}, stage={stage_no}, '
                f'suite_run={suite_run.id}, cases={len(case_ids)}')
    return suite_run


def continue_conditional(plan_run, user=None, case_ids=None):
    """带条件继续（US-PLAN-03 BR-2）：登记已知问题后 paused → running 并推进。

    提交集合必须与当前阶段失败/超时/blocked 用例集合完全一致（空/缺项/多项均 400），
    避免「漏勾或顺手多勾」导致终态失真；known_issues 追加操作人留痕。
    """
    if plan_run.status != 'paused' or not plan_run.current_stage_no:
        raise PlanRunStateError(MSG_NOT_CONTINUABLE)
    submitted = set(case_ids or [])
    with transaction.atomic():
        locked = (PlanRun.objects.select_for_update()
                  .filter(id=plan_run.id).first())
        if locked is None or locked.status != 'paused' or not locked.current_stage_no:
            raise PlanRunStateError(MSG_NOT_CONTINUABLE)
        stage_no = locked.current_stage_no
        if _active_retry_run(locked, stage_no) is not None:
            raise PlanRunStateError(MSG_RETRY_IN_PROGRESS)
        result = stage_result(locked.id, stage_no)
        failed = [case for case in (result or {}).get('cases', {}).values()
                  if case['status'] in CASE_FAIL_STATUSES]
        # 用例已删除（case_id 为空）的失败项无法登记已知问题：明确拒绝，避免前端
        # 提交 null 触发「参数错误」后该阶段永远无法带条件继续（审核 P2）
        if any(case['case_id'] is None for case in failed):
            raise ValidationError(MSG_CONDITIONAL_DELETED)
        failed_ids = {case['case_id'] for case in failed if case['case_id'] is not None}
        if not submitted:
            raise ValidationError(MSG_CONDITIONAL_EMPTY)
        if submitted != failed_ids:
            raise ValidationError(MSG_CONDITIONAL_MISMATCH)
        marked_at = timezone.now().isoformat()
        marked_by = getattr(user, 'username', '') or ''
        entries = [{
            'stage_no': stage_no,
            'case_id': case['case_id'],
            'case_name': case['case_name'],
            'status': case['status'],
            'marked_by': marked_by,
            'marked_at': marked_at,
        } for case in failed]
        locked.known_issues = list(locked.known_issues or []) + entries
        locked.save(update_fields=['known_issues', 'updated_at'])
        changed = (PlanRun.objects
                   .filter(id=locked.id, status='paused', current_stage_no=stage_no)
                   .update(status='running', updated_at=timezone.now()))
        if not changed:
            raise PlanRunStateError(MSG_NOT_CONTINUABLE)
    plan_run.refresh_from_db()
    _advance(plan_run, stage_no)
    plan_run.refresh_from_db()
    logger.info(f'计划带条件继续: plan_run={plan_run.id}, stage={stage_no}, '
                f'已知问题={len(entries)}, 操作人={marked_by}')
    return plan_run


def abort_plan_run(plan_run, user=None):
    """终止计划运行（US-PLAN-03 BR-5）：running/paused → aborted + 操作人留痕。

    不清理在跑集运行：其回传因计划状态不是 running/paused 被 handler 自动忽略，
    只留历史。已终态再次调用 409。
    """
    now = timezone.now()
    changed = (PlanRun.objects
               .filter(id=plan_run.id, status__in=PLAN_RUN_RUNNING_STATUSES)
               .update(status='aborted', finished_at=now,
                       aborted_by_id=getattr(user, 'id', None), updated_at=now))
    if not changed:
        plan_run.refresh_from_db()
        raise PlanRunStateError(MSG_ABORT_NOT_ALLOWED)
    plan_run.refresh_from_db()
    logger.info(f'计划运行已终止: plan_run={plan_run.id}, '
                f'操作人={getattr(user, "username", "")}')
    return plan_run


def _stage_status(plan_run, stage_no, result) -> str:
    """阶段进度状态映射：无运行记录时按终态/当前阶段区分 skipped/pending。"""
    if result is None:
        current = plan_run.current_stage_no or 0
        if plan_run.status in PLAN_RUN_TERMINAL_STATUSES and stage_no > current:
            return 'skipped'
        return 'pending'
    return _STAGE_STATUS_MAP.get(result['status'], 'pending')


def _stage_progress_row(plan_run, stage, result, known_issue_count=0) -> dict:
    """A-2 阶段进度行：合并计数 + 重跑轮次 + 已知问题数 + 最近一轮 SuiteRun id。"""
    return {
        'stage_no': stage.stage_no,
        'name': stage.name,
        'suite': stage.suite_id,
        'suite_name': stage.suite.name if stage.suite_id else '',
        'gate_rule': stage.gate_rule,
        'gate_rule_display': stage.get_gate_rule_display(),
        'status': _stage_status(plan_run, stage.stage_no, result),
        'suite_run_id': result['last_run_id'] if result is not None else None,
        'total': result['total'] if result is not None else 0,
        'pass_count': result['pass_count'] if result is not None else 0,
        'fail_count': result['fail_count'] if result is not None else 0,
        'blocked_count': result['blocked_count'] if result is not None else 0,
        'pass_rate': result['pass_rate'] if result is not None else 0.0,
        'duration': result['duration'] if result is not None else 0,
        'retry_rounds': result['retry_rounds'] if result is not None else 0,
        'known_issue_count': known_issue_count,
        'started_at': result['started_at'] if result is not None else None,
        'finished_at': result['finished_at'] if result is not None else None,
    }


def stage_progress_rows(plan_run, stages=None, results=None) -> list:
    """全部阶段进度行（A-2 进度页与验收报告共用，合并结果 + 已知问题计数）。"""
    if stages is None:
        stages = (list(PlanStage.objects.select_related('suite')
                       .filter(plan_id=plan_run.plan_id).order_by('stage_no'))
                  if plan_run.plan_id else [])
    if results is None:
        results = stage_results(plan_run)
    known_counts = _known_issue_counts(plan_run)
    return [_stage_progress_row(plan_run, stage, results.get(stage.stage_no),
                                known_counts.get(stage.stage_no, 0))
            for stage in stages]


def _gate_pending(plan_run, stages_by_no, result) -> dict:
    """paused 时的门禁待办卡数据：当前阶段合并结果 + 失败用例清单（弹窗数据）。"""
    stage_no = plan_run.current_stage_no
    if plan_run.status != 'paused' or not stage_no:
        return None
    stage = stages_by_no.get(stage_no)
    if stage is None or result is None:
        return None
    failed_cases = [
        {'case_id': case['case_id'], 'case_name': case['case_name'],
         'status': case['status'], 'status_display': case['status_display']}
        for case in result['cases'].values() if case['status'] in CASE_FAIL_STATUSES
    ]
    return {
        'stage_no': stage_no,
        'name': stage.name,
        'suite_run_id': result['last_run_id'],
        'passed': result['status'] == 'passed',
        'total': result['total'],
        'pass_count': result['pass_count'],
        'fail_count': result['fail_count'],
        'blocked_count': result['blocked_count'],
        'failed_cases': failed_cases,
    }


def _retry_active(plan_run) -> dict:
    """当前阶段进行中的重跑摘要（无则 None）：进度页据此置灰门禁动作并继续轮询。"""
    stage_no = plan_run.current_stage_no
    if not stage_no:
        return None
    run = _active_retry_run(plan_run, stage_no)
    if run is None:
        return None
    return {
        'suite_run_id': run.id,
        'status': run.status,
        'status_display': run.get_status_display(),
        'run_no': run.run_no,
        'total': run.total,
        'pass_count': run.pass_count,
        'fail_count': run.fail_count,
        'blocked_count': run.blocked_count,
        'trigger_source_display': run.get_trigger_source_display(),
    }


def build_plan_run_payload(plan_run) -> dict:
    """A-2 进度数据源：运行摘要 + 计划信息 + 阶段进度行 + 门禁待办 + 重跑状态（纯读）。"""
    plan = plan_run.plan
    plan_payload = None
    stages = []
    if plan is not None:
        plan_payload = {
            'id': plan.id,
            'name': plan.name,
            'status': plan.status,
            'status_display': plan.get_status_display(),
            'stage_count': PlanStage.objects.filter(plan_id=plan.id).count(),
        }
        stages = list(PlanStage.objects.select_related('suite')
                      .filter(plan_id=plan.id).order_by('stage_no'))

    results = stage_results(plan_run)
    current_stage_no = plan_run.current_stage_no
    return {
        'plan_run': PlanRunSerializer(plan_run).data,
        'plan': plan_payload,
        'stages': PlanRunStageProgressSerializer(
            stage_progress_rows(plan_run, stages, results), many=True).data,
        'gate_pending': _gate_pending(
            plan_run, {stage.stage_no: stage for stage in stages},
            results.get(current_stage_no) if current_stage_no else None),
        'retry_active': _retry_active(plan_run),
        'known_issues_total': len(plan_run.known_issues or []),
    }
