import asyncio
import functools
import inspect
import json
import logging
import math
import re
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import websockets

from .config import AgentConfig
from .protocol import MessageFactory, ProtocolError, decode_message, encode_message, validate_message
from .registration import BindingRequired, RegistrationRejected, register_client as register_agent
from .storage import TokenStore

try:  # 共享步骤语义（前置链与本地前置同一份执行核）
    from client_runtime.public import step_executor as step_executor_mod
except ImportError:  # 以 client_runtime 为 sys.path 根（pytest/脚本直跑）
    from public import step_executor as step_executor_mod


logger = logging.getLogger(__name__)

STABLE_CONNECTION_SECONDS = 30.0
DEFAULT_ACTION_TIMEOUT = 15.0
PICK_SESSION_KIND = 'pick'
CAPTURE_SESSION_KIND = 'capture'
_AUTH_FAILURE_CODES = frozenset({401, 4001, 4401})
SUPERSEDED_CLOSE = 4009  # 同一 Agent 已在别处建立连接，服务端顶掉本连接

# 前置 attempt 本地阶段（与 prep_state.internal_phase 同名，仅进程内内存态）
PREP_PHASE_DISPATCHED = 'dispatched'
PREP_PHASE_RUNNING = 'running'
PREP_PHASE_SUCCEEDED_PENDING_ARM = 'succeeded_pending_arm'
PREP_PHASE_RECORDING = 'recording'
PREP_PHASE_CLEANUP = 'cleanup_pending'
CLEANUP_STATES = ('cleaned', 'lost')

# 前置失败错误分类白名单（与 WP3 prep_protocol.ERROR_CATEGORIES 同集）
PREP_ERROR_CATEGORIES = ('navigation', 'locator', 'assertion', 'timeout',
                         'browser_lost', 'protocol', 'permission',
                         'sensitive_data', 'cancelled')

_ATTEMPT_ID_RE = re.compile(r'^[A-Za-z0-9_-]{8,64}$')
_FINGERPRINT_RE = re.compile(r'^[0-9a-f]{64}$')
_ERROR_CODE_RE = re.compile(r'^[A-Za-z0-9_.-]{1,64}$')
_HTML_TAG_RE = re.compile(r'<[^>]{0,2048}>')
_WS_RE = re.compile(r'\s+')

PREP_CHAIN_VAR_MAX_KEY = 120
PREP_CHAIN_VAR_MAX_VALUE = 4000
PREP_ERROR_MESSAGE_MAX = 300

_CRITICAL_MESSAGE_TYPES = frozenset({
    'action_result', 'agent_busy', 'browser_crashed', 'capture_result', 'pick_result',
    'prep_ack', 'prep_result', 'protocol_error', 'session_closed', 'session_error',
    'session_ready', 'session_state',
})


class _AuthenticationRequired(Exception):
    pass


class _ConnectionSuperseded(Exception):
    """本进程被同 Agent 的其它连接顶下线（令牌仍有效，不应重连）。"""


def _is_pick_config(config):
    return str(config.get('kind') or '').strip().lower() == PICK_SESSION_KIND


def _is_capture_config(config):
    return str(config.get('kind') or '').strip().lower() == CAPTURE_SESSION_KIND


def _default_browser_factory(on_step, on_error, on_stop_requested, file_channel=None):
    from .browser import BrowserSession

    return BrowserSession(on_step, on_error, on_stop_requested,
                          file_channel=file_channel)


def _default_file_channel_factory(server_url, client_token):
    from .file_channel import FileChannel

    return FileChannel(server_url, client_token)


def _default_ws_factory(url):
    # 显式禁用代理：环境中的 HTTP(S)_PROXY 不得劫持 Agent 的 WS 长连接
    return websockets.connect(url, proxy=None)


def _default_element_provider_factory(server_url, client_token):
    from .element_channel import AgentElementChannel

    return AgentElementChannel(server_url, client_token)


def _exception_status(exc):
    response = getattr(exc, 'response', None)
    status = getattr(response, 'status_code', None)
    if status is not None:
        return status
    received = getattr(exc, 'rcvd', None)
    return getattr(received, 'code', None)


def _is_authentication_failure(exc):
    return _exception_status(exc) in _AUTH_FAILURE_CODES


