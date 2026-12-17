"""点选式元素拾取服务（US-REPAIR-02）：会话页步骤「重新拾取」的干净浏览器拾取会话。

主路径：worker 线程持有**干净** headed Chromium（不注入 recorder.js），context 级
add_init_script 注入 selector_chain.js（定位链公共件）+ repicker.js（picker 模式），
用户在页面点选目标元素 → `__repickPicked` binding 回传定位载荷（内存态，不落库）
→ 平台轮询 picked → 两段式确认回填（端点侧 repick_views，双落点拍板 a）。
生命周期/互斥/超时/探活口径同 AuthCaptureService（auth_service.py 先例模板）；
登记表内存态单例（不落库），终态条目保留供轮询，步骤互斥随终态释放。
US-SUITE-03 扩展元素级入口：无步骤上下文（step_id 可为 None），入口地址可由显式 url /
元素首个绑定步骤会话 host 解析，元素级互斥走 _by_element。
#100：发起时携带 agent 走 Agent 通道（同构换执行器）——复用批量拾取已打通的
kind=pick 注入链与 pick_result 上行（scope=step/element 单目标语义），服务端只剩
「登记表 + 上行分流 + 服务端单时钟超时」，confirm 双落点/cancel/互斥全复用。
#100 P1：web/asgi 分进程部署时内存登记表互不可见——认领状态落 Redis 标记
（agent_channel ``repick:{id}:state``），点选定位载荷（非凭证）暂存
``repick:{id}:picked``，confirm 后/终态收口即取即删。
"""
import itertools
import json
import logging
import threading
import time
from pathlib import Path

from django.conf import settings
from django.utils import timezone
from playwright.sync_api import sync_playwright

from apps.ui_auto.models import Element, RecordStep
from apps.ui_auto.services import agent_channel, agent_service, redis_runtime
from apps.ui_auto.services.auth_resolve import resolve_auth_profile, resolve_session_auth_profile
from apps.ui_auto.services.auth_service import effective_ignore_https_errors_for_record_session
from apps.ui_auto.services.recorder_service import effective_viewport

logger = logging.getLogger(__name__)

REPICK_WAIT_SECONDS = 5 * 60  # 拾取等待超时（300s 未确认自动取消关浏览器）
REPICK_MAX_PER_PROJECT = 3    # 同项目并发拾取预算（超出发起 409）
# #100：Agent 拾取会话 id 负数命名空间（区别于批量拾取的 task_id*10000 段）
REPICK_SESSION_BASE = 800_000_000

ACTIVE_STATUSES = ('starting', 'waiting', 'picked')              # 进行中（占互斥/并发预算）
TERMINAL_STATUSES = ('completed', 'cancelled', 'timeout', 'failed')  # 终态（轮询可见）


class RepickConflictError(RuntimeError):
    """拾取互斥/并发预算冲突（视图映射 409）。"""


class RepickStateUnavailable(RuntimeError):
    """独立拾取活动状态无法确认，合并不放行。"""


def _read_picker_scripts():
    """读 picker 注入脚本（selector_chain.js 定位链公共件 + repicker.js picker 模式）。"""
    public_dir = Path(settings.BASE_DIR) / 'client_runtime' / 'public'
    try:
        chain_js = (public_dir / 'selector_chain.js').read_text(encoding='utf-8')
        picker_js = (public_dir / 'repicker.js').read_text(encoding='utf-8')
    except OSError as e:
        raise RuntimeError(f'拾取脚本未部署（selector_chain.js/repicker.js）: {e}')
    return chain_js, picker_js


