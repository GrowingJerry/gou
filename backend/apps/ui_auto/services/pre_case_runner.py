"""前置用例编排（US-REUSE-01）：跑本用例前先按序执行其绑定的公共前置用例。

case.pre_cases 为空 → 直接跑本用例（零回归）。
任一前置 failed/timeout/等待超时/409 重试耗尽 → 本用例落 blocked 终态报告（不 enqueue），
后续前置不再执行；全部前置成功 → 正常执行本用例并把前置留痕（pre_runs）写到本用例 run 上。
"""
import logging
import time

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.core.token_service import generate_token
from apps.ui_auto.models import TestCase, TestReport
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import (
    CHAIN_VARS_KEY, executor, non_empty_chain_vars)

logger = logging.getLogger(__name__)

PRE_WAIT_INTERVAL = 3            # 前置终态轮询间隔（秒）
PRE_WAIT_TIMEOUT = 600           # 单个前置等待终态的超时（秒）
PRE_CONFLICT_RETRY_INTERVAL = 10  # create_run 撞 409 的重试间隔（秒）
PRE_CONFLICT_RETRY_LIMIT = 120    # 409 重试总时长上限（秒）

TERMINAL_STATUS = ('success', 'failed', 'timeout', 'blocked')  # run 终态集合


def run_with_pre_cases(case, host, user, run_fn, trigger_type='manual'):
    """按序跑完 case.pre_cases 绑定的前置用例后再执行本用例（run_fn）。

    返回 run_fn() 创建的本用例 run，或前置未通过时的 blocked 报告。
    trigger_type 透传到前置 run 与 blocked 报告（#54 与主报告同来源打标）。
    """
    pre_ids = list(case.pre_cases or [])
    if not pre_ids:
        return run_fn()

    pre_runs = []
    # #105：链级变量按前置顺序累积——后置前置引用前序生成的 {{chain.x}} 时复用同值
    chain_vars = {}
    for pre_id in pre_ids:
        pre_case = TestCase.objects.select_related('project').filter(
            id=pre_id, project_id=case.project_id).first()
        if pre_case is None:
            pre_runs.append({'run_id': None, 'case_id': pre_id, 'name': f'用例#{pre_id}',
                             'status': 'failed', 'error': '前置用例不存在或已删除'})
            # 前置失败出口：已成功前置的登录态导出不再被消费，即焚
            executor._burn_pre_session_exports(pre_runs)
            return _create_blocked_report(case, host, user, pre_runs, trigger_type=trigger_type)

        entry, ok = _execute_pre_case(case, pre_case, host, user, trigger_type=trigger_type,
                                      chain_vars=chain_vars)
        pre_runs.append(entry)
        if not ok:
            executor._burn_pre_session_exports(pre_runs)
            return _create_blocked_report(case, host, user, pre_runs, trigger_type=trigger_type)

    # 前置全过：#40/#41/#105 注入上下文透传 run_fn（随主用例任务下发子进程）
    injected_vars, pre_session_state, chain_vars = executor._collect_pre_context(pre_runs)
    if case.auth_mode == 'anonymous':
        pre_session_state = None
    report = run_fn(injected_vars=injected_vars, pre_session_state=pre_session_state,
                    chain_vars=chain_vars)
    if report is not None:
        # 主用例已派发，前置登录态导出即焚（含凭证不滞留 DB）
        executor._burn_pre_session_exports(pre_runs)
        # pre_runs 留痕落到本用例 run 上（filter.update 避免覆盖执行器并发的状态推进）
        TestReport.objects.filter(id=report.id).update(
            pre_runs=pre_runs, updated_at=timezone.now())
        report.pre_runs = pre_runs
    return report


def _chain_vars_of(run_id):
    """读取前置 run 回传的链级变量（extracted_vars 的 __chain__ 预留键）。

    空值不生成/不覆盖（2026-10-24 拍板）：返回过滤后的副本，同名以后序覆盖为准。
    """
    ev = TestReport.objects.filter(id=run_id).values_list('extracted_vars', flat=True).first()
    part = ev.get(CHAIN_VARS_KEY) if isinstance(ev, dict) else None
    return non_empty_chain_vars(part)