def _positive_timeout(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return value


class _PrepPlanRejected(Exception):
    """前置计划/能力校验不过（脱敏）：能绑定 attempt 时走 prep_result，否则 session_error。"""

    def __init__(self, code, message, *, attempt_id=None, plan_fingerprint=None,
                 category='protocol'):
        super().__init__(message)
        self.code = code
        self.message = message
        self.category = category if category in PREP_ERROR_CATEGORIES else 'protocol'
        self.attempt_id = attempt_id if isinstance(attempt_id, str) and \
            _ATTEMPT_ID_RE.match(attempt_id) else None
        self.plan_fingerprint = plan_fingerprint if isinstance(
            plan_fingerprint, str) and _FINGERPRINT_RE.match(plan_fingerprint) else None


def _parse_deadline(value):
    """attempt 截止时间 → epoch 秒；缺省/不可解析返回 None。"""
    if isinstance(value, datetime):
        deadline = value
    elif isinstance(value, str):
        try:
            deadline = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
        except ValueError:
            return None
    else:
        return None
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    return deadline.timestamp()


class AgentRuntime:
    def __init__(self, config, *, ws_factory=None, register_client=None,
                 browser_factory=None, file_channel_factory=None, sleep=None,
                 clock=None, token_store=None, element_provider_factory=None):
        if isinstance(config, dict):
            config = AgentConfig(**config)
        if not isinstance(config, AgentConfig):
            raise TypeError('config 必须是 AgentConfig 或配置字典')
        self.config = config
        self.ws_factory = ws_factory or _default_ws_factory
        self.register_client = register_client or register_agent
        self.browser_factory = browser_factory or _default_browser_factory
        self.file_channel_factory = file_channel_factory or _default_file_channel_factory
        self.element_provider_factory = (element_provider_factory
                                         or _default_element_provider_factory)
        self.sleep = sleep or asyncio.sleep
        self.clock = clock or time.time
        self.token_store = token_store or TokenStore(config.token_path)

        self._messages = MessageFactory(clock=self.clock)
        self._identity = None
        self._secret_tokens = set()
        self._browser = None
        self._session_id = None
        self._browser_executor = None
        self._ws = None
        self._loop = None
        self._stop_event = None
        self._stop_requested = False
        self._running = False
        self._connection_authenticated = False
        self._authenticated_at = None
        self._outbound = deque()
        self._outbound_ready = None
        self._step_buffer = None
        self._background_tasks = set()
        self._prep = None
        self._prep_secrets = set()
        self._prep_cleaned_sessions = deque(maxlen=8)

    @property
    def session_id(self):
        return self._session_id

    @property
    def is_busy(self):
        return self._session_id is not None

    @property
    def pending_messages(self):
        return tuple(self._outbound)

    def bootstrap(self):
        identity = self.token_store.load(self.config.server_url)
        if identity is None:
            if not self.config.bind_code:
                raise BindingRequired(
                    '未找到本地 Agent 凭证，请到平台重新生成绑定命令（使用 --bind 绑定）')
            identity = self._register()
        else:
            self._track_secret(identity['client_token'])
        self._identity = identity
        return identity

    def _register(self):
        result = self.register_client(self.config)
        if not isinstance(result, dict):
            raise RuntimeError('Agent 注册结果格式无效')
        identity = dict(result)
        identity['server_url'] = self.config.server_url
        identity.setdefault('registered_at', datetime.now(timezone.utc).isoformat())
        client_token = identity.get('client_token')
        if isinstance(client_token, str) and client_token:
            self._track_secret(client_token)
        identity = self.token_store.save(identity)
        self._track_secret(identity['client_token'])
        return identity

    def _track_secret(self, value, sink=None):
        if isinstance(value, str) and value:
            self._secret_tokens.add(value)
            if sink is not None:
                sink.add(value)

    def _track_storage_state_secrets(self, storage_state, sink=None):
        if isinstance(storage_state, str):
            try:
                storage_state = json.loads(storage_state)
            except (TypeError, ValueError):
                return
        if not isinstance(storage_state, dict):
            return
        for cookie in storage_state.get('cookies') or ():
            if isinstance(cookie, dict):
                self._track_secret(cookie.get('value'), sink)
        for origin in storage_state.get('origins') or ():
            if not isinstance(origin, dict):
                continue
            for item in origin.get('localStorage') or ():
                if isinstance(item, dict):
                    self._track_secret(item.get('value'), sink)

    def _redact(self, text):
        text = str(text)
        for token in self._secret_tokens:
            text = text.replace(token, '***')
        return text

    def _clear_identity(self):
        if self._identity:
            self._track_secret(self._identity.get('client_token'))
        self._identity = None
        self.token_store.clear()

    def stop(self):
        self._stop_requested = True
        if self._stop_event is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(self._stop_event.set)

    async def run(self):
        if self._running:
            raise RuntimeError('AgentRuntime 已在运行')
        self._running = True
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        if self._stop_requested:
            self._stop_event.set()
        self._outbound_ready = asyncio.Event()
        if self._outbound:
            self._outbound_ready.set()
        self._browser_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix='uitest-agent-browser')
        delay = self.config.reconnect_initial
        try:
            while not self._stop_requested:
                self._connection_authenticated = False
                self._authenticated_at = None
                try:
                    if self._identity is None:
                        self.bootstrap()
                    await self._run_connection()
                    if not self._stop_requested:
                        logger.warning('Agent WS 连接已断开，准备重连')
                except _ConnectionSuperseded:
                    logger.warning(
                        '该 Agent 已在别处建立连接，本进程退出（本地令牌仍有效）')
                    break
                except _AuthenticationRequired:
                    self._clear_identity()
                    raise BindingRequired(
                        '本地 Agent 凭证已失效，请到平台重新生成绑定命令')
                except (BindingRequired, RegistrationRejected):
                    raise
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if not self._stop_requested:
                        logger.warning('Agent 连接失败: %s', self._redact(exc))
                if self._stop_requested:
                    break
                if self._connection_was_stable():
                    delay = self.config.reconnect_initial
                await self._wait_backoff(delay)
                delay = min(self.config.reconnect_max, delay * 2)
        finally:
            self._stop_requested = True
            for task in tuple(self._background_tasks):
                task.cancel()
            if self._background_tasks:
                await asyncio.gather(*tuple(self._background_tasks), return_exceptions=True)
            await self._shutdown_browser()
            self._browser_executor.shutdown(wait=True)
            self._browser_executor = None
            self._ws = None
            self._running = False

    async def _wait_backoff(self, delay):
        if self._stop_requested:
            return
        sleep_task = asyncio.create_task(self.sleep(delay))
        stop_task = asyncio.create_task(self._stop_event.wait())
        tasks = (sleep_task, stop_task)
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_connection(self):
        identity = self._identity
        url = self.config.websocket_url(identity['agent_id'])
        try:
            ws = self.ws_factory(url)
            if inspect.isawaitable(ws):
                ws = await ws
        except Exception as exc:
            if _is_authentication_failure(exc):
                raise _AuthenticationRequired() from exc
            raise
        try:
            await self._authenticate(ws, identity)
            self._ws = ws
            self._authenticated_at = self.clock()
            self._connection_authenticated = True
            self._emit_session_state()
            writer_task = asyncio.create_task(self._writer_loop(ws))
            heartbeat_task = asyncio.create_task(self._heartbeat_loop())
            receiver_task = asyncio.create_task(self._receiver_loop(ws))
            stop_task = asyncio.create_task(self._stop_event.wait())
            tasks = (writer_task, heartbeat_task, receiver_task, stop_task)
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if stop_task in done:
                    return
                for task in done:
                    exc = task.exception()
                    if exc is not None:
                        # 4009：同一 Agent 已有其它进程在线，本连接被顶掉，不重连
                        if _exception_status(exc) == SUPERSEDED_CLOSE:
                            raise _ConnectionSuperseded() from exc
                        if _is_authentication_failure(exc):
                            raise _AuthenticationRequired() from exc
                        raise exc
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            self._ws = None
            try:
                result = ws.close()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                pass

    def _connection_was_stable(self):
        if not self._connection_authenticated or self._authenticated_at is None:
            return False
        return self.clock() - self._authenticated_at >= STABLE_CONNECTION_SECONDS

    async def _authenticate(self, ws, identity):
        auth = self._messages.create('auth', {
            'agent_id': identity['agent_id'], 'token': identity['client_token'],
        })
        await ws.send(encode_message(auth))
        try:
            raw = await asyncio.wait_for(
                ws.recv(), timeout=self.config.request_timeout)
        except Exception as exc:
            if _is_authentication_failure(exc):
                raise _AuthenticationRequired() from exc
            raise
        message = decode_message(raw)
        if message['type'] == 'auth_ok':
            return
        payload = message['payload']
        code = payload.get('code', payload.get('status'))
        if code in (401, '401', 4001, 4401):
            raise _AuthenticationRequired()
        raise RuntimeError('Agent WS 认证未通过')

    async def _receiver_loop(self, ws):
        while True:
            raw = await ws.recv()
            request_seq = self._request_seq(raw)
            try:
                message = decode_message(raw)
                await self.handle_message(message)
            except Exception as exc:
                logger.warning('Agent WS 消息处理失败: %s', type(exc).__name__)
                self._emit('protocol_error', {
                    'request_seq': request_seq,
                    'code': 'protocol_error',
                    'message': '消息格式或业务处理失败',
                })

    @staticmethod
    def _request_seq(raw):
        try:
            message = raw if isinstance(raw, dict) else json.loads(raw)
        except (TypeError, ValueError):
            return None
        if not isinstance(message, dict):
            return None
        seq = message.get('seq')
        if isinstance(seq, bool) or not isinstance(seq, int):
            return None
        return seq

    async def handle_message(self, message):
        if not isinstance(message, dict):
            message = decode_message(message)
        else:
            validate_message(message)
        message_type = message['type']
        payload = message['payload']
        request_seq = message['seq']
        if message_type == 'start_session':
            await self._start_session(payload, request_seq)
        elif message_type == 'arm_recorder':
            await self._arm_recorder(payload, request_seq)
        elif message_type == 'execute_action':
            await self._execute_action(payload, request_seq)
        elif message_type == 'stop_session':
            session_id = self._message_session_id(payload)
            await self._stop_session(
                session_id, request_seq=request_seq,
                reason=payload.get('reason'), attempt_id=payload.get('attempt_id'))
        elif message_type == 'capture_command':
            await self._capture_command(payload, request_seq)
        elif message_type not in ('auth_ok', 'heartbeat_ack'):
            raise ProtocolError('不支持的 Agent WS 消息类型')

    async def _start_session(self, payload, request_seq):
        session_id = self._message_session_id(payload)
        config = payload.get('config', {})
        if not isinstance(config, dict):
            config = {}
        request_seq = self._payload_request_seq(payload, request_seq)
        self._track_storage_state_secrets(config.get('auth_storage_state'))
        if isinstance(config.get('pre_chain'), dict):
            # WP4：带前置的会话先跑链，arm + 注入完成后才 ready（无前置走原路径）
            await self._start_prep_session(session_id, config, request_seq)
            return
        if self._session_id is not None:
            self._emit('agent_busy', {
                'session_id': session_id,
                'active_session_id': self._session_id,
                'request_seq': request_seq,
                'code': 'agent_busy',
                'message': self._busy_message(),
            })
            return
        self._session_id = session_id
        pending_steps = []
        self._step_buffer = pending_steps
        browser = None
        failure_code = 'session_start_failed'
        try:
            file_channel = self._build_file_channel(config)
            browser = self.browser_factory(
                on_step=self._on_browser_step,
                on_error=self._on_browser_error,
                on_stop_requested=self._on_browser_stop_requested,
                file_channel=file_channel,
            )
            # pick 会话的上行回调走可选绑定（自定义浏览器实现可不支持）
            bind_pick_result = getattr(browser, 'bind_pick_result', None)
            if callable(bind_pick_result):
                bind_pick_result(self._on_browser_pick_result)
            self._browser = browser
            result = await self._invoke_browser(browser, 'start', session_id, config)
            if not isinstance(result, dict):
                raise TypeError('BrowserSession.start 必须返回 dict')
            if result.get('ok') is not True:
                failure_code = result.get('code') or failure_code
                raise RuntimeError(result.get('error') or '浏览器会话启动失败')
        except asyncio.CancelledError:
            self._discard_step_buffer(pending_steps)
            if self._browser is browser and self._session_id == session_id:
                self._browser = None
                self._session_id = None
                await self._cleanup_browser(browser)
            raise
        except Exception as exc:
            self._discard_step_buffer(pending_steps)
            if self._browser is browser and self._session_id == session_id:
                self._browser = None
                self._session_id = None
                await self._cleanup_browser(browser)
                self._emit('session_error', {
                    'session_id': session_id,
                    'request_seq': request_seq,
                    'code': failure_code,
                    'message': self._redact(exc),
                })
            return
        if self._browser is not browser or self._session_id != session_id:
            self._discard_step_buffer(pending_steps)
            return
        response = dict(result)
        response['session_id'] = session_id
        response['request_seq'] = request_seq
        self._emit('session_ready', response)
        # start 期间 BrowserSession 回调的步骤必须排在 session_ready 之后
        self._release_step_buffer(pending_steps)

    # ---------------- 前置 attempt（WP4：本机执行 + arm + 清理） ----------------

    @staticmethod
    def _payload_request_seq(payload, fallback):
        """指令的 request_seq：优先 payload（agent_channel 写入），回退信封 seq。"""
        value = payload.get('request_seq') if isinstance(payload, dict) else None
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
        return fallback

    def _build_file_channel(self, config):
        if _is_pick_config(config) or _is_capture_config(config):
            return None
        identity = self._identity or {}
        return self.file_channel_factory(
            self.config.server_url, identity.get('client_token'))

    def _build_element_provider(self):
        if self.element_provider_factory is None:
            return None
        identity = self._identity or {}
        try:
            return self.element_provider_factory(
                self.config.server_url, identity.get('client_token'))
        except Exception as exc:
            logger.warning(f'Agent 元素通道创建失败: {type(exc).__name__}')
            return None

    def _busy_message(self):
        prep = self._prep
        if prep is None or prep.get('session_id') != self._session_id:
            return 'Agent 正在录制中，暂不可切换会话'
        return (f'Agent 正在执行前置预备（attempt={prep.get("attempt_id")}，'
                f'阶段={prep.get("phase")}），暂不可切换到其它会话')

    async def _start_prep_session(self, session_id, config, request_seq):
        """前置会话启动：校验计划/能力 → 建内存 attempt 态 → 浏览器就绪即开跑。

        同一 attempt 的重复下发（重连/重复派发）幂等返回：不重建浏览器、不重跑前置；
        不同 attempt 或其它 kind 的会话在占用期间一律拒绝（不排队共用浏览器）。
        """
        pre = config.get('pre_chain')
        current_attempt = pre.get('attempt_id') if isinstance(pre, dict) else None
        if (self._prep is not None and self._prep.get('session_id') == session_id
                and current_attempt and self._prep.get('attempt_id') == current_attempt):
            logger.info(f'前置 attempt 重复下发（幂等返回，不重跑）: session={session_id}, '
                        f'attempt={current_attempt}')
            self._emit_session_state()
            return
        if self._session_id is not None:
            self._emit('agent_busy', {
                'session_id': session_id,
                'active_session_id': self._session_id,
                'request_seq': request_seq,
                'code': 'agent_busy',
                'message': self._busy_message(),
            })
            return

        file_channel = self._build_file_channel(config)
        element_provider = self._build_element_provider()
        browser = None
        try:
            plan = self._build_prep_plan(
                session_id, pre, request_seq, config,
                element_provider=element_provider, file_channel=file_channel)
            browser = self.browser_factory(
                on_step=self._on_browser_step,
                on_error=self._on_browser_error,
                on_stop_requested=self._on_browser_stop_requested,
                file_channel=file_channel,
            )
            self._bind_prep_browser(browser, element_provider, plan)
        except _PrepPlanRejected as exc:
            if browser is not None:
                await self._cleanup_browser(browser)
            await self._reject_prep(session_id, exc)
            return
        except Exception as exc:
            if browser is not None:
                await self._cleanup_browser(browser)
            await self._reject_prep(session_id, _PrepPlanRejected(
                'prep_not_supported', f'前置会话无法启动: {type(exc).__name__}',
                attempt_id=(pre or {}).get('attempt_id') if isinstance(pre, dict) else None,
                plan_fingerprint=(pre or {}).get('plan_fingerprint')
                if isinstance(pre, dict) else None))
            return

        self._prep = {
            'session_id': session_id,
            'attempt_id': plan['attempt_id'],
            'plan_fingerprint': plan['plan_fingerprint'],
            'phase': PREP_PHASE_DISPATCHED,
            'progress_seq': 0,
            'request_seq': request_seq,
            'chain_vars': {},
            'result_pending': False,
        }
        self._track_prep_secrets(plan)
        self._session_id = session_id
        pending_steps = []
        self._step_buffer = pending_steps
        self._browser = browser
        browser_config = dict(config)
        browser_config['pre_chain'] = plan
        try:
            result = await self._invoke_browser(
                browser, 'start', session_id, browser_config)
            if not isinstance(result, dict):
                raise TypeError('BrowserSession.start 必须返回 dict')
            if result.get('ok') is not True:
                raise RuntimeError(result.get('error') or '浏览器会话启动失败')
        except asyncio.CancelledError:
            self._discard_step_buffer(pending_steps)
            if self._session_id == session_id:
                self._browser = None
                self._session_id = None
            await self._cleanup_browser(browser)
            self._prep = None
            self._clear_prep_secrets()
            raise
        except Exception as exc:
            self._discard_step_buffer(pending_steps)
            if self._session_id == session_id:
                self._browser = None
                self._session_id = None
            await self._cleanup_browser(browser)
            # 启动失败：本机没有可保留现场 → 失败结果 + 清理回执一并收口
            self._emit_prep_result({'ok': False, 'error': {
                'code': 'prep_browser_unavailable', 'category': 'browser_lost',
                'message': self._redact(exc)}})
            self._finish_prep_cleanup(session_id, 'cleaned')
            return
        logger.info(f'Agent 前置会话已下发: session={session_id}, '
                    f'attempt={plan["attempt_id"]}, entries={len(plan["entries"])}')

    def _bind_prep_browser(self, browser, element_provider, plan):
        """前置模式浏览器能力校验 + 回调绑定（缺失即明确受阻，不做静默降级）。"""
        bind_events = getattr(browser, 'bind_prep_events', None)
        arm = getattr(browser, 'arm_recorder', None)
        if not callable(bind_events) or not callable(arm):
            raise _PrepPlanRejected(
                'prep_not_supported',
                '当前浏览器实现不支持前置链（缺少 bind_prep_events/arm_recorder）',
                attempt_id=plan['attempt_id'],
                plan_fingerprint=plan['plan_fingerprint'])
        bind_events(self._on_browser_prep_event)
        bind_provider = getattr(browser, 'bind_element_provider', None)
        if element_provider is not None and callable(bind_provider):
            bind_provider(element_provider)
        bind_pick = getattr(browser, 'bind_pick_result', None)
        if callable(bind_pick):
            bind_pick(self._on_browser_pick_result)

    def _build_prep_plan(self, session_id, pre, request_seq, config, *,
                         element_provider, file_channel):
        """校验并规范化 ``config.pre_chain``（纯内存；秘密只用于脱敏与掩码回放）。"""
        if not isinstance(pre, dict):
            raise _PrepPlanRejected('invalid_pre_chain', 'config.pre_chain 必须是对象')
        attempt_id = pre.get('attempt_id')
        fingerprint = pre.get('plan_fingerprint')
        if not isinstance(attempt_id, str) or not _ATTEMPT_ID_RE.match(attempt_id):
            raise _PrepPlanRejected('invalid_pre_chain', 'attempt_id 不合法')
        if not isinstance(fingerprint, str) or not _FINGERPRINT_RE.match(fingerprint):
            raise _PrepPlanRejected('invalid_pre_chain', 'plan_fingerprint 不合法',
                                    attempt_id=attempt_id)
        deadline_ts = _parse_deadline(pre.get('deadline_at'))
        if deadline_ts is None:
            raise _PrepPlanRejected('invalid_pre_chain', 'deadline_at 缺失或不可解析',
                                    attempt_id=attempt_id,
                                    plan_fingerprint=fingerprint)
        if deadline_ts <= self.clock():
            raise _PrepPlanRejected('prep_deadline_expired', '前置 attempt 已超过截止时间',
                                    attempt_id=attempt_id, plan_fingerprint=fingerprint,
                                    category='timeout')
        entries = pre.get('entries')
        if not isinstance(entries, list):
            raise _PrepPlanRejected('invalid_pre_chain', 'entries 必须是数组',
                                    attempt_id=attempt_id,
                                    plan_fingerprint=fingerprint)
        normalized = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise _PrepPlanRejected('invalid_pre_chain', 'entries 条目必须是对象',
                                        attempt_id=attempt_id,
                                        plan_fingerprint=fingerprint)
            normalized.append(self._normalize_prep_entry(
                entry, attempt_id, fingerprint, element_provider, file_channel))
        return {
            'attempt_id': attempt_id,
            'plan_fingerprint': fingerprint,
            'deadline_ts': deadline_ts,
            'deadline_at': str(pre.get('deadline_at')),
            'entries': normalized,
            'host': str(pre.get('host') or config.get('host') or ''),
            'viewport': pre.get('viewport') or config.get('viewport'),
            'ignore_https_errors': pre.get('ignore_https_errors'),
            'estimated_ms': pre.get('estimated_ms'),
            'timeout_seconds': pre.get('timeout_seconds'),
            'secrets': pre.get('secrets') if isinstance(pre.get('secrets'), dict) else {},
            'storage_state': pre.get('storage_state'),
            'request_seq': request_seq,
        }

    @staticmethod
    def _normalize_prep_entry(entry, attempt_id, fingerprint, element_provider,
                              file_channel):
        step_executor = step_executor_mod
        steps = entry.get('steps')
        if not isinstance(steps, list):
            raise _PrepPlanRejected('invalid_pre_chain', 'entries[*].steps 必须是数组',
                                    attempt_id=attempt_id,
                                    plan_fingerprint=fingerprint)
        for step in steps:
            if not isinstance(step, dict):
                raise _PrepPlanRejected('invalid_pre_chain', 'steps 条目必须是对象',
                                        attempt_id=attempt_id,
                                        plan_fingerprint=fingerprint)
            action = step.get('action')
            if action in step_executor.AGENT_ONLY_ACTIONS:
                raise _PrepPlanRejected(
                    'unsupported_action',
                    f'前置步骤含 Agent 专属动作 {action!r}，前置链不得执行任意脚本',
                    attempt_id=attempt_id, plan_fingerprint=fingerprint)
            if action not in step_executor.STEP_ACTIONS:
                raise _PrepPlanRejected(
                    'unsupported_action', f'前置步骤动作不受支持: {action!r}',
                    attempt_id=attempt_id, plan_fingerprint=fingerprint)
            if step.get('element_id') is not None and element_provider is None:
                raise _PrepPlanRejected(
                    'element_provider_unavailable',
                    '前置步骤绑定元素库，但当前 Agent 无法使用元素通道（Agent 令牌）',
                    attempt_id=attempt_id, plan_fingerprint=fingerprint)
            if action == 'upload' and file_channel is None:
                raise _PrepPlanRejected(
                    'file_channel_unavailable',
                    '前置步骤含上传，但当前 Agent 未配置文件通道',
                    attempt_id=attempt_id, plan_fingerprint=fingerprint)
        secrets = entry.get('secrets')
        return {
            'case_id': entry.get('case_id'),
            'index': entry.get('index'),
            'name': entry.get('name') or '',
            'host': entry.get('host') or '',
            'source_session_id': entry.get('source_session_id'),
            'source_deleted': bool(entry.get('source_deleted')),
            'steps': steps,
            'storage_state': entry.get('storage_state'),
            'secrets': secrets if isinstance(secrets, dict) else {},
            'error': entry.get('error'),
        }

    def _track_prep_secrets(self, plan):
        """把本次计划的前置 secrets 纳入脱敏集合（只清预备值，保留身份令牌）。"""
        self._prep_secrets = set()
        for entry in plan.get('entries') or []:
            for value in (entry.get('secrets') or {}).values():
                self._track_secret(value, self._prep_secrets)
        for value in (plan.get('secrets') or {}).values():
            self._track_secret(value, self._prep_secrets)

    def _clear_prep_secrets(self):
        identity = (self._identity or {}).get('client_token')
        for value in self._prep_secrets:
            if value and value != identity:
                self._secret_tokens.discard(value)
        self._prep_secrets = set()

    async def _reject_prep(self, session_id, exc):
        """计划/能力被拒：能绑定 attempt 走失败结果 + 清理回执，否则按会话拒绝上报。"""
        logger.warning(f'前置计划被拒: session={session_id}, code={exc.code}, '
                       f'attempt={exc.attempt_id}, reason={exc.message}')
        if exc.attempt_id and exc.plan_fingerprint:
            self._prep = {
                'session_id': session_id,
                'attempt_id': exc.attempt_id,
                'plan_fingerprint': exc.plan_fingerprint,
                'phase': PREP_PHASE_CLEANUP,
                'progress_seq': 0,
                'request_seq': None,
                'chain_vars': {},
                'result_pending': False,
            }
            self._emit_prep_result({'ok': False, 'error': {
                'code': exc.code, 'category': exc.category,
                'message': exc.message}})
            self._finish_prep_cleanup(session_id, 'cleaned')
            return
        self._emit('session_error', {
            'session_id': session_id,
            'request_seq': None,
            'code': exc.code,
            'message': self._redact(exc.message),
        })

    def _on_browser_prep_event(self, session_id, event, payload):
        self._schedule_callback(
            self._queue_browser_prep_event, session_id, event, dict(payload or {}))

    def _queue_browser_prep_event(self, session_id, event, payload):
        prep = self._prep
        if prep is None or prep.get('session_id') != session_id:
            logger.debug(f'忽略已收口前置 attempt 的事件: session={session_id}, '
                         f'event={event}')
            return
        if event == 'started':
            if prep.get('phase') != PREP_PHASE_DISPATCHED:
                return
            prep['phase'] = PREP_PHASE_RUNNING
            message = {
                'session_id': session_id,
                'attempt_id': prep['attempt_id'],
                'plan_fingerprint': prep['plan_fingerprint'],
            }
            if prep.get('request_seq') is not None:
                message['request_seq'] = prep['request_seq']
            self._emit('prep_started', message)
        elif event == 'progress':
            if prep.get('phase') not in (PREP_PHASE_DISPATCHED, PREP_PHASE_RUNNING):
                return
            seq = payload.get('progress_seq')
            if isinstance(seq, bool) or not isinstance(seq, int) \
                    or seq <= prep.get('progress_seq', 0):
                return
            prep['progress_seq'] = seq
            message = {'session_id': session_id, 'attempt_id': prep['attempt_id'],
                       'progress_seq': seq}
            for key in ('current_index', 'current_case_id', 'completed'):
                if key in payload:
                    message[key] = payload[key]
            self._emit('prep_progress', message)
        elif event == 'result':
            self._emit_prep_result(payload)
        elif event == 'armed':
            self._handle_prep_armed(session_id, payload)
        elif event == 'cleanup':
            cleanup_state = payload.get('cleanup_state')
            if cleanup_state not in CLEANUP_STATES:
                cleanup_state = 'cleaned'
            self._finish_prep_cleanup(session_id, cleanup_state)

    def _emit_prep_result(self, payload):
        prep = self._prep
        if prep is None:
            return
        ok = payload.get('ok') is True
        message = {
            'session_id': prep['session_id'],
            'attempt_id': prep['attempt_id'],
            'plan_fingerprint': prep['plan_fingerprint'],
            'ok': ok,
        }
        if prep.get('request_seq') is not None:
            message['request_seq'] = prep['request_seq']
        if ok:
            chain_vars = self._safe_chain_vars(payload.get('chain_vars'))
            if chain_vars:
                message['chain_vars'] = chain_vars
            prep['chain_vars'] = {}
            prep['result_pending'] = False
            prep['phase'] = PREP_PHASE_SUCCEEDED_PENDING_ARM
        else:
            # 失败不上行部分变量：chain/extract 未提交值只留在本机内存并随清理丢弃
            prep['chain_vars'] = {}
            prep['result_pending'] = False
            prep['phase'] = PREP_PHASE_CLEANUP
            message['error'] = self._safe_prep_error(payload.get('error'))
        self._emit('prep_result', message)

    def _safe_chain_vars(self, chain_vars):
        """链变量上行前收敛：只接受非空字符串，且不得命中本次预备 secrets。"""
        if not isinstance(chain_vars, dict):
            return {}
        accepted = {}
        for key, value in chain_vars.items():
            if not isinstance(key, str) or not key.strip() \
                    or len(key) > PREP_CHAIN_VAR_MAX_KEY:
                continue
            if not isinstance(value, str) or not value.strip() or value == '***':
                continue
            if any(secret and secret in value for secret in self._prep_secrets):
                continue
            accepted[key] = value[:PREP_CHAIN_VAR_MAX_VALUE]
        return accepted

    def _safe_prep_error(self, error):
        """失败错误上行前脱敏：白名单分类 + 去 HTML/换行 + 抹 secrets/令牌。"""
        if not isinstance(error, dict):
            return {'code': 'prep_failed', 'category': 'protocol',
                    'message': '前置执行失败'}
        category = error.get('category')
        if category not in PREP_ERROR_CATEGORIES:
            category = 'protocol'
        code = str(error.get('code') or 'prep_failed')
        if not _ERROR_CODE_RE.match(code):
            code = 'prep_failed'
        text = self._redact(error.get('message') or error.get('error') or '')
        text = _HTML_TAG_RE.sub(' ', text)
        text = _WS_RE.sub(' ', text).strip()[:PREP_ERROR_MESSAGE_MAX]
        result = {'code': code, 'category': category,
                  'message': text or '前置执行失败'}
        for key in ('case_id', 'step_seq'):
            value = error.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                result[key] = value
        return result

    def _handle_prep_armed(self, session_id, payload):
        prep = self._prep
        if prep is None or prep.get('session_id') != session_id:
            return
        prep['phase'] = PREP_PHASE_RECORDING
        prep['chain_vars'] = {}
        # 只清预备 secrets：录制现场与登录态继续保留
        self._clear_prep_secrets()
        ready = {'session_id': session_id, 'attempt_id': prep['attempt_id']}
        if prep.get('request_seq') is not None:
            ready['request_seq'] = prep['request_seq']
        self._emit('session_ready', ready)
        self._release_step_buffer(self._step_buffer)

    def _finish_prep_cleanup(self, session_id, cleanup_state):
        """清理收口：prep_ack（结果与清理分离）→ 释放占用与预备秘密。"""
        prep = self._prep
        if prep is None or prep.get('session_id') != session_id:
            return False
        message = {
            'session_id': session_id,
            'attempt_id': prep['attempt_id'],
            'cleanup_state': cleanup_state,
        }
        if prep.get('request_seq') is not None:
            message['request_seq'] = prep['request_seq']
        self._emit('prep_ack', message)
        self._prep = None
        self._clear_prep_secrets()
        self._prep_cleaned_sessions.append(session_id)
        self._release_session(session_id)
        return True

    def _is_recent_prep_cleanup(self, session_id):
        return session_id in self._prep_cleaned_sessions

    async def _cancel_prep(self, session_id, request_seq=None, reason=None):
        """取消当前 attempt：停后续动作 → 关浏览器 → prep_ack（不重放已执行动作）。"""
        prep = self._prep
        if prep is None or prep.get('session_id') != session_id:
            return
        browser = self._browser
        logger.info(f'取消前置 attempt: session={session_id}, '
                    f'attempt={prep.get("attempt_id")}, reason={reason}')
        state = 'cleaned'
        if browser is not None:
            try:
                await self._invoke_browser(
                    browser, 'stop', timeout=self.config.stop_timeout)
            except asyncio.CancelledError:
                self._finish_prep_cleanup(session_id, 'cleaned')
                raise
            except Exception as exc:
                state = 'lost'
                logger.warning(f'关闭前置浏览器失败: {self._redact(exc)}')
            if self._browser_is_active():
                state = 'lost'
        # 浏览器 stop 已 join worker；worker 的 cleanup 事件可能晚一拍，这里幂等兜底
        self._finish_prep_cleanup(session_id, state)

    async def _arm_recorder(self, payload, request_seq):
        """arm_recorder：只在当前成功待 arm 的 attempt 上执行，重复 arm 幂等补 ready。"""
        session_id = self._message_session_id(payload)
        attempt_id = payload.get('attempt_id')
        prep = self._prep
        if prep is None or prep.get('session_id') != session_id:
            self._emit('protocol_error', {
                'request_seq': request_seq,
                'code': 'arm_no_active_prep',
                'message': '当前没有可 arm 的前置 attempt',
            })
            return
        if attempt_id != prep.get('attempt_id'):
            self._emit('protocol_error', {
                'request_seq': request_seq,
                'code': 'arm_attempt_mismatch',
                'message': 'arm 的 attempt 不是当前有效 attempt',
            })
            return
        if prep.get('phase') == PREP_PHASE_RECORDING:
            # 重连/重复指令补发：不重复注入（会话级幂等），只补发 ready 供服务端幂等处理
            self._emit('session_ready', {
                'session_id': session_id,
                'attempt_id': prep['attempt_id'],
                'request_seq': request_seq,
            })
            return
        if prep.get('phase') != PREP_PHASE_SUCCEEDED_PENDING_ARM:
            self._emit('protocol_error', {
                'request_seq': request_seq,
                'code': 'arm_phase_conflict',
                'message': f'前置 attempt 阶段为 {prep.get("phase")}，不接受 arm',
            })
            return
        browser = self._browser
        if browser is None:
            self._emit('session_error', {
                'session_id': session_id,
                'request_seq': request_seq,
                'code': 'arm_browser_missing',
                'message': '前置浏览器现场已丢失，无法注入录制能力',
            })
            self._finish_prep_cleanup(session_id, 'lost')
            return
        try:
            result = await self._invoke_browser(browser, 'arm_recorder')
            if not isinstance(result, dict):
                raise TypeError('BrowserSession.arm_recorder 必须返回 dict')
            ok = result.get('ok') is True
            error = result.get('error') or ''
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            ok = False
            error = str(exc)
        if ok:
            # 注入结果由 worker 的 armed 事件统一收口（发 ready + 清预备秘密）
            return
        logger.warning(f'前置 arm 注入失败（不进入录制）: session={session_id}, '
                       f'error={self._redact(error)}')
        self._emit('session_error', {
            'session_id': session_id,
            'request_seq': request_seq,
            'code': 'arm_failed',
            'message': self._redact(error) or '录制能力注入失败',
        })
        await self._cancel_prep(session_id, reason='arm_failed')

    async def _execute_action(self, payload, request_seq):
        session_id = self._message_session_id(payload)
        action = payload.get('action')
        if self._session_id != session_id or self._browser is None:
            self._emit('action_result', {
                'session_id': session_id,
                'request_seq': request_seq,
                'ok': False,
                'code': 'session_not_found',
                'message': '会话不存在或已关闭',
            })
            return
        prep = self._prep
        if prep is not None and prep.get('session_id') == session_id \
                and prep.get('phase') != PREP_PHASE_RECORDING:
            # 前置未完成：不得在预备现场执行录制/调试动作（也不排队到 arm 之后）
            self._emit('action_result', {
                'session_id': session_id,
                'request_seq': request_seq,
                'ok': False,
                'code': 'session_preparing',
                'message': '前置预备未完成，暂不执行浏览器动作',
            })
            return
        if not isinstance(action, dict):
            self._emit('action_result', {
                'session_id': session_id,
                'request_seq': request_seq,
                'ok': False,
                'code': 'invalid_action',
                'message': 'action 必须是对象',
            })
            return
        timeout = self._action_timeout(payload.get('timeout'))
        try:
            result = await self._invoke_browser(
                self._browser, 'execute', action, timeout=timeout)
            if not isinstance(result, dict):
                raise TypeError('BrowserSession.execute 必须返回 dict')
            response = dict(result)
        except asyncio.CancelledError:
            # 断线或任务取消时闭环在途指令，保证平台侧不会永久等待回执
            self._emit('action_result', {
                'session_id': session_id,
                'request_seq': request_seq,
                'ok': False,
                'code': 'cancelled',
                'message': '动作执行已取消',
            })
            raise
        except Exception as exc:
            response = {
                'ok': False,
                'code': 'action_failed',
                'message': self._redact(exc),
            }
        response['session_id'] = session_id
        response['request_seq'] = request_seq
        self._emit('action_result', response)

    def _action_timeout(self, requested):
        timeout = _positive_timeout(requested)
        if timeout is None:
            timeout = _positive_timeout(self.config.action_timeout)
        if timeout is None:
            timeout = DEFAULT_ACTION_TIMEOUT
        return timeout

    async def _capture_command(self, payload, request_seq):
        """#100：人工登录捕获指令（complete/cancel），仅作用于 capture 会话。"""
        session_id = self._message_session_id(payload)
        action = str(payload.get('action') or '').strip().lower()
        if self._session_id != session_id or self._browser is None:
            self._emit('capture_result', {
                'session_id': session_id,
                'request_seq': request_seq,
                'ok': False,
                'error': '会话不存在或已关闭',
            })
            return
        if action == 'complete':
            try:
                result = await self._invoke_browser(
                    self._browser, 'capture_storage_state', timeout=30)
                if not isinstance(result, dict):
                    raise TypeError('BrowserSession.capture_storage_state 必须返回 dict')
            except asyncio.CancelledError:
                self._emit('capture_result', {
                    'session_id': session_id,
                    'request_seq': request_seq,
                    'ok': False,
                    'error': '登录态导出已取消',
                })
                raise
            except Exception as exc:
                result = {'ok': False, 'error': self._redact(exc)}
            if result.get('ok') is True:
                storage_state = result.get('storage_state')
                # 先登记敏感值再上行，防止后续日志泄漏登录态内容
                self._track_storage_state_secrets(storage_state)
                self._emit('capture_result', {
                    'session_id': session_id,
                    'request_seq': request_seq,
                    'ok': True,
                    'storage_state': storage_state,
                })
            else:
                self._emit('capture_result', {
                    'session_id': session_id,
                    'request_seq': request_seq,
                    'ok': False,
                    # 浏览器层可能把原始异常正文放进 error，上行前统一过脱敏
                    'error': self._redact(result.get('error') or '登录态导出失败'),
                })
            await self._stop_session(session_id, reason='capture_complete')
        elif action == 'cancel':
            await self._stop_session(session_id, reason='capture_cancel')
        else:
            self._emit('capture_result', {
                'session_id': session_id,
                'request_seq': request_seq,
                'ok': False,
                'error': '未知的捕获指令',
            })

    async def _stop_session(self, session_id, reason=None, request_seq=None,
                            attempt_id=None):
        prep = self._prep
        if prep is not None and prep.get('session_id') == session_id \
                and prep.get('phase') != PREP_PHASE_RECORDING:
            # 有效 stop：只取消当前前置 attempt（停后续动作 + 清理 + prep_ack）；
            # 不发 session_closed——服务端已按取消把 attempt 收口为 prep_failed，
            # 再回会话关闭会让 finish_agent_session 把 prep_failed 倒写成 stopped。
            if attempt_id is not None and attempt_id != prep.get('attempt_id'):
                # 旧 attempt 的 stop 不得取消当前 attempt（旧回执一律失效）
                logger.info(f'忽略旧 attempt 的 stop_session: session={session_id}, '
                            f'target={attempt_id}, current={prep.get("attempt_id")}')
                return
            await self._cancel_prep(
                session_id, request_seq=request_seq, reason=reason)
            return
        if self._session_id != session_id:
            if self._is_recent_prep_cleanup(session_id):
                # 前置清理已回执后补发的 stop_session：幂等忽略，不重放、不回会话关闭
                logger.info(f'前置会话清理后收到 stop_session（幂等忽略）: '
                            f'session={session_id}')
                return
            response = {'session_id': session_id, 'active': False}
            if request_seq is not None:
                response['request_seq'] = request_seq
            self._emit('session_closed', response)
            return
        browser = self._browser
        error = None
        try:
            if browser is not None:
                await self._invoke_browser(
                    browser, 'stop', timeout=self.config.stop_timeout)
        except asyncio.CancelledError:
            # 取消也必须先释放 busy 并闭合会话，否则平台侧会一直等到超时
            self._release_session(session_id)
            self._emit('session_closed', self._closed_payload(
                session_id, request_seq=request_seq, reason='cancelled'))
            raise
        except Exception as exc:
            error = self._redact(exc)
        self._release_session(session_id)
        self._emit('session_closed', self._closed_payload(
            session_id, request_seq=request_seq, reason=reason, error=error))

    def _release_session(self, session_id):
        if self._session_id != session_id:
            return
        self._browser = None
        self._session_id = None
        self._discard_step_buffer(self._step_buffer)
        prep = self._prep
        if prep is not None and prep.get('session_id') == session_id:
            self._prep = None
            self._clear_prep_secrets()

    @staticmethod
    def _closed_payload(session_id, request_seq=None, reason=None, error=None):
        response = {'session_id': session_id}
        if request_seq is not None:
            response['request_seq'] = request_seq
        if reason is not None:
            response['reason'] = reason
        if error is not None:
            response.update({
                'ok': False, 'code': 'session_stop_failed', 'message': error,
            })
        return response

    async def _shutdown_browser(self):
        browser = self._browser
        if browser is not None:
            self._browser = None
            self._session_id = None
            await self._cleanup_browser(browser)

    async def _cleanup_browser(self, browser):
        if browser is None:
            return
        try:
            await self._invoke_browser(
                browser, 'stop', timeout=self.config.stop_timeout)
        except Exception as exc:
            logger.warning('关闭本地浏览器失败: %s', self._redact(exc))

    async def _invoke_browser(self, browser, method_name, *args, **kwargs):
        method = getattr(browser, method_name)
        call = functools.partial(method, *args, **kwargs)
        if self._browser_executor is None:
            return call()
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._browser_executor, call)

    @staticmethod
    def _message_session_id(payload):
        session_id = payload.get('session_id')
        if isinstance(session_id, bool) or not isinstance(session_id, int):
            raise ValueError('消息缺少有效 session_id')
        return session_id

    def _emit(self, message_type, payload=None):
        if message_type == 'prep_progress':
            # 非关键进度按「最新状态」压缩：同一 attempt 只保留最后一条待发进度
            self._compress_prep_progress(payload)
        message = self._messages.create(message_type, payload)
        if len(self._outbound) >= self.config.outbound_buffer_size:
            if message_type in _CRITICAL_MESSAGE_TYPES:
                if not self._evict_outbound(lambda item: item['type'] == 'session_step'):
                    if not self._evict_outbound(
                            lambda item: item['type'] not in _CRITICAL_MESSAGE_TYPES):
                        self._evict_outbound(lambda item: True)
            elif message_type == 'session_step':
                if not self._evict_outbound(lambda item: item['type'] == 'session_step'):
                    if not self._evict_outbound(
                            lambda item: item['type'] not in _CRITICAL_MESSAGE_TYPES):
                        logger.warning('Agent 出站缓冲已满，丢弃新 session_step')
                        return message
            else:
                logger.warning('Agent 出站缓冲已满，丢弃非关键消息: %s', message_type)
                return message
        self._outbound.append(message)
        if self._outbound_ready is not None:
            self._outbound_ready.set()
        return message

    def _compress_prep_progress(self, payload):
        """丢弃同一 attempt 已排队的旧进度（服务端只认递增序号，无需逐条补发）。"""
        if not isinstance(payload, dict):
            return False
        session_id = payload.get('session_id')
        attempt_id = payload.get('attempt_id')
        for index in range(len(self._outbound) - 1, -1, -1):
            message = self._outbound[index]
            if message['type'] != 'prep_progress':
                continue
            queued = message.get('payload') or {}
            if queued.get('session_id') == session_id \
                    and queued.get('attempt_id') == attempt_id:
                del self._outbound[index]
                logger.debug('Agent 出站缓冲压缩旧前置进度: session=%s, seq=%s',
                             session_id, queued.get('progress_seq'))
                return True
        return False

    def _evict_outbound(self, predicate):
        for index, message in enumerate(self._outbound):
            if predicate(message):
                dropped = self._outbound[index]
                del self._outbound[index]
                logger.warning('Agent 出站缓冲已满，丢弃旧消息: %s', dropped['type'])
                return True
        return False

    async def _writer_loop(self, ws):
        while True:
            if not self._outbound:
                self._outbound_ready.clear()
                if not self._outbound:
                    await self._outbound_ready.wait()
                    continue
            message = self._outbound[0]
            await ws.send(encode_message(message))
            if self._outbound and self._outbound[0] is message:
                self._outbound.popleft()

    async def _heartbeat_loop(self):
        while True:
            await self.sleep(self.config.heartbeat_interval)
            self._emit('heartbeat', {
                'busy': self.is_busy, 'session_id': self._session_id,
            })

    def _emit_session_state(self):
        if self._session_id is None:
            # D2：新进程/无现场也必须在连上后如实播报——服务端据此对账旧会话，
            # 否则新进程心跳会让旧 recording 永久滞留（离线看门狗不再触发）
            self._emit('session_state', {'session_id': None, 'active': False})
            return
        payload = {'session_id': self._session_id,
                   'active': self._browser_is_active()}
        prep = self._prep
        if prep is not None and prep.get('session_id') == self._session_id \
                and prep.get('phase') != PREP_PHASE_RECORDING:
            # 只做非敏感对账：不含秘密/计划/变量，也不触发重新下发或重跑
            payload['preparation'] = {
                'attempt_id': prep['attempt_id'],
                'plan_fingerprint': prep['plan_fingerprint'],
                'phase': prep.get('phase') or PREP_PHASE_DISPATCHED,
                'progress_seq': prep.get('progress_seq') or 0,
                'result_pending': bool(prep.get('result_pending')),
            }
        self._emit('session_state', payload)

    def _browser_is_active(self):
        if self._browser is None:
            return False
        try:
            return bool(self._browser.is_active)
        except Exception:
            return False

    def _schedule_callback(self, callback, *args):
        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(callback, *args)
        else:
            callback(*args)

    def _on_browser_step(self, session_id, step):
        self._schedule_callback(self._queue_browser_step, session_id, step)

    def _queue_browser_step(self, session_id, step):
        if session_id != self._session_id:
            return
        if self._step_buffer is not None:
            self._step_buffer.append((session_id, step))
            return
        self._emit('session_step', {'session_id': session_id, 'step': step})

    def _release_step_buffer(self, buffer):
        """会话就绪后按原顺序补发启动期缓冲的步骤。"""
        if self._step_buffer is not buffer:
            return
        self._step_buffer = None
        for session_id, step in buffer:
            self._emit('session_step', {'session_id': session_id, 'step': step})

    def _discard_step_buffer(self, buffer):
        if self._step_buffer is not buffer:
            return
        self._step_buffer = None
        if buffer:
            logger.info('会话启动未完成，丢弃 %d 条录制步骤', len(buffer))

    def _on_browser_pick_result(self, session_id, picked):
        self._schedule_callback(self._queue_browser_pick_result, session_id, picked)

    def _queue_browser_pick_result(self, session_id, picked):
        """pick 会话点选载荷上行：仅转发本会话（pick 会话不产录制步骤）。"""
        if session_id != self._session_id:
            return
        self._emit('pick_result', {'session_id': session_id, 'picked': picked})

    def _on_browser_error(self, session_id, code, message):
        self._schedule_callback(self._queue_browser_error, session_id, code, message)

    def _queue_browser_error(self, session_id, code, message):
        if session_id != self._session_id:
            return
        prep = self._prep
        if prep is not None and prep.get('session_id') == session_id \
                and prep.get('phase') != PREP_PHASE_RECORDING:
            # 前置期间浏览器异常：由 worker 的 prep_result + prep_ack 统一收口，
            # 这里不再上报 session_error/browser_crashed（否则会与清理态竞态）
            logger.warning(f'前置期间浏览器异常（交由前置结果/清理收口）: '
                           f'session={session_id}, code={code}')
            return
        browser = self._browser
        message_type = 'browser_crashed' if code == 'browser_crashed' else 'session_error'
        self._emit(message_type, {
            'session_id': session_id,
            'code': code,
            'message': self._redact(message),
        })
        self._browser = None
        self._session_id = None
        if browser is not None:
            self._create_background_task(self._cleanup_browser(browser))

    def _on_browser_stop_requested(self, session_id):
        self._schedule_callback(self._handle_browser_stop_requested, session_id)

    def _handle_browser_stop_requested(self, session_id):
        if session_id != self._session_id:
            return
        prep = self._prep
        if prep is not None and prep.get('session_id') == session_id \
                and prep.get('phase') != PREP_PHASE_RECORDING:
            self._create_background_task(
                self._cancel_prep(session_id, reason='requested'))
            return
        self._create_background_task(self._stop_session(session_id, reason='requested'))

    def _create_background_task(self, coroutine):
        loop = self._loop
        if loop is None or not loop.is_running():
            loop = asyncio.get_running_loop()
        task = loop.create_task(coroutine)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task
