"""WS 通道（US-AGENT-03）：Agent 双向指令通道 + 前端只读广播通道。

协议契约（拍板 #36 / flow-spec 冻结）：信封 ``{type, seq, ts, payload}``；
Agent 首条消息认证，失败关闭 4401；前端内部通道走 session cookie，未登录/非项目成员
关闭 4403；session_step 的载荷以 US-AGENT-02 客户端事实标准为准
（``{session_id, step: {...}}``，非 flow-spec 的扁平字段）。
"""
import asyncio
import json
import logging
import time
from collections import OrderedDict
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings

from apps.ui_auto.models import RecordSession
from apps.ui_auto.services import (
    agent_channel, agent_service, batch_pick_service, file_service, prep_protocol,
    record_operation_service,
)

logger = logging.getLogger(__name__)

AUTH_FAILED_CLOSE = 4401
FORBIDDEN_CLOSE = 4403
PROTOCOL_CLOSE = 4400
SUPERSEDED_CLOSE = 4009  # 同一 Agent 在别处重新连接，旧连接被顶下线（令牌仍有效）
AUTH_TIMEOUT_SECONDS = 10
STEP_BUFFER_LIMIT = 100  # L-1：session_step 先于 session_ready 的每会话缓冲上限
REQUEST_SEQ_CACHE_LIMIT = 1000  # 冻结契约：每连接 request_seq 去重缓存上限（LRU）


def _repick_service():
    """#100：repick 模块级单例（延迟导入避免启动期循环依赖）。"""
    from apps.ui_auto.repick_views import repick_service
    return repick_service


def _capture_service():
    """#100：捕获模块级单例（延迟导入避免启动期循环依赖）。"""
    from apps.ui_auto.auth_views import auth_service
    return auth_service


def _now_ms() -> int:
    return int(time.time() * 1000)


def _envelope(message_type, seq, payload) -> dict:
    return {'type': message_type, 'seq': seq, 'ts': _now_ms(), 'payload': payload or {}}


async def _send_envelope(consumer, envelope) -> None:
    """发送 WS 信封（Channels 4 无 send_json 便捷方法，统一走 send text_data）。"""
    await consumer.send(text_data=json.dumps(envelope, ensure_ascii=False))


async def _send_protocol_error(consumer, rejected, payload=None) -> None:
    """协议拒绝回执（脱敏）：只回 code/category/message 与消息内已校验的 id。"""
    payload = payload if isinstance(payload, dict) else {}
    attempt_id = payload.get('attempt_id')
    await _send_envelope(consumer, _envelope(
        'protocol_error', consumer._next_seq(),
        rejected.as_payload(session_id=_payload_session_id(payload),
                            attempt_id=attempt_id if isinstance(attempt_id, str) else None)))


def _int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _payload_session_id(payload):
    return _int_or_none(payload.get('session_id'))