def _execute_pre_case(case, pre_case, host, user, trigger_type='manual',
                      suite_auth_profile_id=None, allow_duplicate=False, chain_vars=None):
    """执行单个前置用例（create_run + enqueue + 轮询终态），返回 (留痕 entry, 是否成功)。

    chain_vars（#105）：前序前置已生成的链级变量；成功后原地并入本前置新生成的变量，
    供后续前置与主用例复用（同名后者覆盖）。
    """
    chain_vars = chain_vars if isinstance(chain_vars, dict) else {}
    report = _create_pre_run(pre_case, host, user, trigger_type=trigger_type,
                             allow_duplicate=allow_duplicate)
    if report is None:
        return ({'run_id': None, 'case_id': pre_case.id, 'name': pre_case.name,
                 'status': 'failed', 'error': '前置执行冲突超时：该前置用例已有运行中的任务'}, False)

    # 铸 run 级 Token（#53 绑定本 run，终态即吊销）并入队派发（与 run_case/run_batch 各入口同模式）
    run_token = generate_token(case.project_id, subsystem='ui', created_by=user,
                               deactivate_existing=False, run_id=report.id)
    executor.enqueue(report.id, pre_case.id, host, retry_count=pre_case.retry_counts,
                     token=run_token,
                     ignore_https_errors=case.project.ignore_https_errors,
                     viewport=pre_case.viewport,  # US-ENV-02：前置按其自身录制视口跑
                     # US-SUITE-01 BR-4：集级登录态透传到前置（解析链：前置自身 > 集 > 环境默认）
                     suite_auth_profile_id=suite_auth_profile_id,
                     # #41：前置用例开了登录态导出开关 → 子进程执行成功后回传 storage_state
                     export_session_state=bool(getattr(pre_case, 'export_session_state', False)),
                     # #105：前置角色允许 {{chain.x}} 首引用即生成
                     chain_generate=True,
                     # #105：前序前置已生成的链变量注入本前置（无则不下发，零回归）
                     chain_vars=dict(chain_vars) or None)

    status = _wait_terminal(report.id)
    if status == 'success':
        # 收集本前置新生成的链变量（客户端回传含注入值 + 新生成值），供后续复用
        chain_vars.update(_chain_vars_of(report.id))
        return ({'run_id': report.id, 'case_id': pre_case.id, 'name': pre_case.name,
                 'status': 'success', 'error': ''}, True)
    if status is None:
        return ({'run_id': report.id, 'case_id': pre_case.id, 'name': pre_case.name,
                 'status': 'timeout', 'error': f'等待前置执行结果超时（{PRE_WAIT_TIMEOUT}s）'}, False)
    error = {'failed': '前置用例执行失败', 'timeout': '前置用例执行超时',
             'blocked': '前置用例被阻断'}.get(status, f'前置用例执行异常（{status}）')
    return ({'run_id': report.id, 'case_id': pre_case.id, 'name': pre_case.name,
             'status': status, 'error': error}, False)


def _create_pre_run(pre_case, host, user, trigger_type='manual', allow_duplicate=False):
    """创建前置 run；撞 409（同用例已有活跃 run）时按间隔重试，超限返回 None。

    allow_duplicate（US-SUITE-01 AC 边界 2）：集运行并发时前置也允许同用例并行。
    """
    deadline = time.monotonic() + PRE_CONFLICT_RETRY_LIMIT
    while True:
        try:
            return ExecutionService.create_run(pre_case.id, host, created_by=user,
                                               trigger_type=trigger_type,
                                               allow_duplicate=allow_duplicate)
        except ValidationError:
            if time.monotonic() >= deadline:
                logger.warning(f'前置用例 {pre_case.id} 创建运行持续冲突，重试耗尽')
                return None
            logger.info(f'前置用例 {pre_case.id} 已有运行中的任务，'
                        f'{PRE_CONFLICT_RETRY_INTERVAL}s 后重试')
            time.sleep(PRE_CONFLICT_RETRY_INTERVAL)


def _wait_terminal(run_id):
    """轮询 run 直至终态；超时返回 None。"""
    deadline = time.monotonic() + PRE_WAIT_TIMEOUT
    while time.monotonic() < deadline:
        status = TestReport.objects.filter(id=run_id).values_list('status', flat=True).first()
        if status in TERMINAL_STATUS:
            return status
        time.sleep(PRE_WAIT_INTERVAL)
    return None


def _create_blocked_report(case, host, user, pre_runs, trigger_type='manual'):
    """前置未通过：本用例落 blocked 终态报告（含前置留痕，不 enqueue 本用例）。"""
    now = timezone.now()
    with transaction.atomic():
        report = TestReport.objects.create(
            project=case.project, case=case, host=host, status='blocked',
            started_at=now, finished_at=now, created_by=user, pre_runs=pre_runs,
            trigger_type=trigger_type,
        )
    logger.info(f'前置用例未通过，本用例阻断: run_id={report.id}, case_id={case.id}')
    return report
