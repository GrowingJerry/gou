"""US-SUITE-02 集报告聚合：失败原因聚类 + 定位失效的元素次级聚类 + 相邻轮次 diff。

口径（BR-1/BR-2/BR-4/BR-5）：
- 失败原因固定五类：locator/assert/timeout/blocked/other；blocked 由服务端按状态判定；
- 优先用执行端回传的结构化 error_info.reason；旧客户端缺省时按 status + HealCandidate 降级；
- 元素次级聚类仅发生在 locator 类内：优先 HealCandidate.element（精确 FK），未命中
  留痕时按 case → 最新 bound session → RecordStep.element 反查兜底（#95），两者都无
  才归「未绑定元素」簇；
- 聚合在服务端完成（矩阵分页不影响分组计数）；全部只读，无新表。
"""
import logging
from collections import defaultdict

from apps.ui_auto.models import HealCandidate, RecordSession, RecordStep, TestReport

logger = logging.getLogger(__name__)

FAIL_REASONS = ('locator', 'assert', 'timeout', 'blocked', 'other')
REASON_LABELS = {
    'locator': '定位失效',
    'assert': '断言失败',
    'timeout': '超时',
    'blocked': '前置阻断',
    'other': '其它',
}
FAIL_STATUSES = ('failed', 'timeout', 'blocked')
UNBOUND_ELEMENT = '未绑定元素'
NO_AUTH_LABEL = '无登录态'


def _duration_ms(report) -> int | None:
    """单条报告耗时：优先执行端回传，缺失时用起止时间兜底。"""
    if report.duration_ms is not None:
        return report.duration_ms
    if report.started_at and report.finished_at:
        delta = (report.finished_at - report.started_at).total_seconds()
        return max(0, int(delta * 1000))
    return None


def _failure_message(report) -> str:
    """失败原因文案：error_info.message > blocked 的 pre_runs.error > 状态兜底。"""
    info = report.error_info if isinstance(report.error_info, dict) else {}
    message = str(info.get('message') or '').strip()
    if message:
        return message[:500]
    if report.status == 'blocked':
        for entry in reversed(report.pre_runs or []):
            error = str((entry or {}).get('error') or '').strip()
            if error:
                return error[:500]
        return '前置用例未通过'
    if report.status == 'timeout':
        return '执行超时'
    if report.aborted:
        return '用户主动终止'
    return '执行失败'


def _fail_screenshot(report) -> str:
    """#116：首失败截图文件名（error_info.fail_screenshot；老客户端无此键为空）。"""
    info = report.error_info if isinstance(report.error_info, dict) else {}
    value = info.get('fail_screenshot')
    return value if isinstance(value, str) else ''


def classify_failure(report, has_heal_candidate: bool = False) -> str | None:
    """失败原因分类；成功/进行中返回 None（BR-1/BR-5）。"""
    if report.status not in FAIL_STATUSES:
        return None
    if report.status == 'blocked':
        return 'blocked'
    if report.status == 'timeout':
        return 'timeout'
    info = report.error_info if isinstance(report.error_info, dict) else {}
    reason = info.get('reason')
    if reason in ('locator', 'assert', 'timeout', 'other'):
        return reason
    # 旧客户端降级：有自愈候选即视为定位失效，其余归「其它」
    return 'locator' if has_heal_candidate else 'other'


def _case_name(report) -> str:
    if report.case_id and report.case is not None:
        return report.case.name
    return '用例已删除'


def _failed_step(report):
    """失败步骤（AC4 用例-步骤清单）：只透出 action/target，不猜缺失数据。"""
    info = report.error_info if isinstance(report.error_info, dict) else {}
    step = info.get('failed_step')
    if isinstance(step, dict) and (step.get('action') or step.get('target')):
        return {'action': str(step.get('action') or ''),
                'target': str(step.get('target') or '')}
    return None


def _batch_meta(report, suite_profile):
    """批量拾取分组口径：用例覆盖 > 集绑定 > 无登录态（与 batch_pick_service 一致）。"""
    profile = report.case.auth_profile if report.case_id and report.case else None
    profile = profile or suite_profile
    if profile is None:
        return {'auth_profile_id': None, 'auth_profile_name': NO_AUTH_LABEL}
    return {'auth_profile_id': profile.id, 'auth_profile_name': profile.name}