class AgentConsumer(AsyncWebsocketConsumer):
    """``/ws/agent/{agent_id}/``：认证 → 心跳 → 指令下发 → 步骤/结果回传。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.agent = None
        self.agent_id = None
        self._out_seq = 0
        self._request_cache = OrderedDict()
        self._auth_task = None
        self._ready_sessions = set()
        self._step_buffers = {}

    # ---- 生命周期 ----

    async def connect(self):
        self.agent_id = _int_or_none(self.scope['url_route']['kwargs'].get('agent_id'))
        if self.agent_id is None:
            await self.close(code=AUTH_FAILED_CLOSE)
            return
        # 认证前不在 agent.{id} 组内，下行指令不会到达本连接；API-7 抢发竞态由
        # DB status 拦截 + 派发看门狗兜底，无需在连接侧缓冲指令。
        await self.accept()
        self._auth_task = asyncio.create_task(self._auth_timeout())

    async def _auth_timeout(self):
        try:
            await asyncio.sleep(AUTH_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            return
        if self.agent is None:
            logger.info(f'Agent WS 认证超时关闭: agent={self.agent_id}')
            await self.close(code=AUTH_FAILED_CLOSE)

    async def disconnect(self, code):
        if self._auth_task is not None:
            self._auth_task.cancel()
            self._auth_task = None
        if self.agent is not None:
            await self.channel_layer.group_discard(
                agent_channel.agent_group(self.agent_id), self.channel_name)
        self._ready_sessions.clear()
        self._step_buffers.clear()

    async def receive(self, text_data=None, bytes_data=None):
        if text_data is None:
            await self.close(code=PROTOCOL_CLOSE)
            return
        try:
            message = json.loads(text_data)
        except (TypeError, ValueError):
            await self.close(code=PROTOCOL_CLOSE)
            return
        if not isinstance(message, dict) or not isinstance(message.get('type'), str):
            await self.close(code=PROTOCOL_CLOSE)
            return
        if self.agent is None:
            await self._handle_auth(message)
            return
        await self._handle_message(message)

    # ---- 认证 ----

    async def _handle_auth(self, message):
        if message.get('type') != 'auth':
            logger.info(f'Agent WS 首条消息非 auth，关闭: agent={self.agent_id}')
            await self.close(code=AUTH_FAILED_CLOSE)
            return
        payload = message.get('payload') if isinstance(message.get('payload'), dict) else {}
        if _int_or_none(payload.get('agent_id')) != self.agent_id:
            await self.close(code=AUTH_FAILED_CLOSE)
            return
        agent = await database_sync_to_async(agent_service.verify_agent_token)(payload.get('token'))
        if agent is None or agent.id != self.agent_id:
            logger.info(f'Agent WS 令牌校验失败，关闭 4401: agent={self.agent_id}')
            await self.close(code=AUTH_FAILED_CLOSE)
            return

        self.agent = agent
        if self._auth_task is not None:
            self._auth_task.cancel()
            self._auth_task = None
        # 单进程在线：必须先顶掉旧连接再入组，否则本连接也会收到 close 指令
        await agent_channel.aclose_agent(self.agent_id, code=SUPERSEDED_CLOSE)
        await self.channel_layer.group_add(
            agent_channel.agent_group(self.agent_id), self.channel_name)
        agent = await database_sync_to_async(agent_service.mark_agent_online)(
            agent, notify=False)
        await agent_channel.abroadcast(
            agent_channel.agents_group(agent.project_id), 'agent_status',
            agent_service.agent_status_payload(agent))
        await _send_envelope(self, _envelope('auth_ok', self._next_seq(), {
            'agent_id': agent.id,
            'status': agent.status,
            'heartbeat_interval': getattr(settings, 'AGENT_HEARTBEAT_INTERVAL', 30),
        }))
        logger.info(f'Agent WS 已认证: agent={agent.id}, project={agent.project_id}')

    # ---- 上行消息 ----

    async def _handle_message(self, message):
        message_type = message.get('type')
        payload = message.get('payload') if isinstance(message.get('payload'), dict) else {}
        if message_type == 'heartbeat':
            await self._on_heartbeat(payload)
        elif message_type == 'session_ready':
            await self._on_session_ready(payload, message)
        elif message_type == 'session_step':
            await self._on_session_step(payload)
        elif message_type == 'action_result':
            await self._on_action_result(payload, message)
        elif message_type == 'step_highlight':
            await self._on_step_highlight(payload)
        elif message_type == 'pick_result':
            await self._on_pick_result(payload, message)
        elif message_type == 'capture_result':
            await self._on_capture_result(payload, message)
        elif message_type in ('session_closed', 'browser_crashed'):
            await self._on_session_closed(payload, message, message_type)
        elif message_type in ('agent_busy', 'session_error'):
            await self._on_agent_refusal(payload, message, message_type)
        elif message_type == 'session_state':
            await self._on_session_state(payload)
        elif message_type in ('auth_ok', 'heartbeat_ack'):
            logger.debug(f'忽略 Agent 回显消息: {message_type}')
        elif message_type in prep_protocol.PREP_MESSAGE_TYPES:
            await self._on_prep_message(message_type, payload)
        elif message_type == 'protocol_error':
            # Agent 侧协议拒绝回执：只记录不回发（否则与服务端拒绝回执形成回环）
            logger.warning(f'Agent 回报协议错误: agent={self.agent_id}, '
                           f'code={payload.get("code")}')
        else:
            # 未识别上行不得被静默当成成功：回脱敏协议拒绝，不驱动任何浏览器动作
            logger.warning(f'未识别的 Agent WS 上行消息类型（回协议拒绝）: '
                           f'agent={self.agent_id}, type={message_type}')
            await _send_protocol_error(
                self, prep_protocol.unknown_message_error(), payload)

    async def _on_prep_message(self, message_type, payload):
        """WP3 前置上行消息：字段/身份/阶段由服务端校验，拒绝一律脱敏回执。"""
        handler = {
            'prep_started': agent_service.accept_prep_started,
            'prep_progress': agent_service.accept_prep_progress,
            'prep_result': agent_service.accept_prep_result,
            'prep_ack': agent_service.accept_prep_ack,
        }[message_type]
        try:
            result = await database_sync_to_async(handler)(self.agent, payload)
        except prep_protocol.PrepProtocolRejected as e:
            logger.warning(f'前置上行消息被拒绝: agent={self.agent_id}, '
                           f'type={message_type}, code={e.code}')
            await _send_protocol_error(self, e, payload)
            return
        if message_type == 'prep_result':
            if result.get('arm'):
                await self._send_arm(result['arm'])
            if result.get('stop'):
                await self._send_stop(result['stop'])
        logger.info(f'前置上行消息已处理: agent={self.agent_id}, type={message_type}, '
                    f'session={result.get("session_id")}, attempt={result.get("attempt_id")}, '
                    f'action={result.get("action", "ok")}')

    async def _send_arm(self, payload):
        """下行 arm_recorder（仅在当前成功、安全、截止前 attempt 由服务层放行后调用）。"""
        try:
            await agent_channel.asend_command(self.agent.id, 'arm_recorder', payload)
        except agent_channel.ChannelUnavailable as e:
            # 通道失败：回滚为「待 arm」，可由重连对账或重复结果补发，不直接 recording
            await database_sync_to_async(agent_service.revert_arm)(
                payload.get('session_id'), payload.get('attempt_id'))
            logger.warning(f'arm_recorder 下发失败，已回滚为待 arm: '
                           f'session={payload.get("session_id")}, error={e}')
            return
        logger.info(f'arm_recorder 已下发: session={payload.get("session_id")}, '
                    f'attempt={payload.get("attempt_id")}')

    async def _send_stop(self, payload):
        """下行 stop_session（失败/取消清理）：通道不可用时由截止扫描收口。"""
        try:
            await agent_channel.asend_command(self.agent.id, 'stop_session', payload)
        except agent_channel.ChannelUnavailable as e:
            logger.warning(f'stop_session 下发失败（交由截止扫描收口）: '
                           f'session={payload.get("session_id")}, error={e}')

    async def _on_session_state(self, payload):
        """断线重连后的会话状态播报：普通会话视为 ready；前置会话只对账不重跑。"""
        session_id = _payload_session_id(payload)
        if session_id is None:
            # D2：新进程/无现场声明（session_id 为空）——对账本 Agent 遗留的旧会话，
            # 有现场走下面的 ready 路径，无现场按 browser_lost/lost 明确收口
            closed = await database_sync_to_async(
                agent_service.reconcile_idle_agent_sessions)(self.agent)
            if closed:
                logger.warning(f'Agent 空现场对账收口旧会话: agent={self.agent_id}, '
                               f'sessions={closed}')
            return
        if not payload.get('active'):
            return
        # 批量拾取会话：断线重连补登同样按 ready 处理（清派发标记，继续逐项下发）
        if await database_sync_to_async(batch_pick_service.on_session_ready)(
                self.agent, session_id):
            return
        # #100：repick/捕获的 Agent 人工会话同口径补登
        if await database_sync_to_async(_repick_service().on_session_ready)(
                self.agent, session_id):
            return
        if await database_sync_to_async(_capture_service().on_session_ready)(
                self.agent, session_id):
            return
        try:
            result = await database_sync_to_async(
                agent_service.reconcile_agent_session_state)(self.agent, payload)
        except prep_protocol.PrepProtocolRejected as e:
            logger.warning(f'前置对账被拒绝: agent={self.agent_id}, '
                           f'session={session_id}, code={e.code}')
            await _send_protocol_error(self, e, payload)
            return
        if result is None:
            return
        if result.get('arm'):
            await self._send_arm(result['arm'])
        if result.get('stop'):
            await self._send_stop(result['stop'])
        if not result.get('ready'):
            return
        self._ready_sessions.add(session_id)
        await self._flush_step_buffer(session_id)

    async def _on_heartbeat(self, payload):
        busy = bool(payload.get('busy'))
        status_changed = await database_sync_to_async(agent_service.touch_agent_heartbeat)(
            self.agent, busy=busy)
        if status_changed:
            await agent_channel.abroadcast(
                agent_channel.agents_group(self.agent.project_id), 'agent_status',
                agent_service.agent_status_payload(self.agent))
        # L-2：心跳顺带续期会话映射（只 EXPIRE 已存在的键，不重建映射）
        session_id = _payload_session_id(payload)
        if session_id is not None:
            await database_sync_to_async(agent_channel.touch_session_map)(
                self.agent.id, session_id)
        # L-3：每次心跳回 ack，客户端连续 2 次未收到即判定假死重连
        await _send_envelope(self, _envelope(
            'heartbeat_ack', self._next_seq(), {'server_time': _now_ms()}))

    async def _on_session_ready(self, payload, message):
        session_id = _payload_session_id(payload)
        if session_id is None:
            return
        # 带前置的 ready 必须先过 attempt 门禁（该分支按 attempt+阶段幂等，且不占用
        # request_seq 去重缓存：被拒后允许用同一 seq 重发，重发成功仍能补登/放缓冲）
        if (payload.get('attempt_id') is not None
                or await database_sync_to_async(agent_service.has_live_prep_attempt)(
                    self.agent, session_id)):
            await self._on_prep_session_ready(payload)
            return
        if self._dedupe_request(payload, message):
            return
        # 批量拾取会话不落 RecordSession：pick 侧清派发标记后直接返回
        if await database_sync_to_async(batch_pick_service.on_session_ready)(
                self.agent, session_id):
            return
        # #100：repick/捕获的 Agent 人工会话（各自独立负数命名空间）
        if await database_sync_to_async(_repick_service().on_session_ready)(
                self.agent, session_id):
            return
        if await database_sync_to_async(_capture_service().on_session_ready)(
                self.agent, session_id):
            return
        session = await database_sync_to_async(agent_service.mark_session_ready)(
            self.agent, session_id, notify=False)
        if session is None:
            logger.warning(f'session_ready 会话不归属本 Agent: agent={self.agent.id}, '
                           f'session={session_id}')
            return
        self._ready_sessions.add(session_id)
        await agent_channel.abroadcast(
            agent_channel.agents_group(self.agent.project_id), 'agent_status',
            agent_service.agent_status_payload(self.agent))
        await agent_channel.abroadcast(
            agent_channel.record_group(session_id), 'session_ready',
            {'session_id': session_id, 'request_seq': payload.get('request_seq')})
        await self._flush_step_buffer(session_id)

    async def _on_prep_session_ready(self, payload):
        """前置会话的 ready：attempt 匹配 + 截止前条件写进入 recording 后释放缓冲。"""
        session_id = _payload_session_id(payload)
        try:
            result = await database_sync_to_async(
                agent_service.accept_prep_session_ready)(self.agent, payload)
        except prep_protocol.PrepProtocolRejected as e:
            logger.warning(f'前置会话 ready 被拒绝: agent={self.agent_id}, '
                           f'session={session_id}, code={e.code}')
            await _send_protocol_error(self, e, payload)
            return
        if not result.get('accepted'):
            # 重复 ready：不重复广播，但要补登 ready 并释放缓冲（否则重发前缓冲的
            # 主用例步骤会一直压在连接内存里直到溢出）
            self._ready_sessions.add(session_id)
            await self._flush_step_buffer(session_id)
            logger.info(f'前置会话 ready 已接受过（幂等补登）: agent={self.agent_id}, '
                        f'session={session_id}, attempt={result.get("attempt_id")}')
            return
        self._ready_sessions.add(session_id)
        await agent_channel.abroadcast(
            agent_channel.agents_group(self.agent.project_id), 'agent_status',
            agent_service.agent_status_payload(self.agent))
        await agent_channel.abroadcast(
            agent_channel.record_group(session_id), 'session_ready',
            {'session_id': session_id, 'request_seq': payload.get('request_seq'),
             'attempt_id': result.get('attempt_id')})
        await self._flush_step_buffer(session_id)

    async def _on_session_step(self, payload):
        session_id = _payload_session_id(payload)
        if session_id is None:
            return
        # pick 会话不落步骤（session_id 负数命名空间，永不对应 RecordSession）
        if session_id < 0 and await database_sync_to_async(
                batch_pick_service.is_pick_session)(session_id):
            return
        step = payload.get('step')
        if not isinstance(step, dict):
            # 兼容 flow-spec 扁平载荷（客户端事实标准为嵌套 step）
            step = {k: v for k, v in payload.items() if k not in ('session_id', 'step')}
        if session_id not in self._ready_sessions:
            buffer = self._step_buffers.setdefault(session_id, [])
            buffer.append(step)
            if len(buffer) > STEP_BUFFER_LIMIT:
                await self._overflow(session_id)
            return
        await self._persist_and_broadcast(session_id, step)

    async def _overflow(self, session_id):
        logger.warning(f'session_step 缓冲溢出，关闭 Agent 连接: agent={self.agent.id}, '
                       f'session={session_id}')
        self._step_buffers.pop(session_id, None)
        await _send_envelope(self, _envelope('session_buffer_overflow', self._next_seq(), {
            'session_id': session_id, 'limit': STEP_BUFFER_LIMIT,
        }))
        await self.close(code=PROTOCOL_CLOSE)

    async def _persist_and_broadcast(self, session_id, step):
        result = await database_sync_to_async(agent_service.persist_agent_step)(
            self.agent, session_id, step)
        if result is None:
            return
        await agent_channel.abroadcast(
            agent_channel.record_group(session_id), 'session_step', result)

    async def _flush_step_buffer(self, session_id):
        pending = self._step_buffers.pop(session_id, [])
        for step in pending:
            await self._persist_and_broadcast(session_id, step)

    async def _on_action_result(self, payload, message):
        if self._dedupe_request(payload, message):
            return
        await database_sync_to_async(agent_service.touch_agent_heartbeat)(self.agent)
        session_id = _payload_session_id(payload)
        if session_id is None:
            return
        # 批量拾取会话：导航回执用于「失败跳过」（pick 会话不落 RecordSession）
        if await database_sync_to_async(batch_pick_service.on_action_result)(
                self.agent, session_id, payload):
            return
        owns_session = await database_sync_to_async(
            RecordSession.objects.filter(
                id=session_id, agent_id=self.agent.id,
                project_id=self.agent.project_id).exists)()
        if not owns_session:
            return
        # #96：upload/download 回执的 uploaded/artifact 落产物元数据；失败只记日志，
        # 不阻断 action_result 广播（报告渲染依赖广播，落库是增强信息）。
        if payload.get('uploaded') or isinstance(payload.get('artifact'), dict):
            try:
                session = await database_sync_to_async(
                    lambda: RecordSession.objects.filter(id=session_id).first())()
                if session is not None:
                    await database_sync_to_async(
                        file_service.record_action_artifacts)(session, payload)
            except Exception as e:  # noqa: BLE001 落库失败不影响回执广播
                logger.warning(f'action_result 产物元数据落库失败（忽略，继续广播）: '
                               f'session={session_id}, error={e}')
        await agent_channel.abroadcast(
            agent_channel.debug_group(session_id), 'action_result', payload)

    async def _on_step_highlight(self, payload):
        """调试高亮：只校验会话归属后转发 debug 组，不落库、不带截图。"""
        session_id = _payload_session_id(payload)
        if session_id is None:
            return
        owns_session = await database_sync_to_async(
            RecordSession.objects.filter(
                id=session_id, agent_id=self.agent.id,
                project_id=self.agent.project_id).exists)()
        if not owns_session:
            return
        await agent_channel.abroadcast(
            agent_channel.debug_group(session_id), 'step_highlight', {
                'session_id': session_id,
                'step_seq': payload.get('step_seq'),
                'status': payload.get('status'),
            })

    async def _on_pick_result(self, payload, message):
        """pick_result：批量拾取/单目标 repick 点选回传（不落 RecordSession）。"""
        session_id = _payload_session_id(payload)
        if session_id is None or self._dedupe_request(payload, message):
            return
        picked = payload.get('picked')
        if not isinstance(picked, dict):
            picked = {}
        # #100：repick 单目标拾取先行分流（scope=step/element），非本族再走批量拾取
        if await database_sync_to_async(_repick_service().on_pick_result)(
                self.agent, session_id, picked):
            return
        await database_sync_to_async(batch_pick_service.on_pick_result)(
            self.agent, session_id, picked)

    async def _on_capture_result(self, payload, message):
        """capture_result（#100）：Agent 登录态导出回传（storage_state 过通道即弃，不落日志）。"""
        session_id = _payload_session_id(payload)
        if session_id is None or self._dedupe_request(payload, message):
            return
        await database_sync_to_async(_capture_service().on_capture_result)(
            self.agent, session_id, payload)

    async def _on_session_closed(self, payload, message, event_type):
        session_id = _payload_session_id(payload)
        if session_id is None or self._dedupe_request(payload, message):
            return
        # 批量拾取会话：进行中项回 pending + 任务置 paused（可续跑），不查 RecordSession
        if await database_sync_to_async(batch_pick_service.on_session_closed)(
                self.agent, session_id, payload.get('reason') or event_type):
            self._ready_sessions.discard(session_id)
            self._step_buffers.pop(session_id, None)
            return
        # #100：repick/捕获的 Agent 人工会话各自收口（cancelled/failed + 互斥释放）
        reason = payload.get('reason') or event_type
        if await database_sync_to_async(_repick_service().on_session_closed)(
                self.agent, session_id, reason):
            return
        if await database_sync_to_async(_capture_service().on_session_closed)(
                self.agent, session_id, reason):
            return
        outcome = {}
        closed = await database_sync_to_async(agent_service.finish_agent_session)(
            self.agent, session_id, reason=event_type, outcome=outcome)
        self._ready_sessions.discard(session_id)
        self._step_buffers.pop(session_id, None)
        if closed is None:
            logger.warning(f'{event_type} 会话不归属本 Agent: agent={self.agent.id}, '
                           f'session={session_id}')
            return
        if not outcome.get('deferred'):
            # 前置 attempt 未收口时只做清理协调（映射保留），不广播“会话已关闭”
            await agent_channel.abroadcast(
                agent_channel.record_group(session_id), event_type,
                {'session_id': session_id, 'reason': payload.get('reason'),
                 'code': payload.get('code')})
        await agent_channel.abroadcast(
            agent_channel.agents_group(self.agent.project_id), 'agent_status',
            agent_service.agent_status_payload(self.agent))

    async def _on_agent_refusal(self, payload, message, event_type):
        """Agent 拒绝执行（忙/会话启动失败）：释放映射并按会话异常收口。"""
        if self._dedupe_request(payload, message):
            return
        logger.warning(f'Agent 回执 {event_type}: agent={self.agent.id}, '
                       f'code={payload.get("code")}')
        session_id = _payload_session_id(payload)
        if session_id is None:
            return
        # #100：repick/捕获的 Agent 人工会话下发即失败 → 各自置 failed 并唤醒发起方
        reason = payload.get('message') or payload.get('code')
        if await database_sync_to_async(_repick_service().on_agent_refusal)(
                self.agent, session_id, reason):
            return
        if await database_sync_to_async(_capture_service().on_agent_refusal)(
                self.agent, session_id, reason):
            return
        outcome = {}
        closed = await database_sync_to_async(agent_service.finish_agent_session)(
            self.agent, session_id, reason='agent_refused', outcome=outcome)
        self._ready_sessions.discard(session_id)
        self._step_buffers.pop(session_id, None)
        if closed is not None:
            if not outcome.get('deferred'):
                await agent_channel.abroadcast(
                    agent_channel.record_group(session_id), event_type,
                    {'session_id': session_id, 'code': payload.get('code'),
                     'message': payload.get('message')})
            await agent_channel.abroadcast(
                agent_channel.agents_group(self.agent.project_id), 'agent_status',
                agent_service.agent_status_payload(self.agent))

    # ---- 下行（Channel group）----

    async def agent_command(self, event):
        if self.agent is None:
            logger.info(f'Agent 未认证，忽略下发指令: agent={self.agent_id}')
            return
        await self._send_command(event)

    async def _send_command(self, event):
        seq = event.get('seq')
        if not isinstance(seq, int):
            seq = self._next_seq()
        await _send_envelope(self, _envelope(
            event.get('event'), seq, event.get('payload')))

    async def agent_control(self, event):
        if event.get('op') == 'close':
            await self.close(code=_int_or_none(event.get('code')) or AUTH_FAILED_CLOSE)

    # ---- 工具 ----

    def _next_seq(self) -> int:
        self._out_seq += 1
        return self._out_seq

    def _request_seq(self, payload, message):
        """只认服务端分配的 payload.request_seq；信封 seq 是 Agent 自增计数，不能混用。"""
        value = payload.get('request_seq')
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value

    def _dedupe_request(self, payload, message) -> bool:
        """request_seq 幂等去重（LRU 1000）：重复回执丢弃不重复执行。"""
        seq = self._request_seq(payload, message)
        if seq is None:
            return False
        if seq in self._request_cache:
            self._request_cache.move_to_end(seq)
            logger.info(f'重复 request_seq 回执已丢弃: agent={self.agent_id}, seq={seq}')
            return True
        self._request_cache[seq] = True
        while len(self._request_cache) > REQUEST_SEQ_CACHE_LIMIT:
            self._request_cache.popitem(last=False)
        return False


