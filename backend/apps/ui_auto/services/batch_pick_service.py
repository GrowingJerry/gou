"""批量拾取服务（US-SUITE-03 A-4~A-7）：勾选未绑元素的失败步骤 → 按登录态拆批 →
Agent headed 逐项导航点选 → 确认回填元素库并绑定步骤。

pick 会话不建 RecordSession（避免污染录制会话列表）：session_id 走负数命名空间
``-(task_id * 10000 + batch_no)``（batch_no 从 1 起）。进程内单 daemon 线程串行驱动
各批次；Agent 断线/未就绪置 paused，已拾取结果保留供 resume_task 续跑。
"""
import logging
import threading
import time
from collections import OrderedDict

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, F
from django.utils import timezone

from apps.ui_auto.models import (
    Agent, AuthProfile, BatchPickItem, BatchPickTask, Element, RecordStep, TestCase,
    TestReport,
)
from apps.ui_auto.services import agent_channel, agent_service

logger = logging.getLogger(__name__)

PICK_SESSION_FACTOR = 10000   # session_id 负数命名空间：-(task_id * 10000 + batch_no)
PICK_ITEM_TIMEOUT = 180       # 单项等待点选上限（秒）；测试可覆盖
PICK_POLL_INTERVAL = 0.5      # 就绪/点选轮询间隔（秒）
PICK_BATCH_GAP_SECONDS = 0.5  # 批末停会话后的间隔（给 Agent 关浏览器留时间）
PICK_ACTION_TIMEOUT = 30      # execute_action 下发超时（秒）
DEFAULT_READY_TIMEOUT = 30    # settings.AGENT_READY_TIMEOUT 缺省值
NO_AUTH_LABEL = '无登录态'
# 项内确认标记：confirm 幂等依据（序列化只透出 PICKED_KEYS 白名单，不外泄）
CONFIRMED_KEY = '_confirmed_at'
PICKED_KEYS = ('method', 'value', 'elem_index', 'locators',
               'tag_html', 'text', 'frame_chain', 'page_url')
RESUMABLE_STATUSES = ('paused', 'partial', 'failed')
ACTIVE_ITEM_STATUSES = ('dispatching', 'waiting')

# 派发线程登记表（模块级）：cancel/resume 停止与 join 依据
_workers = {}          # task_id -> Thread
_stops = {}            # task_id -> threading.Event
_active_sessions = {}  # task_id -> 当前批次的 pick session_id
_registry_lock = threading.Lock()


class BatchPickConflict(Exception):
    """Agent 忙/离线或任务状态不允许（视图映射 409）。"""


def active_batch_pick_blockers(project_id, element_ids):
    """只读返回批量拾取未收口任务/项目；父任务 paused 或 item 未确认均阻断。"""
    element_ids = {int(value) for value in element_ids}
    blockers = []
    tasks = (BatchPickTask.objects
             .filter(project_id=project_id, status__in=('queued', 'running', 'paused'),
                    items__element_id__in=element_ids)
             .distinct())
    for task in tasks:
        blockers.append({
            'type': 'batch_pick', 'id': task.id,
            'element_id': None, 'status': task.status,
        })
    items = (BatchPickItem.objects
             .filter(task__project_id=project_id, element_id__in=element_ids,
                     status__in=('pending', 'dispatching', 'waiting', 'picked'))
             .select_related('task'))
    for item in items:
        blockers.append({
            'type': 'batch_pick_item', 'id': item.id,
            'element_id': item.element_id, 'status': item.status,
            'task_id': item.task_id,
        })
    return blockers


def _int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _iso(value):
    return value.isoformat() if value else None


def pick_session_id(task_id: int, batch_no: int) -> int:
    """pick 会话 id：负数命名空间，任务内批次号不重复即不与录制会话冲突。"""
    return -(int(task_id) * PICK_SESSION_FACTOR + int(batch_no))


# #100：|session_id| ≥ 800M 是 repick（800M 段）/捕获（900M 段）人工会话的保留命名空间，
# 批量任务按 //10000 反解会把它们误读成 task 80000/90000——保留段直接判非 pick 会话
_MANUAL_SESSION_RESERVED_BASE = 800_000_000


