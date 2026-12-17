"""登录态捕获服务（US-AUTH-01）：半自动捕获会话族 + 停录后重放提取族。

主路径（BR-2 半自动手工登录）：worker 线程持有**干净** headed 浏览器（不注入
recorder.js、不产生录制步骤），管理员在浏览器里手工登录（含验证码/多步），
回平台点「完成并导出」→ worker 线程内 `context.storage_state()` 导出并覆盖入库。
#100：发起时携带 agent 参数走 Agent 通道（同构换执行器）——服务端登记表/状态机/A1-A4
端点全沿用，浏览器执行器换为用户本机 Agent 会话（kind=capture）：`capture_command`
下行（complete/cancel）、`capture_result` 上行回传 storage_state（过通道即弃）。
#100 P1：web/asgi 分进程部署时内存登记表互不可见——认领状态落 Redis 标记
（agent_channel ``capture:{id}:state``），asgi 侧收 capture_result 校验后直写
AuthProfile 落库（storage_state 零暂存，标记只回传 result_profile_id）。
备选路径（BR-3 停录后重放提取）：独立 headless 线程复用 VERIFY-03 步骤解释器
重放已停止登录会话（密码经 secrets 渲染通道取值即用即弃），导出同口径入库。
安全红线（BR-4）：storage_state 永不进日志；本服务日志只打元数据。
"""
import itertools
import json
import logging
import os
import threading
import time

from django.utils import timezone
from playwright.sync_api import sync_playwright

from apps.core.models import Project
from apps.ui_auto.models import AuthProfile, RecordSession
from apps.ui_auto.services import agent_channel, agent_service
from apps.ui_auto.services.debug_interpreter import StepContext, execute_step
from apps.ui_auto.services.recorder_service import (
    DEFAULT_RECORD_VIEWPORT, effective_ignore_https_errors, effective_viewport,
)

logger = logging.getLogger(__name__)

CAPTURE_WAIT_SECONDS = 5 * 60    # 捕获等待手工登录超时（超时自取消关浏览器）
EXTRACTION_TIMEOUT_SECONDS = 3 * 60  # 重放提取任务超时
# #100：Agent 捕获会话 id 负数命名空间（区别于批量拾取的 task_id*10000 段）
CAPTURE_SESSION_BASE = 900_000_000
# #100：storage_state 入库体积护栏（服务端序列化超限即拒绝，防异常大载荷撑爆通道/库）
CAPTURE_STORAGE_STATE_MAX_BYTES = 1024 * 1024


class CaptureUnavailable(RuntimeError):
    """部署侧无可见桌面（容器 Xvfb 虚拟桌面），人工捕获无法进行。"""


def headed_interactive() -> bool:
    """人工交互浏览器是否渲染在可见桌面：容器 entrypoint 用 UITEST_HEADED_VISIBLE=0 标记不可见。

    非容器运行（本地开发机）不设置该变量，按可见处理。
    """
    return os.environ.get('UITEST_HEADED_VISIBLE', '1') != '0'


def _upsert_profile(project, host: str, name: str, storage_state: dict) -> AuthProfile:
    """维度覆盖 upsert（BR-1：同 (project,host,name) 覆盖更新，无历史版本）。"""
    profile, created = AuthProfile.objects.update_or_create(
        project=project, host=host, name=name,
        defaults={'storage_state': storage_state, 'last_refreshed_at': timezone.now()},
    )
    logger.info(f'AuthProfile {"新建" if created else "覆盖刷新"}: project={project.id}, host={host}, name={name}')
    return profile