class _StreamConsumer(AsyncWebsocketConsumer):
    """只读广播订阅基类：session cookie 认证 + 项目归属校验（失败 4403）。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.group = None
        self._out_seq = 0

    def _target_group(self, user):
        raise NotImplementedError

    def _mark_claim(self, user):
        """信号①挂载点（#128 D1 批二）：仅会话流子类写入 created_by 认领标记。"""

    def _clear_claim(self, user):
        """信号①摘除点：断开连接时清除本人标记。"""

    async def connect(self):
        user = self.scope.get('user')
        group = None
        if user is not None and user.is_authenticated:
            group = await database_sync_to_async(self._target_group)(user)
        if group is None:
            # 先 accept 再以 4403 关闭：握手期直接 close 会被 daphne 转成 HTTP 403（WSREJECT），
            # 浏览器只能看到 1006，前端无法把「无权订阅」与网络抖动区分开（US-NAV-01 E6）
            await self.accept()
            await self.close(code=FORBIDDEN_CLOSE)
            return
        self.group = group
        await self.channel_layer.group_add(self.group, self.channel_name)
        try:
            await database_sync_to_async(self._mark_claim)(user)
        except Exception as e:
            logger.warning(f'WS 认领标记写入失败（不影响订阅）: {e}')
        await self.accept()

    async def disconnect(self, code):
        if self.group is not None:
            await self.channel_layer.group_discard(self.group, self.channel_name)
            user = self.scope.get('user')
            if user is not None and user.is_authenticated:
                try:
                    await database_sync_to_async(self._clear_claim)(user)
                except Exception as e:
                    logger.warning(f'WS 认领标记清除失败（忽略）: {e}')
            self.group = None

    async def stream_event(self, event):
        self._out_seq += 1
        await _send_envelope(self, _envelope(
            event.get('event'), self._out_seq, event.get('payload')))