def _element_map(suite_run):
    """单条 run 的定位失效元素（多条取首条）：{run_id: (element_id, element_name)}。"""
    rows = (HealCandidate.objects
            .filter(run__suite_run=suite_run)
            .order_by('id')
            .values('run_id', 'element_id', 'element__name'))
    mapping = {}
    for row in rows:
        mapping.setdefault(row['run_id'], (row['element_id'], row['element__name']))
    return mapping


# ===================== #95 步骤绑定反查兜底 =====================

_METHOD_ALIASES = {
    'css': 'css selector',
    'css selector': 'css selector',
    'css_selector': 'css selector',
    'cssselector': 'css selector',
}
_ACTION_ALIASES = {'fill': 'input'}


def _norm_method(method):
    text = str(method or '').strip().lower()
    return _METHOD_ALIASES.get(text, text or 'css selector')


def _norm_value(value):
    return str(value or '').strip()


def _norm_action(action):
    text = str(action or '').strip().lower()
    return _ACTION_ALIASES.get(text, text)


def _split_target(target):
    """failed_step.target → (method, value)；无 '=' 时整串按 value、method 缺省 css。"""
    text = _norm_value(target)
    if not text:
        return '', ''
    if '=' in text:
        method, value = text.split('=', 1)
        return _norm_method(method), _norm_value(value)
    return 'css selector', text


def _step_match(step, with_seq=True):
    match = {
        'element_id': step['element_id'],
        'element_name': step['element__name'],
    }
    if with_seq and step.get('seq'):
        match['seq'] = step['seq']
    return match


def _unique_step_element(steps):
    """唯一元素兜底：不同 element 恰 1 个时归它（无 seq）。"""
    element_ids = {step['element_id'] for step in steps}
    if len(element_ids) != 1:
        return None
    return _step_match(steps[0], with_seq=False)


def _match_step_element(steps, failed_step):
    """按序短路：数字 id → 归一化精确 → 互相包含。

    #95 comment #4：target 存在但未命中时不走唯一兜底，避免把 A 的失败误归唯一 B；
    仅 failed_step 缺失/无 target 时用「唯一元素」兜底（矩阵 6）。
    """
    if not steps:
        return None
    failed_step = failed_step if isinstance(failed_step, dict) else {}
    action = _norm_action(failed_step.get('action'))
    target = _norm_value(failed_step.get('target'))
    if not target:
        return _unique_step_element(steps)

    if target.isdigit():
        for step in steps:
            if step['element_id'] == int(target):
                return _step_match(step)
        return None

    method, value = _split_target(target)
    if not value:
        return _unique_step_element(steps)

    exact = [step for step in steps
             if _norm_method(step['method']) == method
             and _norm_value(step['value']) == value]
    exact_ids = {step['element_id'] for step in exact}
    if len(exact_ids) == 1:
        return _step_match(exact[0])
    if len(exact_ids) > 1:
        # 命中多个不同元素视为歧义，不取首个
        return None

    if action and value:
        contained = [step for step in steps
                     if _norm_action(step['action']) == action
                     and _norm_value(step['value'])
                     and (_norm_value(step['value']) in value
                          or value in _norm_value(step['value']))]
        contained_ids = {step['element_id'] for step in contained}
        if len(contained_ids) == 1:
            return _step_match(contained[0])
    return None


def _step_bound_element_map(reports, classified, elements):
    """locator 失败行的步骤绑定反查：{run_id: match}；2 次批量查询防 N+1。

    覆盖边界（#95 comment #2）：只处理「新客户端无留痕 locator 失败」；旧客户端
    error_info 缺失的 other 组不在此列（分类语义不变）。多 bound session 按 #4 取最新。
    """
    pending = [report for report in reports
               if classified.get(report.id) == 'locator'
               and report.id not in elements and report.case_id]
    case_ids = {report.case_id for report in pending}
    if not case_ids:
        return {}
    sessions = (RecordSession.objects
                .filter(bound_case_id__in=case_ids)
                .order_by('-id')
                .values('id', 'bound_case_id'))
    latest = {}
    for row in sessions:
        latest.setdefault(row['bound_case_id'], row['id'])  # -id 排序首条=最新
    if not latest:
        return {}
    steps = (RecordStep.objects
             .filter(session_id__in=latest.values(), element__isnull=False)
             .values('session_id', 'action', 'method', 'value', 'seq',
                     'element_id', 'element__name'))
    by_session = defaultdict(list)
    for row in steps:
        by_session[row['session_id']].append(row)
    mapping = {}
    for report in pending:
        session_id = latest.get(report.case_id)
        if not session_id:
            continue
        match = _match_step_element(by_session.get(session_id, []),
                                    _failed_step(report))
        if match:
            mapping[report.id] = match
    return mapping