class RepickService:
    """拾取会话服务（模块级单例；登记表内存态不落库）。"""

    def __init__(self):
        self._pickings = {}  # repick_id -> entry
        self._by_step = {}   # step_id -> repick_id（进行中互斥）
        self._by_element = {}  # element_id -> repick_id（元素级进行中互斥）
        self._lock = threading.Lock()
        self._ids = itertools.count(1)

    # ---------- 生命周期 ----------

    @staticmethod
    def _first_bound_session(element_id):
        """元素首个绑定步骤的会话（元素级拾取的入口地址/有效配置回退来源）。"""
        if not element_id:
            return None
        bound = (RecordStep.objects.filter(element_id=element_id)
                 .select_related('session__project').order_by('id').first())
        return bound.session if bound else None

    def start_repick(self, step=None, element=None, url=None, agent=None) -> int:
        """发起拾取：step/element 二选一（同时传以 step 为准）→ worker 开干净 headed 浏览器。

        入口地址解析：显式 url > 步骤会话 host > 元素首个绑定步骤会话 host，全空抛
        ValueError（视图映射 400）。元素级入口无步骤上下文：state['step_id'] 为 None，
        互斥走 _by_element；步骤级仍走 _by_step，终态一并释放。
        element_id 在发起时快照入 state：元素后被删（SET_NULL 会把 step.element 置空）
        时 confirm 仍能识别「已关联但已删除」给出 400 引导，而非静默降级为步骤回填。
        登录态按绑定用例覆盖 → 环境默认解析，内存直传服务端 context 或 Agent config。
        #100：携带 agent 时下发到用户本机 Agent（kind=pick + scope 单目标语义），
        不读本机 picker 脚本、不开本机浏览器；不带 agent = 服务端本机 headed。
        """
        if step is None and element is None:
            raise ValueError('缺少拾取目标（步骤或元素二选一）')
        if step is not None:
            session = step.session
            element_id = step.element_id
        else:
            if not element.pk or not Element.objects.filter(pk=element.pk).exists():
                raise ValueError('元素不存在或已删除')
            session = None
            element_id = element.id
        if step is not None and session.status == 'recording':
            raise RuntimeError('录制中不可重新拾取，请先停止录制')
        # 元素级入口无步骤：回退到元素首个绑定步骤的会话取入口地址/有效配置
        bound_session = self._first_bound_session(element_id)
        if step is None:
            session = bound_session
        host = (url or '').strip()
        if not host and step is not None:
            host = (step.session.host or '').strip()
        if not host and bound_session is not None:
            host = (bound_session.host or '').strip()
        if not host:
            raise ValueError('缺少拾取入口地址')
        profile = (resolve_session_auth_profile(session, host=host)
                   if session is not None else
                   resolve_auth_profile(host=host, project=element.project))
        auth_storage_state = profile.storage_state if profile is not None else None
        if agent is None:
            chain_js, picker_js = _read_picker_scripts()
        else:
            chain_js = picker_js = None  # Agent 侧注入链零改动（agent_runtime 自带脚本）
        ignore_https_errors = (
            effective_ignore_https_errors_for_record_session(session) if session is not None
            else element.project.ignore_https_errors)
        # US-ENV-02：会话有效 viewport（请求线程定型后随 worker 参数内存直传；
        # 回退=录制端默认 1280x720；元素级用绑定会话，无绑定回退默认）
        viewport = effective_viewport(session)
        project_id = step.session.project_id if step is not None else element.project_id
        with self._lock:
            existing = (self._by_step.get(step.id) if step is not None
                        else self._by_element.get(element.id))
            if existing is not None and self._is_active_locked(existing):
                raise RepickConflictError('该步骤已有进行中的拾取' if step is not None
                                          else '该元素已有进行中的拾取')
            active = sum(1 for e in self._pickings.values()
                         if e['state']['project_id'] == project_id
                         and e['state']['status'] in ACTIVE_STATUSES)
            if active >= REPICK_MAX_PER_PROJECT:
                raise RepickConflictError(f'同项目最多同时 {REPICK_MAX_PER_PROJECT} 个拾取会话')
            repick_id = next(self._ids)
            state = {'status': 'starting', 'created_at': timezone.now().isoformat(),
                     'step_id': step.id if step is not None else None,
                     'session_id': session.id if session is not None else None,
                     'project_id': project_id, 'host': host,
                     'element_id': element_id,
                     'picked': None, 'last_activity': time.monotonic()}
            ready = threading.Event()
            result = {'ok': False, 'error': ''}
            entry = {'state': state, 'cmd_queue': [], 'queue_lock': threading.Lock(),
                     'ready': ready, 'result': result}
            self._pickings[repick_id] = entry
            if step is not None:
                self._by_step[step.id] = repick_id
            else:
                self._by_element[element.id] = repick_id
        if agent is None:
            worker = threading.Thread(
                target=self._repick_worker,
                args=(repick_id, state, entry, chain_js, picker_js,
                      ignore_https_errors, viewport, auth_storage_state, ready, result),
                daemon=True, name=f'repick-{repick_id}')
            entry['thread'] = worker
            worker.start()
            ready_error = None if ready.wait(timeout=45) else '拾取浏览器启动超时（目标环境无响应）'
            if ready_error is None and not result['ok']:
                ready_error = result['error'] or '拾取浏览器启动失败'
        else:
            self._start_agent_repick(repick_id, entry, agent, step, element,
                                     host, ignore_https_errors, viewport, auth_storage_state)
            # P1：Agent 通路跨进程——就绪以 Redis 状态标记为准（asgi 侧认领翻转）
            ready_error = self._wait_agent_repick_ready(repick_id)
        if ready_error is not None:
            self._teardown_repick(repick_id)
            self._release_agent_repick(entry)
            raise RuntimeError(ready_error)
        return repick_id

    # ---------- #100：Agent 通道拾取（复用 kind=pick 基建，单目标语义） ----------

    @staticmethod
    def repick_agent_session_id(repick_id: int) -> int:
        """Agent 拾取会话 id：负数独立命名空间（不与批量拾取/录制会话冲突）。"""
        return -(REPICK_SESSION_BASE + int(repick_id))

    @staticmethod
    def _decode_repick_session(session_id):
        """反解 repick 会话 id；非本族会话返回 None（Consumer 分流判定用）。"""
        try:
            sid = int(session_id)
        except (TypeError, ValueError):
            return None
        if sid >= 0:
            return None
        repick_id = -sid - REPICK_SESSION_BASE
        return repick_id if repick_id > 0 else None

    def _agent_repick_entry(self, session_id):
        """按 Agent 会话 id 找拾取 entry（含终态保留条目）；非本族/已清除返回 None。"""
        repick_id = self._decode_repick_session(session_id)
        if repick_id is None:
            return None
        with self._lock:
            entry = self._pickings.get(repick_id)
        if entry is None or entry.get('agent_session_id') != int(session_id):
            return None
        return entry

    def _start_agent_repick(self, repick_id, entry, agent, step, element,
                            host, ignore_https_errors, viewport, auth_storage_state):
        """登记跨进程状态标记 → 下发 pick 会话（scope 单目标语义）到 Agent → 起超时看守线程。"""
        session_id = self.repick_agent_session_id(repick_id)
        entry['agent'] = agent
        entry['agent_session_id'] = session_id
        state = entry['state']
        # P1：认领状态落 Redis 标记（web/asgi 分进程时内存登记表互不可见）；
        # 标记只含轻量状态词与归属元数据，点选载荷走独立 picked 键（即取即删）
        if not agent_channel.write_repick_state(repick_id, {
                'session_id': session_id, 'status': state['status'],
                'project_id': state['project_id'], 'agent_id': agent.id,
                'step_id': state.get('step_id'), 'element_id': state.get('element_id'),
                'host': host, 'error': '', 'ts': int(time.time())}):
            self._teardown_repick(repick_id)
            raise agent_service.AgentChannelUnavailable('Redis 不可用，暂无法登记拾取会话')
        try:
            agent_service.start_pick_session(agent, session_id, {
                'host': host,
                'viewport': viewport,
                'ignore_https_errors': ignore_https_errors,
                'auth_storage_state': auth_storage_state,
                'scope': 'step' if step is not None else 'element',
                'target': step.id if step is not None else element.id,
            })
        except Exception:
            self._teardown_repick(repick_id)
            # 会话未发出：标记按失败收口（防孤儿标记误导后续认领）
            agent_channel.update_repick_state(
                repick_id, status='failed', error='拾取会话下发失败')
            raise
        watcher = threading.Thread(
            target=self._agent_repick_watcher, args=(repick_id,),
            daemon=True, name=f'repick-agent-{repick_id}')
        entry['thread'] = watcher
        watcher.start()

    def _wait_agent_repick_ready(self, repick_id, timeout=45):
        """Agent 拾取就绪等待：轮询 Redis 状态标记（asgi 侧翻转，跨进程可见）。

        返回 None=就绪（waiting）；否则为失败/超时错误文案（45s 上限不变）。
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            marker = agent_channel.read_repick_state(repick_id)
            if marker is not None:
                status = marker.get('status')
                if status == 'waiting':
                    return None
                if status in TERMINAL_STATUSES:
                    return marker.get('error') or f'拾取会话启动失败（{status}）'
            time.sleep(0.3)
        return '拾取浏览器启动超时（目标环境无响应）'

    def _release_agent_repick(self, entry):
        """释放 Agent 拾取会话占用（stop_session 尽力下发 + 映射/派发标记释放）。"""
        agent = entry.get('agent')
        session_id = entry.get('agent_session_id')
        if agent is None or session_id is None:
            return
        try:
            agent_service.finish_pick_session(agent, session_id)
        except Exception as e:  # noqa: BLE001 收口失败不阻断主流程
            logger.warning(f'Agent 拾取会话收口异常: session={session_id}, error={e}')

    def _finish_agent_repick(self, repick_id, entry, mark: str):
        """Agent 拾取终态收口：翻转标记 + picked 载荷即取即删 + 释放占用 + 互斥释放。"""
        agent_channel.update_repick_state(repick_id, status=mark)
        agent_channel.clear_repick_picked(repick_id)
        self._release_agent_repick(entry)
        self._teardown_repick(repick_id, mark=mark)

    def _agent_repick_watcher(self, repick_id):
        """Agent 拾取看守：镜像 Redis 标记 → 本地状态；REPICK_WAIT_SECONDS 未确认自动取消。

        P1：asgi 侧的 ready/点选/中断翻转都落在标记上，本地 entry 只作轮询视图；
        picked 载荷在标记转 picked 时取回本地（confirm 双落点复用不变）；
        标记丢失（TTL 过期/异常）按失败收口。
        """
        last_touch = time.monotonic()
        while True:
            entry = self.get_picking(repick_id)
            if entry is None:
                return
            state = entry['state']
            if state['status'] in TERMINAL_STATUSES:
                return
            marker = agent_channel.read_repick_state(repick_id)
            if marker is None:
                logger.warning(f'Agent 拾取会话 {repick_id} 状态标记丢失，按失败收口')
                self._release_agent_repick(entry)
                self._teardown_repick(repick_id, mark='failed')
                return
            mstatus = marker.get('status')
            if mstatus and mstatus != state['status']:
                state['status'] = mstatus
                state['last_activity'] = time.monotonic()
                if marker.get('error'):
                    state['error'] = marker['error']
                if mstatus == 'picked':
                    picked = agent_channel.read_repick_picked(repick_id)
                    if isinstance(picked, dict):
                        state['picked'] = picked
                if mstatus in TERMINAL_STATUSES:
                    # asgi 侧已收口（中断/拒绝/离线）：本地同步终态 + 释放占用/互斥
                    self._finish_agent_repick(repick_id, entry, mstatus)
                    return
            if time.monotonic() - last_touch > 30:
                agent_channel.write_repick_state(repick_id, marker)  # 续 TTL 防会话期内过期
                last_touch = time.monotonic()
            if time.monotonic() - state['last_activity'] > REPICK_WAIT_SECONDS:
                logger.info(f'Agent 拾取会话 {repick_id} 等待超时，自动取消')
                self._finish_agent_repick(repick_id, entry, 'timeout')
                return
            time.sleep(0.5)

    def on_session_ready(self, agent, session_id) -> bool:
        """session_ready 分流（Consumer 调用）：按 Redis 标记认领 → 转 waiting。

        无标记=非本族登记会话/已过期 → 不认领（交后续分流）；单进程同部署时
        同步本地条目供状态轮询立即可见（分进程由看守线程镜像标记）。
        """
        repick_id = self._decode_repick_session(session_id)
        if repick_id is None:
            return False
        marker = agent_channel.read_repick_state(repick_id)
        if marker is None:
            return False
        if marker.get('project_id') != agent.project_id:
            return True
        if marker.get('session_id') is not None \
                and int(marker['session_id']) != int(session_id):
            logger.warning(f'忽略会话 id 不匹配的拾取 ready: repick={repick_id}')
            return True
        agent_channel.clear_dispatch_pending(session_id)
        if marker.get('status') == 'starting':
            agent_channel.update_repick_state(repick_id, status='waiting')
        entry = self._agent_repick_entry(session_id)
        if entry is not None:
            state = entry['state']
            if state['status'] == 'starting':
                state['status'] = 'waiting'
            state['last_activity'] = time.monotonic()
        logger.info(f'Agent 拾取会话已就绪: repick={repick_id}, agent={agent.id}')
        return True

    def on_pick_result(self, agent, session_id, picked) -> bool:
        """pick_result 分流（Consumer 调用）：按标记校验 → 载荷暂存 picked 键 + 翻转 picked。"""
        repick_id = self._decode_repick_session(session_id)
        if repick_id is None:
            return False
        marker = agent_channel.read_repick_state(repick_id)
        if marker is None:
            return False
        if marker.get('project_id') != agent.project_id:
            return True
        if marker.get('agent_id') != agent.id:
            logger.warning(f'忽略非归属 Agent 的拾取结果: session={session_id}, agent={agent.id}')
            return True
        if marker.get('status') in TERMINAL_STATUSES:
            return True
        if not isinstance(picked, dict) or not picked.get('method') or not picked.get('value'):
            logger.warning(f'Agent 拾取载荷缺少 method/value（忽略）: session={session_id}')
            return True
        # 定位数据非凭证：picked 键短 TTL 暂存，confirm 后/终态收口即取即删
        agent_channel.write_repick_picked(repick_id, dict(picked))
        agent_channel.update_repick_state(repick_id, status='picked')
        entry = self._agent_repick_entry(session_id)
        if entry is not None:
            state = entry['state']
            state['picked'] = dict(picked)
            state['status'] = 'picked'
            state['last_activity'] = time.monotonic()
        logger.info(f"Agent 拾取会话收到点选: repick={repick_id}, "
                    f"{picked.get('method')}={str(picked.get('value'))[:80]}")
        return True

    def on_session_closed(self, agent, session_id, reason) -> bool:
        """Agent 会话断开：进行中=既有「用户关浏览器=取消」口径（cancelled + 互斥释放）。"""
        repick_id = self._decode_repick_session(session_id)
        if repick_id is None:
            return False
        marker = agent_channel.read_repick_state(repick_id)
        if marker is None:
            # 解码命中但无登记标记：可能是捕获族会话（900M 段落入本族解码范围）——
            # 不认领，交后续分流；本族映射释放由收口路径完成
            return False
        if marker.get('status') in TERMINAL_STATUSES:
            agent_channel.release_session_map(agent.id, session_id)
            agent_channel.clear_dispatch_pending(session_id)
            return True  # 正常收口（confirm/cancel 后 Agent 回 session_closed）
        logger.info(f'Agent 拾取会话中断（按取消收口）: repick={repick_id}, reason={reason}')
        agent_channel.update_repick_state(
            repick_id, status='cancelled', error=f'Agent 会话已断开（{reason or "unknown"}）')
        agent_channel.clear_repick_picked(repick_id)
        agent_channel.release_session_map(agent.id, session_id)
        agent_channel.clear_dispatch_pending(session_id)
        entry = self._agent_repick_entry(session_id)
        if entry is not None:
            self._teardown_repick(repick_id, mark='cancelled')
        return True

    def on_agent_refusal(self, agent, session_id, message) -> bool:
        """agent_busy/session_error 分流（Consumer 调用）：下发即失败 → failed 并唤醒发起方。"""
        repick_id = self._decode_repick_session(session_id)
        if repick_id is None:
            return False
        marker = agent_channel.read_repick_state(repick_id)
        if marker is None:
            # 同 on_session_closed：无登记标记不认领（可能是捕获族 900M 段落）
            return False
        error = f'Agent 无法启动拾取会话: {message or "未知原因"}'
        agent_channel.update_repick_state(repick_id, status='failed', error=error)
        agent_channel.release_session_map(agent.id, session_id)
        agent_channel.clear_dispatch_pending(session_id)
        entry = self._agent_repick_entry(session_id)
        if entry is not None:
            self._teardown_repick(repick_id, mark='failed')
        logger.warning(f'Agent 拒绝拾取会话: repick={repick_id}, agent={agent.id}')
        return True

    def on_agent_offline(self, agent) -> int:
        """Agent 心跳离线（离线扫描调用）：进行中的 Agent 拾取按既有 cancel 口径收口。

        本地条目（本进程发起的会话）与 Redis 标记扫描（分进程部署的跨进程真相）
        双通道收口，按 repick_id 去重；任一侧进程跑到扫描都能收口。
        """
        with self._lock:
            repick_ids = {rid for rid, e in self._pickings.items()
                          if e.get('agent') is not None and e['agent'].id == agent.id
                          and e['state']['status'] in ACTIVE_STATUSES}
        for marker in agent_channel.scan_repick_states():
            if marker.get('agent_id') == agent.id \
                    and marker.get('status') in ACTIVE_STATUSES:
                repick_ids.add(marker['id'])
        for repick_id in repick_ids:
            agent_channel.update_repick_state(
                repick_id, status='cancelled', error='Agent 离线，拾取会话已终止')
            agent_channel.clear_repick_picked(repick_id)
            session_id = self.repick_agent_session_id(repick_id)
            agent_channel.release_session_map(agent.id, session_id)
            agent_channel.clear_dispatch_pending(session_id)
            if self.get_picking(repick_id) is not None:
                self._teardown_repick(repick_id, mark='cancelled')
            logger.warning(f'Agent 离线收口拾取会话: repick={repick_id}, agent={agent.id}')
        return len(repick_ids)


    def get_picking(self, repick_id: int):
        with self._lock:
            return self._pickings.get(repick_id)

    def active_element_blockers(self, project_id, element_ids):
        """只读返回独立拾取活动项；Redis 或 Agent 标记不明时拒绝合并。"""
        element_ids = {int(value) for value in element_ids}
        with self._lock:
            entries = [(repick_id, entry) for repick_id, entry in self._pickings.items()
                       if entry['state'].get('project_id') == project_id
                       and entry['state'].get('element_id') in element_ids
                       and entry['state'].get('status') in ACTIVE_STATUSES]
        if not redis_runtime.is_available():
            raise RepickStateUnavailable('独立拾取状态存储不可用')
        try:
            markers = agent_channel.scan_repick_states(strict=True)
        except Exception as exc:
            raise RepickStateUnavailable('独立拾取状态存储不可用') from exc
        marker_by_id = {marker['id']: marker for marker in markers
                        if marker.get('project_id') == project_id
                        and marker.get('element_id') in element_ids
                        and marker.get('status') in ACTIVE_STATUSES}
        for repick_id, entry in entries:
            if entry.get('agent_session_id') is not None \
                    and repick_id not in marker_by_id:
                raise RepickStateUnavailable('Agent 拾取活动标记不完整')
        blockers = []
        for repick_id, entry in entries:
            state = entry['state']
            blockers.append({
                'type': 'repick', 'id': repick_id,
                'element_id': state.get('element_id'), 'status': state.get('status'),
            })
        for marker in marker_by_id.values():
            blockers.append({
                'type': 'repick', 'id': marker['id'],
                'element_id': marker.get('element_id'), 'status': marker.get('status'),
            })
        return blockers

    def complete_repick(self, repick_id: int) -> bool:
        """确认回填后收口：worker 关浏览器，status='completed'（幂等）。"""
        return self._finish_repick(repick_id, 'complete', 'completed')

    def cancel_repick(self, repick_id: int) -> bool:
        """取消收口：关浏览器不落库，status='cancelled'（幂等 no-op）。"""
        return self._finish_repick(repick_id, 'cancel', 'cancelled')

    def _finish_repick(self, repick_id: int, action: str, mark: str) -> bool:
        entry = self.get_picking(repick_id)
        if not entry:
            return True  # 幂等 no-op
        if entry['state']['status'] in TERMINAL_STATUSES:
            return True
        if entry.get('agent_session_id') is not None:
            # #100：Agent 通道拾取——直接 stop_session + 释放映射，无本机浏览器命令队列
            self._finish_agent_repick(repick_id, entry, mark)
            return True
        try:
            self._repick_command(repick_id, action, timeout=10)
        except Exception as e:
            logger.warning(f'拾取 {repick_id} {action} 命令异常（直接清理）: {e}')
            self._teardown_repick(repick_id, mark=mark)
        return True

    def _repick_command(self, repick_id: int, action: str, timeout: float = 15) -> dict:
        entry = self.get_picking(repick_id)
        if not entry:
            raise RuntimeError('拾取会话不存在或已结束')
        cmd = {'action': action, 'event': threading.Event(), 'result': None}
        with entry['queue_lock']:
            entry['cmd_queue'].append(cmd)
        entry['state']['last_activity'] = time.monotonic()
        if not cmd['event'].wait(timeout=timeout):
            raise RuntimeError('拾取会话无响应')
        if isinstance(cmd['result'], Exception):
            raise cmd['result']
        return cmd['result']

    def _teardown_repick(self, repick_id: int, mark: str = None):
        """终态收口：mark 保留条目供轮询并释放步骤/元素互斥；无 mark=启动失败整条移除。"""
        with self._lock:
            entry = self._pickings.get(repick_id)
            if not entry:
                return
            step_id = entry['state'].get('step_id')
            if step_id is not None and self._by_step.get(step_id) == repick_id:
                self._by_step.pop(step_id, None)
            element_id = entry['state'].get('element_id')
            if element_id is not None and self._by_element.get(element_id) == repick_id:
                self._by_element.pop(element_id, None)
            if mark:
                entry['state']['status'] = mark
            else:
                self._pickings.pop(repick_id, None)

    def _is_active_locked(self, repick_id: int) -> bool:
        entry = self._pickings.get(repick_id)
        return bool(entry) and entry['state']['status'] in ACTIVE_STATUSES

    # ---------- worker ----------

    def _make_picked_handler(self, state):
        """__repickPicked binding：JS 点选后回传定位载荷 JSON（覆盖式，可重拾）。"""
        def _on_picked(source, payload):
            try:
                data = json.loads(payload) if isinstance(payload, str) else payload
            except (ValueError, TypeError):
                logger.warning('拾取载荷不是合法 JSON（忽略）')
                return
            if not isinstance(data, dict) or not data.get('method') or not data.get('value'):
                logger.warning('拾取载荷缺少 method/value（忽略）')
                return
            state['picked'] = data
            state['status'] = 'picked'
            state['last_activity'] = time.monotonic()
            logger.info(f"拾取会话收到点选: step={state['step_id']}, "
                        f"{data.get('method')}={str(data.get('value'))[:80]}")
        return _on_picked

    def _repick_worker(self, repick_id, state, entry, chain_js, picker_js,
                       ignore_https_errors, viewport, auth_storage_state, ready, result):
        """拾取 worker：干净 headed 浏览器（不注入 recorder.js）→ 等拾取/确认/取消/超时。
        viewport：US-ENV-02 有效视口（start_repick 定型传入）。
        auth_storage_state：按用例覆盖/环境默认解析的登录态，仅在内存直传。"""
        playwright = None
        browser = None
        try:
            playwright = sync_playwright().start()
            browser = playwright.chromium.launch(
                headless=False,
                args=['--start-maximized', '--window-size=1280,720',
                      f'--uitest-repick={repick_id}'],
            )
            # 干净 context：不注入 recorder.js，仅注入定位链公共件 + picker 模式
            context = browser.new_context(
                viewport=viewport,  # US-ENV-02：会话有效 viewport（回退=录制端默认 1280x720）
                ignore_https_errors=ignore_https_errors,
                storage_state=auth_storage_state or None,
            )
            context.add_init_script(chain_js)
            context.add_init_script(picker_js)
            context.expose_binding('__repickPicked', self._make_picked_handler(state))
            page = context.new_page()
            try:
                page.goto(state['host'], wait_until='domcontentloaded', timeout=20000)
            except Exception as e:
                result['error'] = f'目标环境不可达或导航超时（{state["host"]}）: {e}'
                ready.set()
                return
            state['status'] = 'waiting'
            state['page_url'] = page.url
            result['ok'] = True
            ready.set()
            logger.info(f"拾取会话 {repick_id} 等待点选: step={state['step_id']}, host={state['host']}")

            while True:
                # 超时自取消（REPICK_WAIT_SECONDS 未确认；拾取/命令刷新水位）
                if time.monotonic() - state['last_activity'] > REPICK_WAIT_SECONDS:
                    logger.info(f'拾取会话 {repick_id} 等待超时，自动取消')
                    state['status'] = 'timeout'
                    break
                cmd = self._pop_cmd(entry)
                if cmd is not None and cmd['action'] in ('complete', 'cancel'):
                    state['status'] = 'completed' if cmd['action'] == 'complete' else 'cancelled'
                    cmd['result'] = {'ok': True}
                    cmd['event'].set()
                    break
                # 泵 playwright 事件（__repickPicked binding 借此派发）+ 探活：
                # 用户关掉浏览器/页面 → 调用抛异常或页面关闭 → 自动取消
                try:
                    page.wait_for_timeout(300)
                except Exception:
                    logger.info(f'拾取会话 {repick_id} 浏览器已被关闭，自动取消')
                    state['status'] = 'cancelled'
                    break
                if page.is_closed():
                    logger.info(f'拾取会话 {repick_id} 页面已关闭，自动取消')
                    state['status'] = 'cancelled'
                    break
                time.sleep(0.1)
        except Exception as e:
            logger.error(f'拾取会话 {repick_id} worker 异常: {e}')
            if not ready.is_set():
                result['error'] = f'拾取浏览器启动失败: {e}'
                ready.set()
            state['status'] = 'failed'
        finally:
            try:
                if browser:
                    browser.close()
            except Exception:
                pass
            try:
                if playwright:
                    playwright.stop()
            except Exception:
                pass
            with entry['queue_lock']:
                pending, entry['cmd_queue'] = entry['cmd_queue'], []
            for c in pending:
                c['result'] = RuntimeError(f'拾取会话已结束（{state["status"]}）')
                c['event'].set()
            self._teardown_repick(repick_id, mark=state['status'])
            logger.info(f'拾取会话 {repick_id} worker 已退出（{state["status"]}）')

    @staticmethod
    def _pop_cmd(entry):
        with entry['queue_lock']:
            return entry['cmd_queue'].pop(0) if entry['cmd_queue'] else None