def is_pick_session(session_id) -> bool:
    """是否 pick 会话：负数 session_id 且能反解出存在的任务（正数=录制会话，恒 False）。"""
    sid = _int_or_none(session_id)
    if sid is None or sid >= 0:
        return False
    if -sid >= _MANUAL_SESSION_RESERVED_BASE:
        return False
    return BatchPickTask.objects.filter(pk=(-sid) // PICK_SESSION_FACTOR).exists()


# ---------------- 派发线程登记 ----------------

def _stop_event(task_id: int) -> threading.Event:
    with _registry_lock:
        event = _stops.get(task_id)
        if event is None:
            event = threading.Event()
            _stops[task_id] = event
        return event


def _start_worker(task_id: int):
    """起 daemon 线程驱动批次（登记后可 cancel/resume 停止与 join）。"""
    event = _stop_event(task_id)
    event.clear()
    thread = threading.Thread(target=_dispatch_loop, args=(task_id,), daemon=True,
                              name=f'batch-pick-{task_id}')
    with _registry_lock:
        _workers[task_id] = thread
    thread.start()
    return thread


def _unregister_worker(task_id: int):
    with _registry_lock:
        if _workers.get(task_id) is threading.current_thread():
            _workers.pop(task_id, None)
        _stops.pop(task_id, None)
        _active_sessions.pop(task_id, None)


def _join_worker(task_id: int, timeout: float = 5.0):
    with _registry_lock:
        thread = _workers.get(task_id)
    if thread is not None and thread is not threading.current_thread() and thread.is_alive():
        thread.join(timeout=timeout)


def _set_active_session(task_id: int, session_id):
    with _registry_lock:
        if session_id is None:
            _active_sessions.pop(task_id, None)
        else:
            _active_sessions[task_id] = session_id


def _get_active_session(task_id: int):
    with _registry_lock:
        return _active_sessions.get(task_id)


# ---------------- 发起任务 ----------------

def create_task(suite_run, items, user, agent_id=None, url=''):
    """发起批量拾取：校验勾选项 → 按登录态拆批 → 建任务并起派发线程。

    空勾选/脏数据抛 ValidationError（400）；Agent 忙/离线/不在项目内抛
    BatchPickConflict（409）。
    """
    project = suite_run.suite.project
    if not isinstance(items, list) or not items:
        raise ValidationError('请选择要拾取的失败步骤')

    parsed = []
    for raw in items:
        if not isinstance(raw, dict):
            raise ValidationError('拾取项格式不正确')
        run_id = _int_or_none(raw.get('run_id'))
        case_id = _int_or_none(raw.get('case_id'))
        if run_id is None or case_id is None:
            raise ValidationError('拾取项缺少 run_id/case_id')
        parsed.append((run_id, case_id, raw))

    runs = {row.id: row for row in TestReport.objects.filter(
        id__in={p[0] for p in parsed}, suite_run=suite_run)}
    missing_run = next((p[0] for p in parsed if p[0] not in runs), None)
    if missing_run is not None:
        raise ValidationError(f'执行记录 {missing_run} 不属于该测试集运行')

    cases = {row.id: row for row in TestCase.objects.filter(
        id__in={p[1] for p in parsed}, project_id=project.id
    ).select_related('auth_profile')}
    missing_case = next((p[1] for p in parsed if p[1] not in cases), None)
    if missing_case is not None:
        raise ValidationError(f'用例 {missing_case} 不存在或不属于本项目')

    element_ids = set()
    for _, _, raw in parsed:
        raw_element = raw.get('element_id')
        if raw_element in (None, ''):
            continue
        element_id = _int_or_none(raw_element)
        if element_id is None:
            raise ValidationError('element_id 格式不正确')
        element_ids.add(element_id)
    elements = {row.id: row for row in Element.objects.filter(
        id__in=element_ids, project_id=project.id)}
    missing_element = next((eid for eid in element_ids if eid not in elements), None)
    if missing_element is not None:
        raise ValidationError(f'元素 {missing_element} 不存在或不属于本项目')

    agent = _resolve_agent(project, agent_id)
    suite_profile = suite_run.suite.auth_profile
    rows = []
    for run_id, case_id, raw in parsed:
        report, case = runs[run_id], cases[case_id]
        element = elements.get(_int_or_none(raw.get('element_id')))
        action = str(raw.get('action') or '').strip()[:20]
        target = str(raw.get('target') or '').strip()[:500]
        batch_key, batch_label = _batch_of(suite_profile, case)
        item_url = _resolve_item_url(raw.get('url'), url, report)
        status, error = ('pending', '')
        if not item_url:
            status, error = 'skipped', '缺少执行环境地址'
        # 未绑元素项尽力回找来源步骤（已绑元素项只改库，不回填步骤）
        step = None
        if element is None and status == 'pending':
            step = _resolve_record_step(case, action, target)
        element_name = str(raw.get('element_name') or '').strip()[:500]
        if not element_name and element is not None:
            element_name = element.name[:500]
        if not element_name:
            element_name = _default_element_name(target, action, step)
        rows.append({
            'report': report, 'case': case, 'element': element, 'step': step,
            'batch_key': batch_key, 'batch_label': batch_label, 'url': item_url,
            'action': action, 'target': target, 'element_name': element_name,
            'status': status, 'error': error,
        })

    with transaction.atomic():
        task = BatchPickTask.objects.create(
            project=project, suite_run=suite_run, agent=agent, status='queued',
            total=len(rows), created_by=user,
            skipped=sum(1 for row in rows if row['status'] == 'skipped'))
        BatchPickItem.objects.bulk_create([
            BatchPickItem(
                task=task, run=row['report'], case=row['case'], record_step=row['step'],
                element=row['element'], batch_key=row['batch_key'],
                batch_label=row['batch_label'], url=row['url'], action=row['action'],
                target=row['target'], element_name=row['element_name'],
                status=row['status'], error=row['error'], created_by=user,
                finished_at=timezone.now() if row['status'] == 'skipped' else None,
            ) for row in rows])
    _start_worker(task.id)
    task.refresh_from_db()
    logger.info(f'批量拾取已发起: task={task.id}, suite_run={suite_run.id}, '
                f'agent={agent.id}, total={task.total}')
    return task


def _resolve_agent(project, agent_id):
    """选定执行 Agent：显式指定须同项目且在线空闲；缺省取最近心跳的在线空闲 Agent。"""
    if agent_id not in (None, ''):
        agent = Agent.objects.filter(id=_int_or_none(agent_id), project=project).first()
        if agent is None:
            raise BatchPickConflict('Agent 不存在或不属于本项目')
        if agent.status not in ('online', 'busy'):
            raise BatchPickConflict('Agent 当前离线，无法执行批量拾取')
        if agent_channel.occupied_session_id(agent.id) is not None:
            name = agent_service.occupying_session_name(agent.id)
            raise BatchPickConflict(f'该设备正被 {name} 占用' if name else '该设备正被占用')
        return agent
    # BR-6：批量拾取走 Agent 单会话互斥，只挑空闲的在线 Agent
    candidates = list(Agent.objects
                      .filter(project=project, status='online')
                      .order_by(F('last_heartbeat_at').desc(nulls_last=True), '-id'))
    all_busy = bool(candidates)
    for agent in candidates:
        if agent_channel.occupied_session_id(agent.id) is None:
            return agent
    if all_busy:
        raise BatchPickConflict('所有在线 Agent 均被占用，请稍后重试或先结束其他会话')
    raise BatchPickConflict('项目内没有在线 Agent，请先启动 Agent 后重试')


def _batch_of(suite_profile, case):
    """BR-3 登录态拆批：用例覆盖 > 集绑定 > 无登录态（键 0）。"""
    profile = case.auth_profile or suite_profile
    if profile is None:
        return 0, NO_AUTH_LABEL
    return profile.id, str(profile.name)[:100]


def _resolve_item_url(raw_url, default_url, report):
    """URL 优先级：勾选项自带 > 发起入参 > 报告记录的执行环境。"""
    for candidate in (raw_url, default_url, getattr(report, 'host', '')):
        value = str(candidate or '').strip()
        if value:
            return value[:500]
    return ''


def _resolve_record_step(case, action, target):
    """未绑元素项回找来源会话步骤：value 与 target 互相包含优先，唯一同 action 兜底。"""
    if not action:
        return None
    candidates = list(RecordStep.objects
                      .filter(session__bound_case=case, element__isnull=True, action=action)
                      .order_by('-session_id', 'seq'))
    if not candidates:
        return None
    text = str(target or '').strip()
    if text:
        for step in candidates:
            value = str(step.value or '')
            if value and (value in text or text in value):
                return step
    return candidates[0] if len(candidates) == 1 else None


def _default_element_name(target, action, step=None):
    """未指定元素名时的派生名：target > 来源步骤 > 动作（同名已存在则复用）。"""
    candidates = [target]
    if step is not None:
        candidates.append(f'step_{step.id}_{step.action}')
    candidates.append(action)
    for candidate in candidates:
        text = str(candidate or '').strip()
        if text:
            return text[:500]
    return 'picked_element'


# ---------------- 派发线程 ----------------

def _dispatch_loop(task_id: int):
    """批次串行驱动（daemon 线程）：建 pick 会话 → 等 ready → 逐项下发 goto → 等点选。"""
    stop = _stop_event(task_id)
    try:
        task = (BatchPickTask.objects.select_related('agent', 'project', 'suite_run')
                .filter(pk=task_id).first())
        if task is None:
            return
        agent = task.agent
        if agent is None:
            _finish_task(task, 'failed', '任务未绑定 Agent')
            return
        if stop.is_set() or task.status == 'cancelled':
            return
        BatchPickTask.objects.filter(pk=task.pk).update(status='running', error='')
        task.status = 'running'
        items = list(task.items.order_by('batch_key', 'id'))
        batches = OrderedDict()
        for item in items:
            batches.setdefault(item.batch_key, []).append(item)
        aborted = False
        batch_no = _next_batch_no(task)
        for batch_key, rows in batches.items():
            if aborted or stop.is_set():
                break
            pending = [row for row in rows if row.status == 'pending']
            if not pending:
                continue
            session_id = pick_session_id(task.id, batch_no)
            batch_no += 1
            if not _start_batch(task, agent, session_id, batch_key, pending):
                return
            if not _wait_pick_ready(session_id, stop):
                _set_active_session(task.id, None)
                agent_service.finish_pick_session(agent, session_id)
                if stop.is_set():
                    break
                _pause_task(task, 'Agent 未就绪（拾取会话启动超时），已暂停，可续跑')
                return
            for item in pending:
                if stop.is_set() or _task_status(task.id) in ('cancelled', 'paused'):
                    aborted = True
                    break
                _dispatch_item(task, agent, session_id, item)
            _set_active_session(task.id, None)
            agent_service.finish_pick_session(agent, session_id)
            _refresh_counts(task)
            if aborted or stop.is_set():
                break
            time.sleep(PICK_BATCH_GAP_SECONDS)
        _refresh_counts(task)
        if aborted or stop.is_set() or _task_status(task.id) in ('cancelled', 'paused'):
            return
        _finish_task(task, _final_status(task))
    except Exception as exc:
        logger.error(f'批量拾取线程异常: task={task_id}, error={exc}')
        _shutdown_active_session(task_id)
        BatchPickTask.objects.filter(pk=task_id).exclude(status='cancelled').update(
            status='failed', error=f'批量拾取异常: {exc}'[:500])
    finally:
        _unregister_worker(task_id)


def _shutdown_active_session(task_id: int):
    """异常退出时尽力关掉当前 pick 会话，别让 Agent 浏览器悬挂。"""
    session_id = _get_active_session(task_id)
    if session_id is None:
        return
    _set_active_session(task_id, None)
    agent_id = (BatchPickTask.objects.filter(pk=task_id)
                .values_list('agent_id', flat=True).first())
    agent = Agent.objects.filter(pk=agent_id).first() if agent_id else None
    if agent is not None:
        agent_service.finish_pick_session(agent, session_id)


def _task_status(task_id: int):
    return BatchPickTask.objects.filter(pk=task_id).values_list('status', flat=True).first()


def _next_batch_no(task) -> int:
    """续跑时避开已用过的批次号（session_id 在同一任务内不复用）。"""
    used = [abs(sid) % PICK_SESSION_FACTOR for sid in
            task.items.filter(session_id__isnull=False)
            .values_list('session_id', flat=True)
            if _int_or_none(sid) is not None and int(sid) < 0]
    return (max(used) if used else 0) + 1


def _start_batch(task, agent, session_id, batch_key, pending) -> bool:
    """建 pick 会话（不落 RecordSession）；忙/离线/通道不可用置 paused 返回 False。"""
    # 供 cancel/断线收口与前端展示：本批待拾取项标记所属会话
    BatchPickItem.objects.filter(
        pk__in=[item.pk for item in pending], status='pending').update(session_id=session_id)
    try:
        agent_service.start_pick_session(agent, session_id,
                                         _pick_config(task, batch_key, pending))
    except (agent_service.AgentSessionBusy, agent_service.AgentOffline,
            agent_service.AgentChannelUnavailable) as exc:
        _pause_task(task, f'{exc}，已暂停，可续跑')
        return False
    _set_active_session(task.id, session_id)
    return True


def _pick_config(task, batch_key, pending) -> dict:
    """pick 会话 config：登录态内存直传（不落盘、不写日志）+ 首项 URL 与用例视口。"""
    from apps.ui_auto.services.recorder_service import effective_viewport

    profile = AuthProfile.objects.filter(pk=batch_key).first() if batch_key else None
    first_case = pending[0].case if pending else None
    return {
        # 不预置 host：pick 脚本随 context 初始化注入，首项由 execute_action(goto) 导航——
        # 避免录制口径的 networkidle 等待被长轮询页面拖到 ready 超时
        'host': '',
        'viewport': effective_viewport(first_case),
        'ignore_https_errors': bool(task.project.ignore_https_errors),
        'auth_storage_state': profile.storage_state if profile is not None else None,
    }


def _wait_pick_ready(session_id: int, stop: threading.Event) -> bool:
    """等 Agent ready（派发标记被 on_session_ready 清掉），超 AGENT_READY_TIMEOUT 判失败。"""
    timeout = int(getattr(settings, 'AGENT_READY_TIMEOUT', DEFAULT_READY_TIMEOUT))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if stop.is_set():
            return False
        if agent_channel.read_dispatch_pending(session_id) is None:
            return True
        time.sleep(PICK_POLL_INTERVAL)
    return False


def _dispatch_item(task, agent, session_id, item):
    """单项下发：goto 目标页 → 等 Agent 点选回传（超时标 timeout 并继续后续项）。"""
    changed = BatchPickItem.objects.filter(pk=item.pk, status='pending').update(
        status='dispatching', session_id=session_id, started_at=timezone.now(), error='')
    if not changed:
        return
    try:
        agent_service.send_execute_action(
            agent, session_id, {'action': 'goto', 'url': item.url},
            timeout=PICK_ACTION_TIMEOUT)
    except agent_channel.ChannelUnavailable as exc:
        BatchPickItem.objects.filter(pk=item.pk).update(
            status='failed', error=f'指令下发失败: {exc}'[:500],
            finished_at=timezone.now())
        _refresh_counts(task)
        return
    BatchPickItem.objects.filter(pk=item.pk, status='dispatching').update(
        status='waiting', started_at=timezone.now())
    deadline = time.monotonic() + PICK_ITEM_TIMEOUT
    while time.monotonic() < deadline:
        status = (BatchPickItem.objects.filter(pk=item.pk)
                  .values_list('status', flat=True).first())
        if status != 'waiting' or _stop_event(task.id).is_set():
            break
        time.sleep(PICK_POLL_INTERVAL)
    BatchPickItem.objects.filter(pk=item.pk, status='waiting').update(
        status='timeout', error='等待点选超时，已跳过', finished_at=timezone.now())
    _refresh_counts(task)


def _counts(task) -> dict:
    """按 item 状态回算计数：timeout 计入失败（resume 时与 failed 同复位）。"""
    rows = (BatchPickItem.objects.filter(task=task)
            .values('status').annotate(count=Count('id')))
    by_status = {row['status']: row['count'] for row in rows}
    return {
        'picked': by_status.get('picked', 0),
        'failed': by_status.get('failed', 0) + by_status.get('timeout', 0),
        'skipped': by_status.get('skipped', 0),
    }


def _refresh_counts(task):
    stats = _counts(task)
    BatchPickTask.objects.filter(pk=task.pk).update(
        picked=stats['picked'], failed=stats['failed'], skipped=stats['skipped'])
    task.picked, task.failed, task.skipped = (
        stats['picked'], stats['failed'], stats['skipped'])
    return stats


def _final_status(task) -> str:
    """全部批次结束：可拾取项全成功=completed，部分/全无=partial/failed（跳过项不计入）。"""
    stats = _counts(task)
    usable = max(0, (task.total or 0) - stats['skipped'])
    if usable and stats['picked'] >= usable:
        return 'completed'
    return 'partial' if stats['picked'] else 'failed'


def _pause_task(task, error):
    BatchPickTask.objects.filter(pk=task.pk).exclude(status='cancelled').update(
        status='paused', error=str(error)[:500])
    task.status = 'paused'
    logger.warning(f'批量拾取已暂停: task={task.id}, error={error}')


def _finish_task(task, status, error=''):
    BatchPickTask.objects.filter(pk=task.pk).exclude(status='cancelled').update(
        status=status, error=str(error)[:500])
    task.status = status
    logger.info(f'批量拾取结束: task={task.id}, status={status}, '
                f'picked={task.picked}, failed={task.failed}, skipped={task.skipped}')


# ---------------- Agent 回执（Consumer 调用） ----------------

def on_session_ready(agent, session_id) -> bool:
    """pick 会话 ready：清派发标记并返回 True；非 pick 会话返回 False 走原逻辑。"""
    if not is_pick_session(session_id):
        return False
    sid = int(session_id)
    if not BatchPickTask.objects.filter(
            pk=(-sid) // PICK_SESSION_FACTOR, project_id=agent.project_id).exists():
        return False
    agent_channel.clear_dispatch_pending(session_id)
    logger.info(f'批量拾取会话已就绪: agent={agent.id}, session={session_id}')
    return True


def on_pick_result(agent, session_id, picked) -> bool:
    """点选回传：写入本会话 waiting 项（method/value 必填）并刷新任务计数。"""
    sid = _int_or_none(session_id)
    if sid is None or not isinstance(picked, dict):
        return False
    method = str(picked.get('method') or '').strip()
    value = str(picked.get('value') or '').strip()
    if not method or not value:
        logger.warning(f'忽略缺少定位的拾取回传: agent={agent.id}, session={sid}')
        return False
    payload = {key: picked[key] for key in PICKED_KEYS if key in picked}
    payload['method'], payload['value'] = method, value
    payload['elem_index'] = max(0, _int_or_none(payload.get('elem_index')) or 0)
    item = (BatchPickItem.objects
            .filter(session_id=sid, status='waiting', task__project_id=agent.project_id)
            .order_by('id').first())
    if item is None:
        return False
    updated = BatchPickItem.objects.filter(pk=item.pk, status='waiting').update(
        picked=payload, status='picked', error='', finished_at=timezone.now())
    if not updated:
        return False
    _refresh_counts(item.task)
    logger.info(f'批量拾取已收到点选: task={item.task_id}, item={item.id}, '
                f'{method}={value[:80]}')
    return True


def on_action_result(agent, session_id, payload) -> bool:
    """pick 会话导航回执（边界 3）：goto 失败 → 当前项标记 failed 并跳过后续等待。

    成功回执只表示页面已导航，点选仍等待 pick_result；非 pick 会话返回 False 走原逻辑。
    """
    if not is_pick_session(session_id):
        return False
    if payload.get('ok') is not False:
        return True
    sid = int(session_id)
    error = str(payload.get('error') or '页面导航失败')[:500]
    item = (BatchPickItem.objects
            .filter(session_id=sid, status__in=('dispatching', 'waiting'),
                    task__project_id=agent.project_id)
            .order_by('id').first())
    if item is None:
        return True
    BatchPickItem.objects.filter(pk=item.pk).update(
        status='failed', error=error, finished_at=timezone.now())
    _refresh_counts(item.task)
    logger.warning(f'批量拾取导航失败，跳过该项: task={item.task_id}, item={item.id}, '
                   f'url={item.url}, error={error[:120]}')
    return True


def on_agent_offline(agent) -> int:
    """Agent 心跳超时离线：暂停其进行中的批量拾取任务（边界 2，保留已拾取可续跑）。

    硬断线（进程被杀/网络断）不会回 session_closed，只能靠离线扫描收口；
    返回被暂停的任务数。
    """
    tasks = list(BatchPickTask.objects.filter(
        agent=agent, status__in=('queued', 'running')))
    for task in tasks:
        BatchPickItem.objects.filter(
            task=task, status__in=ACTIVE_ITEM_STATUSES).update(
            status='pending', error='Agent 离线，可续跑', started_at=None)
        _pause_task(task, 'Agent 离线，已暂停，可续跑')
        _set_active_session(task.id, None)
        _stop_event(task.id).set()
    if tasks:
        agent_channel.release_session_map(agent.id)
        logger.warning(f'批量拾取因 Agent 离线暂停: agent={agent.id}, tasks={len(tasks)}')
    return len(tasks)


def on_session_closed(agent, session_id, reason) -> bool:
    """pick 会话断开：进行中项回 pending、任务置 paused，已拾取结果保留可续跑。"""
    if not is_pick_session(session_id):
        return False
    sid = int(session_id)
    task = BatchPickTask.objects.filter(
        pk=(-sid) // PICK_SESSION_FACTOR, project_id=agent.project_id).first()
    if task is None:
        return False
    # 正常收口（批末 stop_session）也会回 session_closed：没有进行中项就不算断线
    active = BatchPickItem.objects.filter(
        task=task, status__in=ACTIVE_ITEM_STATUSES).exists()
    if not active:
        _set_active_session(task.id, None)
        agent_channel.release_session_map(agent.id, sid)
        agent_channel.clear_dispatch_pending(sid)
        _refresh_counts(task)
        return True
    message = f'Agent 会话已断开（{reason or "unknown"}），可续跑'[:500]
    BatchPickItem.objects.filter(
        task=task, session_id=sid, status__in=ACTIVE_ITEM_STATUSES).update(
        status='pending', error=message, started_at=None)
    _pause_task(task, message)
    _set_active_session(task.id, None)
    agent_channel.release_session_map(agent.id, sid)
    agent_channel.clear_dispatch_pending(sid)
    _refresh_counts(task)
    return True


# ---------------- 任务操作 ----------------

def serialize_task(task) -> dict:
    """任务详情（A-5 轮询）：批次汇总 + 项列表；picked 仅透出展示白名单键。"""
    items = list(task.items.select_related('case', 'element').order_by('id'))
    batches = OrderedDict()
    for item in items:
        row = batches.setdefault(item.batch_key, {
            'key': item.batch_key, 'label': item.batch_label,
            'total': 0, 'picked': 0, 'pending': 0,
        })
        row['total'] += 1
        if item.status == 'picked':
            row['picked'] += 1
        elif item.status == 'pending':
            row['pending'] += 1
    agent = task.agent if task.agent_id else None
    return {
        'id': task.id,
        'project_id': task.project_id,
        'suite_run_id': task.suite_run_id,
        'agent_id': task.agent_id,
        'agent_name': agent.name if agent is not None else '',
        'status': task.status,
        'total': task.total,
        'picked': task.picked,
        'failed': task.failed,
        'skipped': task.skipped,
        'error': task.error,
        'created_at': _iso(task.created_at),
        'batches': list(batches.values()),
        'items': [_serialize_item(item) for item in items],
    }


def _serialize_item(item) -> dict:
    picked = item.picked if isinstance(item.picked, dict) else {}
    return {
        'id': item.id,
        'run_id': item.run_id,
        'case_id': item.case_id,
        'case_name': item.case.name if item.case_id and item.case else '',
        'action': item.action,
        'target': item.target,
        'element_id': item.element_id,
        'element_name': item.element_name,
        'record_step_id': item.record_step_id,
        'batch_key': item.batch_key,
        'batch_label': item.batch_label,
        'url': item.url,
        'status': item.status,
        'error': item.error,
        'session_id': item.session_id,
        'picked': {key: picked[key] for key in PICKED_KEYS if key in picked},
        'confirmed': bool(picked.get(CONFIRMED_KEY)),
        'started_at': _iso(item.started_at),
        'finished_at': _iso(item.finished_at),
    }


def confirm_task(task, user) -> dict:
    """拾取结果确认回填（A-6，幂等）：已绑元素改库、未绑元素建库并绑步骤。"""
    stats = {'updated_elements': 0, 'bound_steps': 0, 'unbound_steps': 0, 'skipped': 0}
    items = (task.items.filter(status='picked')
             .select_related('element', 'record_step', 'case').order_by('id'))
    for item in items:
        picked = item.picked if isinstance(item.picked, dict) else {}
        method = str(picked.get('method') or '').strip()
        value = str(picked.get('value') or '').strip()
        if picked.get(CONFIRMED_KEY) or not method or not value:
            stats['skipped'] += 1
            continue
        try:
            with transaction.atomic():
                applied = _confirm_item(task, item, picked, method, value, user)
        except Exception as exc:  # 单项失败不阻断其余回填，错误留在项上供重试
            logger.warning(f'批量拾取回填失败: item={item.id}, error={exc}')
            BatchPickItem.objects.filter(pk=item.pk).update(error=f'回填失败: {exc}'[:500])
            continue
        if applied['same']:
            stats['skipped'] += 1
        else:
            stats['updated_elements'] += 1
        if applied['bound']:
            stats['bound_steps'] += 1
        if applied['unbound']:
            stats['unbound_steps'] += 1
    _refresh_counts(task)
    logger.info(f'批量拾取确认回填: task={task.id}, {stats}')
    return stats


def _confirm_item(task, item, picked, method, value, user) -> dict:
    """单项落库：元素改库（未绑则按名建库/复用）→ 有来源步骤则绑元素。"""
    element = item.element
    if element is None:
        name = str(item.element_name or '').strip()[:500] or _default_element_name(
            item.target, item.action)
        element, _ = Element.objects.get_or_create(
            project_id=task.project_id, name=name, defaults={'created_by': user})
    result = _apply_locator(element, picked, method, value, user, item.run_id)
    bound = False
    if item.record_step_id and item.record_step is not None:
        if item.record_step.element_id != element.id:
            RecordStep.objects.filter(pk=item.record_step_id).update(element=element)
            bound = True
    payload = dict(picked)
    payload[CONFIRMED_KEY] = timezone.now().isoformat()
    BatchPickItem.objects.filter(pk=item.pk).update(
        element=element, picked=payload, error='')
    return {
        'same': bool(result.get('same')),
        'bound': bound,
        'unbound': item.record_step_id is None,
    }


def _apply_locator(element, picked, method, value, user, run_id):
    """定位写入口：延迟导入 element_repair，避免与元素服务循环依赖。"""
    from apps.ui_auto.services import element_repair

    kwargs = {
        'method': method,
        'value': value,
        'elem_index': max(0, _int_or_none(picked.get('elem_index')) or 0),
        'locators': picked.get('locators') if isinstance(picked.get('locators'), list) else [],
        'tag_html': str(picked.get('tag_html') or '')[:500],
        'expected_version': None,
        'source': 'repick',
        'user': user,
        'run_id': run_id,
    }
    frame_chain = picked.get('frame_chain')
    if isinstance(frame_chain, list) and frame_chain:
        kwargs['extra'] = {'frame_chain': frame_chain}
    return element_repair.apply_locator(element, **kwargs)


def recover_on_startup() -> int:
    """web 进程启动恢复：重启后 queued/running 任务已无线程驱动 → 置 paused 可续跑。

    仅由 web 进程调用（apps.ready 按进程名 gate）：scheduler/asgi/qcluster 若也执行，
    会把另一个进程正在派发的任务误暂停。
    """
    tasks = list(BatchPickTask.objects.filter(status__in=('queued', 'running')))
    for task in tasks:
        BatchPickItem.objects.filter(
            task=task, status__in=ACTIVE_ITEM_STATUSES).update(
            status='pending', error='服务重启，已暂停，可续跑', started_at=None)
        _pause_task(task, '服务重启，已暂停，可续跑')
        _set_active_session(task.id, None)
        if task.agent_id:
            for sid in (task.items.filter(session_id__isnull=False)
                        .values_list('session_id', flat=True).distinct()):
                agent_channel.release_session_map(task.agent_id, sid)
        _refresh_counts(task)
    if tasks:
        logger.warning(f'批量拾取启动恢复：{len(tasks)} 个任务置暂停可续跑')
    return len(tasks)


def resume_task(task):
    """续跑（paused/partial/failed）：failed/timeout 项复位待拾取，已拾取结果保留。"""
    if task.status not in RESUMABLE_STATUSES:
        raise BatchPickConflict('当前状态不可续跑（仅已暂停/部分完成/失败可续跑）')
    # 先让残留线程收口，避免同任务双线程并发派发
    _stop_event(task.id).set()
    _join_worker(task.id)
    with transaction.atomic():
        BatchPickItem.objects.filter(task=task, status__in=('failed', 'timeout')).update(
            status='pending', error='', started_at=None, finished_at=None)
        BatchPickTask.objects.filter(pk=task.pk).update(status='queued', error='')
    task.status = 'queued'
    task.error = ''
    _refresh_counts(task)
    _start_worker(task.id)
    logger.info(f'批量拾取已续跑: task={task.id}')


def cancel_task(task):
    """取消：停线程、进行中项置 skipped 并停其 pick 会话、任务置 cancelled。"""
    if task.status == 'cancelled':
        return
    _stop_event(task.id).set()
    active_session = _get_active_session(task.id)
    session_ids = {sid for sid in task.items
                   .filter(status__in=ACTIVE_ITEM_STATUSES, session_id__isnull=False)
                   .values_list('session_id', flat=True)}
    if active_session is not None:
        session_ids.add(active_session)
    BatchPickTask.objects.filter(pk=task.pk).update(status='cancelled', error='用户已取消')
    BatchPickItem.objects.filter(
        task=task, status__in=ACTIVE_ITEM_STATUSES).update(
        status='skipped', error='任务已取消', finished_at=timezone.now())
    agent = task.agent if task.agent_id else None
    if agent is not None:
        for session_id in session_ids:
            agent_service.finish_pick_session(agent, session_id)
    _join_worker(task.id)
    _refresh_counts(task)
    task.status = 'cancelled'
    logger.info(f'批量拾取已取消: task={task.id}')