def build_suite_report(suite_run, page: int = 1, page_size: int = 20) -> dict:
    """组装 SuiteReport：头部摘要 + 用例矩阵（分页）+ 失败聚合（全集）。"""
    reports = list(
        TestReport.objects.filter(suite_run=suite_run)
        .select_related('case', 'case__auth_profile')
        .order_by('id')
    )
    suite_profile = suite_run.suite.auth_profile
    elements = _element_map(suite_run)
    classified = {}
    for report in reports:
        classified[report.id] = classify_failure(
            report, has_heal_candidate=report.id in elements)
    # #95：留痕未命中的 locator 失败 → 最新 bound session 的步骤元素反查（2 次批量查询）
    step_elements = _step_bound_element_map(reports, classified, elements)

    # 矩阵排序：失败/阻断/超时优先，其次用例 id（Q-2）
    ordered = sorted(
        reports,
        key=lambda r: (0 if r.status in FAIL_STATUSES else 1, r.case_id or 0, r.id))

    total = len(ordered)
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 20), 100))
    start = (page - 1) * page_size
    rows = ordered[start:start + page_size]
    matrix = [{
        'run_id': report.id,
        'case_id': report.case_id,
        'case_name': _case_name(report),
        'status': report.status,
        'duration_ms': _duration_ms(report),
        'reason': classified.get(report.id),
        'reason_label': REASON_LABELS.get(classified.get(report.id)),
        'message': _failure_message(report) if classified.get(report.id) else '',
        'failed_step': _failed_step(report),
        # #116：失败行内联首失败截图（通过行/老报告为空串）
        'fail_screenshot': _fail_screenshot(report) if report.status in FAIL_STATUSES else '',
        'missing': False,
    } for report in rows]

    # 边界 4：报告被删除/异常时的缺口（不知道具体用例，合成一行提示）
    missing_count = max(0, (suite_run.total or 0) - total)
    # 缺口行计入 total，保证分页器总数与实际渲染行数一致（P3：Total N / 实际 N+1 行）
    display_total = total + (1 if missing_count else 0)
    last_page = max(1, (display_total + page_size - 1) // page_size)
    if missing_count and page == last_page:
        matrix.append({
            'run_id': None, 'case_id': None,
            'case_name': f'数据缺失（{missing_count} 条报告已删除）',
            'status': 'missing', 'duration_ms': None,
            'reason': None, 'reason_label': None, 'message': '',
            'failed_step': None, 'missing': True,
        })

    # 失败聚合：对全集计算，不受分页影响（BR-4）
    groups = {reason: {'reason': reason, 'label': REASON_LABELS[reason],
                       'count': 0, 'cases': []} for reason in FAIL_REASONS}
    element_clusters = {}
    for report in reports:
        reason = classified.get(report.id)
        if not reason:
            continue
        entry = {
            'run_id': report.id,
            'case_id': report.case_id,
            'case_name': _case_name(report),
            'message': _failure_message(report),
            # AC4「用例-步骤清单」：失败步骤来自执行端 error_info.failed_step
            'failed_step': _failed_step(report),
            # US-SUITE-03 AC6：批量拾取按登录态分组展示（用例覆盖 > 集绑定 > 无登录态）
            **_batch_meta(report, suite_profile),
        }
        groups[reason]['count'] += 1
        groups[reason]['cases'].append(entry)
        if reason == 'locator':
            source = None
            match = step_elements.get(report.id)
            if report.id in elements:
                element_id, element_name = elements[report.id]
                source = 'heal'
            elif match:
                element_id = match['element_id']
                element_name = match['element_name']
                source = 'step'
                # #95 comment #2：反查命中补失败步骤序号（entry 自有 dict，不污染矩阵行）
                if match.get('seq') and entry['failed_step']:
                    entry['failed_step'] = {**entry['failed_step'], 'seq': match['seq']}
            else:
                element_id, element_name = None, None
            key = element_id if element_id is not None else '__unbound__'
            cluster = element_clusters.setdefault(key, {
                'element_id': element_id,
                'element_name': element_name or UNBOUND_ELEMENT,
                'count': 0,
                'cases': [],
            })
            # 簇级来源：留痕优先且可升级（反查先建簇、留痕后到 → heal）
            if source == 'heal':
                cluster['source'] = 'heal'
            elif source == 'step' and not cluster.get('source'):
                cluster['source'] = 'step'
            cluster['count'] += 1
            cluster['cases'].append(entry)

    locator_group = groups['locator']
    locator_group['elements'] = sorted(
        element_clusters.values(), key=lambda c: (-c['count'], c['element_name']))

    return {
        'suite_run': {
            'id': suite_run.id,
            'suite_id': suite_run.suite_id,
            'suite_name': suite_run.suite.name,
            'run_no': suite_run.run_no,
            'status': suite_run.status,
            'status_display': suite_run.get_status_display(),
            'trigger_source': suite_run.trigger_source,
            'trigger_source_display': suite_run.get_trigger_source_display(),
            'triggered_by': (suite_run.created_by.username
                             if suite_run.created_by_id else ''),
            'started_at': suite_run.started_at,
            'finished_at': suite_run.finished_at,
            # US-SUITE-03：报告页改库/批量拾取需要导航入口地址（取首条带 host 的报告）
            'host': next((r.host for r in reports if r.host),
                         suite_run.suite.environment or ''),
        },
        'incomplete': suite_run.status in ('queued', 'running'),
        'summary': {
            'total': suite_run.total,
            'pass': suite_run.pass_count,
            'fail': suite_run.fail_count,
            'blocked': suite_run.blocked_count,
            'pass_rate': suite_run.pass_rate,
            'duration': suite_run.duration,
        },
        'matrix': {
            'results': matrix,
            'total': display_total,
            'report_count': total,
            'page': page,
            'page_size': page_size,
            'missing_count': missing_count,
        },
        'failures': {'groups': [groups[reason] for reason in FAIL_REASONS]},
    }


def attach_diffs(suite, runs) -> None:
    """给运行历史每行挂相邻轮次 diff（BR-2）；首轮 diff=None，计数按用例维度。

    比较基准取「最近一个已终态的前轮」（success/failed/partial）：US-SUITE-01 允许同集
    并发多轮，若上一轮仍在 running，其数据不完整，不能当基准（否则误报新增失败/已修复）。
    查询口径：全部轮次 id/run_no/status 1 次 + 本页与基准轮报告各 1 次。
    """
    from apps.ui_auto.models import SuiteRun

    if not runs:
        return
    ordered = list(SuiteRun.objects.filter(suite=suite)
                   .order_by('run_no').values('id', 'run_no', 'status'))
    previous_map = {}
    last_terminal = None
    for row in ordered:
        previous_map[row['id']] = last_terminal
        if row['status'] in ('success', 'failed', 'partial'):
            last_terminal = row['id']

    run_ids = [run.id for run in runs]
    previous_ids = [previous_map.get(run.id) for run in runs if previous_map.get(run.id)]
    current_reports = TestReport.objects.filter(suite_run_id__in=run_ids)
    previous_reports = TestReport.objects.filter(suite_run_id__in=previous_ids)
    current_map, previous_status = {}, {}
    for report in current_reports:
        current_map.setdefault(report.suite_run_id, {})[report.case_id] = report.status
    for report in previous_reports:
        previous_status.setdefault(report.suite_run_id, {})[report.case_id] = report.status

    for run in runs:
        prev_id = previous_map.get(run.id)
        if not prev_id:
            run.diff = None
            continue
        current = current_map.get(run.id, {})
        previous = previous_status.get(prev_id, {})
        new_fail = fixed = persist = 0
        for case_id, status in current.items():
            was_fail = previous.get(case_id) in FAIL_STATUSES
            now_fail = status in FAIL_STATUSES
            if now_fail and not was_fail:
                new_fail += 1
            elif status == 'success' and was_fail:
                fixed += 1
            elif now_fail and was_fail:
                persist += 1
        run.diff = {'new_fail': new_fail, 'fixed': fixed, 'persist_fail': persist}