class AuthCaptureService:
    """捕获会话服务（模块级单例）。"""

    def __init__(self):
        self._captures = {}    # capture_id -> entry
        self._extractions = {}  # extraction_id -> extraction entry
        self._lock = threading.Lock()
        self._ids = itertools.count(1)

    # ---------- 捕获会话族（主路径） ----------

    def start_capture(self, project, host: str, name: str, profile_id=None, agent=None) -> int:
        """发起半自动捕获：维度预检 → worker 线程开干净 headed 浏览器导航至环境。

        #100：携带 agent 时走 Agent 通道（同构换执行器）——浏览器在用户本机 Agent 侧
        打开，服务端登记表/状态机/超时口径不变；不带 agent = 单机路径逐字节不变。
        """
        if agent is None and not headed_interactive():
            raise CaptureUnavailable(
                '当前部署的浏览器渲染在容器虚拟桌面中，没有窗口可供人工登录：'
                '请为 web 容器配置 HEADED_DISPLAY（WSL2/WSLg 用 :0）与 HEADED_X11_DIR 后重启；'
                '或在带桌面的机器上运行平台')
        if profile_id is None and AuthProfile.objects.filter(
                project=project, host=host, name=name).exists():
            raise RuntimeError('同环境同名登录态已存在，请改用「重新捕获」覆盖或换个名称')
        with self._lock:
            capture_id = next(self._ids)
            state = {'status': 'starting', 'created_at': timezone.now().isoformat(),
                     'profile_id': profile_id, 'host': host, 'name': name,
                     'project_id': project.id, 'last_activity': time.monotonic()}
            ready = threading.Event()
            result = {'ok': False, 'error': ''}
            entry = {'state': state, 'cmd_queue': [], 'queue_lock': threading.Lock(),
                     'ready': ready, 'result': result}
            self._captures[capture_id] = entry
        if agent is None:
            worker = threading.Thread(
                target=self._capture_worker,
                args=(capture_id, project, state, entry, ready, result),
                daemon=True, name=f'auth-capture-{capture_id}')
            entry['thread'] = worker
            worker.start()
            ready_error = None if ready.wait(timeout=45) else '捕获浏览器启动超时（目标环境无响应）'
            if ready_error is None and not result['ok']:
                ready_error = result['error'] or '捕获浏览器启动失败'
        else:
            self._start_agent_capture(capture_id, project, entry, agent)
            # P1：Agent 通路跨进程——就绪以 Redis 状态标记为准（asgi 侧认领翻转）
            ready_error = self._wait_agent_capture_ready(capture_id)
        if ready_error is not None:
            self._teardown_capture(capture_id)
            self._release_agent_capture(entry)
            raise RuntimeError(ready_error)
        return capture_id

    # ---------- #100：Agent 通道捕获（同构换执行器） ----------

    @staticmethod
    def capture_session_id(capture_id: int) -> int:
        """Agent 捕获会话 id：负数独立命名空间（不与批量拾取/录制会话冲突）。"""
        return -(CAPTURE_SESSION_BASE + int(capture_id))

    @staticmethod
    def _decode_capture_session(session_id):
        """反解 capture 会话 id；非 capture 会话返回 None（用于 Consumer 分流判定）。"""
        try:
            sid = int(session_id)
        except (TypeError, ValueError):
            return None
        if sid >= 0:
            return None
        capture_id = -sid - CAPTURE_SESSION_BASE
        return capture_id if capture_id > 0 else None

    def _agent_capture_entry(self, session_id):
        """按 Agent 会话 id 找捕获 entry（含终态保留条目）；非本族/已清除返回 None。"""
        capture_id = self._decode_capture_session(session_id)
        if capture_id is None:
            return None
        with self._lock:
            entry = self._captures.get(capture_id)
        if entry is None or entry.get('agent_session_id') != int(session_id):
            return None
        return entry

    def _start_agent_capture(self, capture_id, project, entry, agent):
        """登记跨进程状态标记 → 下发 capture 会话到 Agent → 起管理线程（命令泵+单时钟超时）。"""
        session_id = self.capture_session_id(capture_id)
        entry['agent'] = agent
        entry['agent_session_id'] = session_id
        state = entry['state']
        # P1：认领状态落 Redis 标记（web/asgi 分进程时内存登记表互不可见）；
        # 标记只含轻量状态词与归属元数据，storage_state 永不入标记
        if not agent_channel.write_capture_state(capture_id, {
                'session_id': session_id, 'status': state['status'],
                'project_id': project.id, 'agent_id': agent.id,
                'host': state['host'], 'name': state['name'],
                'profile_id': state.get('profile_id'),
                'completing': False, 'complete_seq': None,
                'error': '', 'result_profile_id': None, 'ts': int(time.time())}):
            with self._lock:
                self._captures.pop(capture_id, None)
            raise agent_service.AgentChannelUnavailable('Redis 不可用，暂无法登记捕获会话')
        try:
            agent_service.start_capture_session(agent, session_id, {
                'kind': 'capture',
                'host': entry['state']['host'],
                'ignore_https_errors': effective_ignore_https_errors_for_project(project),
            })
        except Exception:
            with self._lock:
                self._captures.pop(capture_id, None)
            # 会话未发出：标记按失败收口（防孤儿标记误导后续认领）
            agent_channel.update_capture_state(
                capture_id, status='failed', error='捕获会话下发失败')
            raise
        manager = threading.Thread(
            target=self._agent_capture_manager,
            args=(capture_id, project, entry),
            daemon=True, name=f'auth-capture-agent-{capture_id}')
        entry['thread'] = manager
        manager.start()

    def _wait_agent_capture_ready(self, capture_id, timeout=45):
        """Agent 捕获就绪等待：轮询 Redis 状态标记（asgi 侧翻转，跨进程可见）。

        返回 None=就绪（waiting_login）；否则为失败/超时错误文案（45s 上限不变）。
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            marker = agent_channel.read_capture_state(capture_id)
            if marker is not None:
                status = marker.get('status')
                if status == 'waiting_login':
                    return None
                if status in ('failed', 'cancelled', 'timeout'):
                    return marker.get('error') or f'捕获会话启动失败（{status}）'
            time.sleep(0.3)
        return '捕获浏览器启动超时（目标环境无响应）'

    def _release_agent_capture(self, entry):
        """释放 Agent 捕获会话占用（stop_session 尽力下发 + 映射/派发标记释放）。"""
        agent = entry.get('agent')
        session_id = entry.get('agent_session_id')
        if agent is None or session_id is None:
            return
        try:
            agent_service.finish_pick_session(agent, session_id)
        except Exception as e:  # noqa: BLE001 收口失败不阻断主流程
            logger.warning(f'Agent 捕获会话收口异常: session={session_id}, error={e}')

    def on_session_ready(self, agent, session_id) -> bool:
        """session_ready 分流（Consumer 调用）：按 Redis 标记认领 → 转 waiting_login。

        无标记=非本族登记会话/已过期 → 不认领（交后续分流）；单进程同部署时
        同步本地条目供状态轮询立即可见（分进程由管理线程镜像标记）。
        """
        capture_id = self._decode_capture_session(session_id)
        if capture_id is None:
            return False
        marker = agent_channel.read_capture_state(capture_id)
        if marker is None:
            # 无登记标记不认领（解码范围内的陌生会话交后续分流）
            return False
        if marker.get('project_id') != agent.project_id:
            return True
        if marker.get('session_id') is not None \
                and int(marker['session_id']) != int(session_id):
            logger.warning(f'忽略会话 id 不匹配的捕获 ready: capture={capture_id}')
            return True
        agent_channel.clear_dispatch_pending(session_id)
        if marker.get('status') == 'starting':
            agent_channel.update_capture_state(capture_id, status='waiting_login')
        entry = self._agent_capture_entry(session_id)
        if entry is not None:
            state = entry['state']
            if state['status'] == 'starting':
                state['status'] = 'waiting_login'
            state['last_activity'] = time.monotonic()
        logger.info(f'Agent 捕获会话已就绪: capture={capture_id}, agent={agent.id}')
        return True

    def on_capture_result(self, agent, session_id, payload) -> bool:
        """capture_result 上行（Consumer 调用）：按标记校验 → 直写落库 → 翻转 completed。

        校验三重：来源 Agent 必须等于登记 Agent；complete 必须在途（completing）且
        request_seq 匹配本次下行；终态后迟到结果直接丢弃。storage_state 零暂存——
        校验过即调 _upsert_profile 直写 AuthProfile（DB 跨进程天然可见），体积护栏
        （>1MB）落在写库前，标记只回传 result_profile_id。红线不变：storage_state
        不落日志、不写 Redis、内存即清。
        """
        capture_id = self._decode_capture_session(session_id)
        if capture_id is None:
            return False
        marker = agent_channel.read_capture_state(capture_id)
        if marker is None:
            # 无登记标记不认领（解码范围内的陌生会话交后续分流）
            return False
        if marker.get('agent_id') != agent.id or marker.get('project_id') != agent.project_id:
            logger.warning(f'丢弃非归属 Agent 的捕获结果: capture={capture_id}, agent={agent.id}')
            return True
        if marker.get('status') in ('completed', 'cancelled', 'timeout', 'failed'):
            return True  # 终态后迟到结果：丢弃，内存即弃
        if not marker.get('completing'):
            logger.warning(f'丢弃非在途的捕获结果（complete 未下发）: capture={capture_id}')
            return True
        expected_seq = marker.get('complete_seq')
        if expected_seq is not None and payload.get('request_seq') != expected_seq:
            logger.warning(f'丢弃 request_seq 不匹配的捕获结果: capture={capture_id}, '
                           f'expected={expected_seq}, got={payload.get("request_seq")}')
            return True
        if not payload.get('ok'):
            agent_channel.update_capture_state(
                capture_id, status='failed',
                error=f"Agent 导出登录态失败: {payload.get('error') or '未知原因'}")
            return True
        storage_state = payload.get('storage_state')
        try:
            if not isinstance(storage_state, dict):
                raise RuntimeError('Agent 回传的登录态数据格式无效')
            oversized = len(json.dumps(storage_state, ensure_ascii=False)
                            .encode('utf-8')) > CAPTURE_STORAGE_STATE_MAX_BYTES
            if oversized:
                raise RuntimeError('登录态数据异常过大，已拒绝入库')
            project = Project.objects.filter(id=marker.get('project_id')).first()
            if project is None:
                raise RuntimeError('项目不存在或已删除')
            profile = _upsert_profile(project, marker.get('host'), marker.get('name'),
                                      storage_state)
        except Exception as e:  # noqa: BLE001
            agent_channel.update_capture_state(capture_id, status='failed', error=str(e))
            return True
        finally:
            # 红线：storage_state 入库/拒绝后内存即清
            storage_state = None
            payload.pop('storage_state', None)
        agent_channel.update_capture_state(
            capture_id, status='completed', completing=False, result_profile_id=profile.id)
        logger.info(f'Agent 捕获结果已直写落库: capture={capture_id}, profile={profile.id}')
        return True

    def on_session_closed(self, agent, session_id, reason) -> bool:
        """会话断事件（Consumer 调用）：按标记认领；进行中断开=failed（complete 在途同口径）。"""
        capture_id = self._decode_capture_session(session_id)
        if capture_id is None:
            return False
        marker = agent_channel.read_capture_state(capture_id)
        if marker is None:
            # 无登记标记不认领（映射释放由收口路径负责）
            return False
        if marker.get('status') in ('completed', 'cancelled', 'timeout', 'failed'):
            # 正常收口（complete/cancel/timeout 后 Agent 回 session_closed）：幂等清理
            agent_channel.release_session_map(agent.id, session_id)
            agent_channel.clear_dispatch_pending(session_id)
            return True
        error = (f'Agent 会话已断开（{reason or "unknown"}）' if marker.get('completing')
                 else 'Agent 会话已断开，请重试')
        agent_channel.update_capture_state(capture_id, status='failed', error=error)
        agent_channel.release_session_map(agent.id, session_id)
        agent_channel.clear_dispatch_pending(session_id)
        entry = self._agent_capture_entry(session_id)
        if entry is not None:
            entry['state']['status'] = 'failed'
            entry['state']['error'] = error
        logger.warning(f'Agent 捕获会话中断: capture={capture_id}, agent={agent.id}, '
                       f'reason={reason}')
        return True

    def on_agent_refusal(self, agent, session_id, message) -> bool:
        """agent_busy/session_error 分流（Consumer 调用）：下发即失败 → failed 并唤醒发起方。"""
        capture_id = self._decode_capture_session(session_id)
        if capture_id is None:
            return False
        marker = agent_channel.read_capture_state(capture_id)
        if marker is None:
            # 无登记标记不认领（解码范围内的陌生会话交后续分流）
            return False
        error = f'Agent 无法启动捕获会话: {message or "未知原因"}'
        agent_channel.update_capture_state(capture_id, status='failed', error=error)
        agent_channel.release_session_map(agent.id, session_id)
        agent_channel.clear_dispatch_pending(session_id)
        entry = self._agent_capture_entry(session_id)
        if entry is not None:
            entry['state']['status'] = 'failed'
            entry['state']['error'] = error
        logger.warning(f'Agent 拒绝捕获会话: capture={capture_id}, agent={agent.id}')
        return True

    def on_agent_offline(self, agent) -> int:
        """Agent 心跳超时离线（离线扫描调用）：进行中的捕获置 failed（可重试），返回收口数。

        本地条目（本进程发起的会话）与 Redis 标记扫描（分进程部署的跨进程真相）
        双通道收口，按 capture_id 去重；任一侧进程跑到扫描都能收口。
        """
        error = 'Agent 离线，捕获会话已终止'
        with self._lock:
            capture_ids = {cid for cid, e in self._captures.items()
                           if e.get('agent') is not None and e['agent'].id == agent.id
                           and e['state']['status'] in ('starting', 'waiting_login')}
        for marker in agent_channel.scan_capture_states():
            if marker.get('agent_id') == agent.id \
                    and marker.get('status') in ('starting', 'waiting_login'):
                capture_ids.add(marker['id'])
        for capture_id in capture_ids:
            agent_channel.update_capture_state(capture_id, status='failed', error=error)
            entry = self.get_capture(capture_id)
            if entry is not None:
                state = entry['state']
                state['status'] = 'failed'
                state['error'] = error
            session_id = self.capture_session_id(capture_id)
            agent_channel.release_session_map(agent.id, session_id)
            agent_channel.clear_dispatch_pending(session_id)
            logger.warning(f'Agent 离线收口捕获会话: capture={capture_id}, agent={agent.id}')
        return len(capture_ids)

    def _agent_capture_manager(self, capture_id, project, entry):
        """Agent 捕获管理线程：镜像 Redis 标记 → 本地状态；命令泵（complete/cancel）+ 服务端单时钟超时。

        P1：asgi 侧的认领/落库翻转都落在标记上，本地 entry 只作 A2 轮询视图与
        命令泵载体；标记丢失（TTL 过期/异常）按失败收口。
        """
        state = entry['state']
        agent = entry['agent']
        session_id = entry['agent_session_id']
        last_touch = time.monotonic()
        try:
            while self.get_capture(capture_id) is not None:
                marker = agent_channel.read_capture_state(capture_id)
                if marker is None:
                    logger.warning(f'Agent 捕获会话 {capture_id} 状态标记丢失，按失败收口')
                    state['status'] = 'failed'
                    state['error'] = '捕获会话状态标记丢失（Redis）'
                    break
                mstatus = marker.get('status')
                if mstatus and mstatus != state['status']:
                    state['status'] = mstatus
                    if marker.get('error'):
                        state['error'] = marker['error']
                    state['last_activity'] = time.monotonic()
                if state['status'] in ('completed', 'cancelled', 'timeout', 'failed'):
                    break
                if time.monotonic() - last_touch > 30:
                    agent_channel.write_capture_state(capture_id, marker)  # 续 TTL 防会话期内过期
                    last_touch = time.monotonic()
                # 超时收口（服务端单时钟权威）：下发 cancel 后按 timeout 终态
                if time.monotonic() - state['last_activity'] > CAPTURE_WAIT_SECONDS:
                    logger.info(f'Agent 捕获会话 {capture_id} 等待超时，自动取消')
                    try:
                        agent_service.send_capture_command(agent, session_id, 'cancel')
                    except Exception as e:  # noqa: BLE001 尽力下发
                        logger.warning(f'捕获 {capture_id} 超时取消下发失败: {e}')
                    state['status'] = 'timeout'
                    agent_channel.update_capture_state(capture_id, status='timeout')
                    break
                cmd = self._pop_cmd(entry)
                if cmd is None:
                    time.sleep(0.3)
                    continue
                if cmd['action'] == 'complete':
                    cmd['result'] = self._agent_complete_capture(
                        capture_id, project, entry, agent, session_id)
                    cmd['event'].set()
                    break
                if cmd['action'] == 'cancel':
                    try:
                        agent_service.send_capture_command(agent, session_id, 'cancel')
                    except Exception as e:  # noqa: BLE001 尽力下发，本地仍按取消收口
                        logger.warning(f'捕获 {capture_id} 取消下发失败: {e}')
                    state['status'] = 'cancelled'
                    agent_channel.update_capture_state(capture_id, status='cancelled')
                    cmd['result'] = {'cancelled': True}
                    cmd['event'].set()
                    break
        except Exception as e:
            logger.error(f'Agent 捕获会话 {capture_id} 管理线程异常: {e}')
            state['status'] = 'failed'
            agent_channel.update_capture_state(capture_id, status='failed', error=str(e))
        finally:
            with entry['queue_lock']:
                pending, entry['cmd_queue'] = entry['cmd_queue'], []
            for c in pending:
                c['result'] = RuntimeError(f'捕获会话已结束（{state["status"]}）')
                c['event'].set()
            self._release_agent_capture(entry)
            self._teardown_capture(capture_id, mark=state['status'])
            logger.info(f'Agent 捕获会话 {capture_id} 管理线程已退出（{state["status"]}）')

    def _agent_complete_capture(self, capture_id, project, entry, agent, session_id):
        """complete 命令：下行 capture_command（标记登记在途）→ 轮询标记等 asgi 直写落库。

        asgi 侧收 capture_result 后直写 AuthProfile 并翻转标记 completed（回传
        result_profile_id）；此处按标记收口：completed=读库返回 profile，failed=
        错误透传，35s 无翻转=超时失败（45s API 上限口径不变，Agent 侧先收口）。
        """
        state = entry['state']
        try:
            complete_seq = agent_service.send_capture_command(agent, session_id, 'complete')
        except Exception as e:  # noqa: BLE001
            state['status'] = 'failed'
            agent_channel.update_capture_state(
                capture_id, status='failed', error=f'捕获完成指令下发失败: {e}')
            return RuntimeError(f'捕获完成指令下发失败: {e}')
        agent_channel.update_capture_state(
            capture_id, completing=True, complete_seq=complete_seq)
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            marker = agent_channel.read_capture_state(capture_id)
            if marker is None:
                state['status'] = 'failed'
                return RuntimeError('捕获会话状态标记丢失（Redis）')
            mstatus = marker.get('status')
            if mstatus == 'completed':
                state['status'] = 'completed'
                state['profile_id'] = marker.get('result_profile_id')
                profile = AuthProfile.objects.filter(id=state['profile_id']).first()
                if profile is None:
                    state['status'] = 'failed'
                    agent_channel.update_capture_state(
                        capture_id, status='failed', error='登录态入库记录缺失')
                    return RuntimeError('登录态入库记录缺失')
                return {'profile': profile}
            if mstatus in ('failed', 'cancelled', 'timeout'):
                state['status'] = 'failed'
                error = marker.get('error') or 'Agent 导出登录态失败'
                state['error'] = error
                return RuntimeError(error)
            time.sleep(0.3)
        state['status'] = 'failed'
        agent_channel.update_capture_state(
            capture_id, status='failed', error='Agent 导出登录态无响应（已超时）')
        return RuntimeError('Agent 导出登录态无响应（已超时）')


    def get_capture(self, capture_id: int):
        with self._lock:
            return self._captures.get(capture_id)

    def _capture_command(self, capture_id: int, action: str, timeout: float = 15) -> dict:
        entry = self.get_capture(capture_id)
        if not entry:
            raise RuntimeError('捕获会话不存在或已结束')
        cmd = {'action': action, 'event': threading.Event(), 'result': None}
        with entry['queue_lock']:
            entry['cmd_queue'].append(cmd)
        entry['state']['last_activity'] = time.monotonic()
        if not cmd['event'].wait(timeout=timeout):
            raise RuntimeError('捕获会话无响应')
        if isinstance(cmd['result'], Exception):
            raise cmd['result']
        return cmd['result']

    def complete_capture(self, capture_id: int) -> AuthProfile:
        """「完成并导出」：worker 线程内导出 storage_state → 覆盖入库 → 关浏览器。"""
        entry = self.get_capture(capture_id)
        if not entry:
            raise RuntimeError('捕获会话不存在或已结束（浏览器可能已被关闭/超时回收）')
        status = entry['state']['status']
        if entry.get('agent') is not None:
            marker = agent_channel.read_capture_state(capture_id)
            if marker is None:
                raise RuntimeError('捕获会话状态标记丢失（Redis）')
            status = marker.get('status')
        if status != 'waiting_login':
            raise RuntimeError(f'捕获会话未就绪或已结束（{status}），无法导出')
        # 45s > 管理线程等 Agent 结果的 35s：保证口径一致——Agent 侧超时先由管理线程
        # 收口为 failed 并唤醒命令，API 不会先于管理线程报「无响应」而后端又入库成功
        r = self._capture_command(capture_id, 'complete', timeout=45)
        return r['profile']

    def cancel_capture(self, capture_id: int) -> bool:
        entry = self.get_capture(capture_id)
        if not entry:
            return True  # 幂等 no-op
        try:
            self._capture_command(capture_id, 'cancel', timeout=10)
        except Exception as e:
            logger.warning(f'捕获 {capture_id} 取消命令异常（直接清理）: {e}')
        self._teardown_capture(capture_id, mark='cancelled')
        return True

    def _teardown_capture(self, capture_id: int, mark: str = None):
        with self._lock:
            entry = self._captures.get(capture_id)
            if not entry:
                return
            if mark:
                entry['state']['status'] = mark
            else:
                self._captures.pop(capture_id, None)

    def _capture_worker(self, capture_id, project, state, entry, ready, result):
        """捕获 worker：干净 headed 浏览器（不注入 recorder.js）→ 等完成/取消/超时。"""
        playwright = None
        browser = None
        try:
            playwright = sync_playwright().start()
            browser = playwright.chromium.launch(
                headless=False,
                args=['--start-maximized', '--window-size=1280,720',
                      f'--uitest-auth-capture={capture_id}'],
            )
            # 干净 context：管理员手工登录的会话凭证来源（US-ENV-01 有效值同样适用）
            context = browser.new_context(
                # US-ENV-02：捕获通道无 RecordSession 上下文（仅项目级），
                # 回退口径=录制端默认 1280x720（与 effective_viewport(None) 一致）
                viewport=dict(DEFAULT_RECORD_VIEWPORT),
                ignore_https_errors=effective_ignore_https_errors_for_project(project),
            )
            page = context.new_page()
            try:
                page.goto(state['host'], wait_until='domcontentloaded', timeout=20000)
            except Exception as e:
                result['error'] = f'目标环境不可达或导航超时（{state["host"]}）: {e}'
                ready.set()
                return
            state['status'] = 'waiting_login'
            state['page_url'] = page.url
            result['ok'] = True
            ready.set()
            logger.info(f'捕获会话 {capture_id} 等待手工登录: host={state["host"]}')

            while True:
                # 超时自取消（CAPTURE_WAIT_SECONDS 未点完成）
                if time.monotonic() - state['last_activity'] > CAPTURE_WAIT_SECONDS:
                    logger.info(f'捕获会话 {capture_id} 等待超时，自动取消')
                    state['status'] = 'timeout'
                    break
                cmd = self._pop_cmd(entry)
                if cmd is None:
                    time.sleep(0.3)
                    continue
                if cmd['action'] == 'complete':
                    try:
                        storage_state = context.storage_state()
                        profile = _upsert_profile(project, state['host'], state['name'], storage_state)
                        state['status'] = 'completed'
                        cmd['result'] = {'profile': profile}
                    except Exception as e:  # noqa: BLE001
                        logger.error(f'捕获 {capture_id} 导出失败: {e}')
                        cmd['result'] = e
                    finally:
                        cmd['event'].set()
                    break
                if cmd['action'] == 'cancel':
                    state['status'] = 'cancelled'
                    cmd['result'] = {'cancelled': True}
                    cmd['event'].set()
                    break
        except Exception as e:
            logger.error(f'捕获会话 {capture_id} worker 异常: {e}')
            if not ready.is_set():
                result['error'] = f'捕获浏览器启动失败: {e}'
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
                c['result'] = RuntimeError(f'捕获会话已结束（{state["status"]}）')
                c['event'].set()
            self._teardown_capture(capture_id, mark=state['status'])
            logger.info(f'捕获会话 {capture_id} worker 已退出（{state["status"]}）')

    @staticmethod
    def _pop_cmd(entry):
        with entry['queue_lock']:
            return entry['cmd_queue'].pop(0) if entry['cmd_queue'] else None

    # ---------- 重放提取族（备选路径） ----------

    def get_extraction(self, extraction_id: int):
        with self._lock:
            return self._extractions.get(extraction_id)

    def has_running_extraction(self, session_id: int = None) -> bool:
        """是否已有进行中的提取任务（可按来源会话收窄）；僵死超时任务先复位再判定。"""
        with self._lock:
            now = time.monotonic()
            for e in self._extractions.values():
                s = e['state']
                if s.get('status') == 'running' and \
                        now - s.get('started_at', now) > EXTRACTION_TIMEOUT_SECONDS + 60:
                    s['status'] = 'timeout'
                    s['error'] = '提取任务超时僵死，已自动复位'
                    logger.warning(f'提取任务超时僵死自动复位: session={s.get("session_id")}, name={s.get("name")}')
            return any(
                e['state'].get('status') == 'running' and
                (session_id is None or e['state'].get('session_id') == session_id)
                for e in self._extractions.values())

    def start_extraction(self, session: RecordSession, name: str, password: str = None) -> int:
        """停录后重放提取（BR-3）：独立线程重放登录步骤 → 导出 storage_state 入库。

        secrets 双来源：优先绑定用例 secrets；缺则一次性 password（即用即弃，BR-6）。
        """
        if session.status not in ('stopped', 'generated'):
            raise RuntimeError('仅已停止的会话可提取登录态（请先停止录制）')
        secrets = {}
        if session.bound_case and session.bound_case.secrets:
            secrets = dict(session.bound_case.secrets)
        elif password:
            secrets = {'登录密码': password}  # 即用即弃（不落库不回显）
        if not secrets:
            raise RuntimeError('该会话无可用密码（绑定用例无 secrets）——请提供一次性密码')

        steps = list(session.steps.all().order_by('seq'))
        if not steps:
            raise RuntimeError('会话无步骤，无法重放提取')

        with self._lock:
            extraction_id = next(self._ids)
            entry = {
                'state': {'status': 'running', 'created_at': timezone.now().isoformat(),
                          'started_at': time.monotonic(),
                          'session_id': session.id, 'name': name, 'error': '',
                          'profile_id': None},
            }
            self._extractions[extraction_id] = entry

        worker = threading.Thread(
            target=self._extraction_worker,
            args=(extraction_id, session, steps, name, secrets),
            daemon=True, name=f'auth-extract-{extraction_id}')
        entry['thread'] = worker
        worker.start()
        return extraction_id

    @staticmethod
    def _wait_authenticated_page(page, timeout_ms=15000, stable_hits=2):
        """离开登录页并稳定后才允许导出，避免登录响应未回时捕获空登录态。"""
        from client_runtime.public.tools import _looks_like_login_page
        deadline = time.monotonic() + timeout_ms / 1000
        hits = 0
        while True:
            if not _looks_like_login_page(page):
                hits += 1
                if hits >= stable_hits:
                    return
            else:
                hits = 0
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    '登录后仍停留在登录页，未捕获到有效登录态；'
                    '请检查账号密码，或在登录会话末尾补充登录完成等待步骤')
            page.wait_for_timeout(500)

    def _extraction_worker(self, extraction_id, session, steps, name, secrets):
        """重放线程：headless 新 context → 逐步 execute_step → 导出 storage_state 入库。"""
        entry = self._extractions[extraction_id]
        state = entry['state']
        playwright = None
        browser = None
        deadline = time.monotonic() + EXTRACTION_TIMEOUT_SECONDS
        try:
            playwright = sync_playwright().start()
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(
                # US-ENV-02：重放提取/一键刷新统一读会话有效 viewport（刷新通道经
                # profile.source_session 传入；source_session 为空时视图层已拦截，
                # 此处 effective_viewport 对 None 仍兜底回退录制端默认 1280x720）
                viewport=effective_viewport(session),
                ignore_https_errors=effective_ignore_https_errors_for_record_session(session),
            )
            page = context.new_page()
            ctx = StepContext(page, secrets=secrets)
            for step in steps:
                if time.monotonic() > deadline:
                    raise RuntimeError('重放超时（登录步骤执行过慢或页面无响应）')
                try:
                    execute_step(ctx.page, step, ctx)
                except Exception as e:
                    raise RuntimeError(f'步骤 {step.seq}（{step.action}）重放失败: {e}')
                # switch_tab 后 page 在 ctx.page 上更新；给 SPA 登录请求留出完成时间，
                # 避免点击登录后立即 open 新页面而取消尚未完成的认证请求
                if ctx.page is not page:
                    page = ctx.page
                ctx.page.wait_for_timeout(500)
            self._wait_authenticated_page(ctx.page)
            storage_state = context.storage_state()
            profile = _upsert_profile(session.project, session.host, name, storage_state)
            # US-AUTH-02 BR-5：记录来源登录会话——供「一键重放刷新」复用（手工捕获为空）
            if profile.source_session_id != session.id:
                profile.source_session_id = session.id
                profile.save(update_fields=['source_session'])
            state['status'] = 'success'
            state['profile_id'] = profile.id
            logger.info(f'重放提取成功: extraction={extraction_id}, profile={profile.id}')
        except Exception as e:  # noqa: BLE001
            logger.error(f'重放提取失败: extraction={extraction_id}, error={e}')
            state['status'] = 'failed'
            state['error'] = str(e)
        finally:
            secrets.clear()  # BR-6：即用即弃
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


def effective_ignore_https_errors_for_project(project) -> bool:
    """项目级 HTTPS 放行（捕获路径：无 RecordSession，直接读项目默认，US-ENV-01 同族）。"""
    return bool(project.ignore_https_errors)


def effective_ignore_https_errors_for_record_session(session) -> bool:
    return effective_ignore_https_errors(session)