def _accessible_session_group(scope, user, group_builder):
    from apps.core.permissions import user_can_access_project
    from apps.ui_auto.models import RecordSession

    session_id = _int_or_none(scope['url_route']['kwargs'].get('session_id'))
    if session_id is None:
        return None
    session = RecordSession.objects.select_related('project').filter(id=session_id).first()
    if session is None or not user_can_access_project(user, session.project):
        return None
    return group_builder(session.id)


class _OperationClaimMixin:
    """信号①（#128 D1 批二 §4.5）：created_by 的 WS 订阅在线标记（Redis 承载）。

    仅本人订阅写标记（其他成员订阅不覆盖），读侧由 has_active_claim 比对 created_by。
    channel layer 本身不提供跨 backend（InMemory/Redis）的成员数查询，按「本人在线」
    语义直接落 Redis 标记，与信号②③同库。
    """

    def _mark_claim(self, user):
        session_id = self._claim_session(user)
        if session_id is not None:
            record_operation_service.mark_ws_claim(session_id, user.id)

    def _clear_claim(self, user):
        session_id = self._claim_session(user)
        if session_id is not None:
            record_operation_service.clear_ws_claim(session_id, user.id)

    def _claim_session(self, user):
        raise NotImplementedError


class RecordStreamConsumer(_OperationClaimMixin, _StreamConsumer):
    """``/ws/record/{session_id}/``：录制步骤流（只读）。"""

    def _target_group(self, user):
        return _accessible_session_group(self.scope, user, agent_channel.record_group)

    def _claim_session(self, user):
        session_id = _int_or_none(self.scope['url_route']['kwargs'].get('session_id'))
        if session_id is None:
            return None
        if not RecordSession.objects.filter(id=session_id, created_by=user).exists():
            return None  # 非创建者订阅不写认领标记（避免覆盖本人标记）
        return session_id


class DebugStreamConsumer(_OperationClaimMixin, _StreamConsumer):
    """``/ws/debug/{session_id}/``：调试高亮/动作结果（只读）。"""

    def _target_group(self, user):
        return _accessible_session_group(self.scope, user, agent_channel.debug_group)

    def _claim_session(self, user):
        session_id = _int_or_none(self.scope['url_route']['kwargs'].get('session_id'))
        if session_id is None:
            return None
        if not RecordSession.objects.filter(id=session_id, created_by=user).exists():
            return None  # 非创建者订阅不写认领标记（避免覆盖本人标记）
        return session_id


class AgentStatusConsumer(_StreamConsumer):
    """``/ws/agents/?project_id=N``：项目内 Agent 状态点（只读）。"""

    def _target_group(self, user):
        from apps.core.models import Project
        from apps.core.permissions import user_can_access_project

        query = parse_qs((self.scope.get('query_string') or b'').decode())
        project_id = _int_or_none((query.get('project_id') or [None])[0])
        if project_id is None:
            return None
        project = Project.objects.filter(id=project_id).first()
        if project is None or not user_can_access_project(user, project):
            return None
        return agent_channel.agents_group(project.id)
