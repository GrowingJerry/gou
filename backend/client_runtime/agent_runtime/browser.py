import hashlib
import json
import logging
import queue
import shutil
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import psutil
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from .file_channel import FileChannelError

try:
    from client_runtime.public import step_executor
    from client_runtime.public import tools as tools_mod
except ImportError:  # 以 client_runtime 为 sys.path 根（pytest/脚本直跑）
    from public import step_executor
    from public import tools as tools_mod


logger = logging.getLogger(__name__)

RECORDER_JS_PATH = Path(__file__).resolve().parent.parent / 'public' / 'recorder.js'
PICKER_CHAIN_JS_PATH = Path(__file__).resolve().parent.parent / 'public' / 'selector_chain.js'
PICKER_JS_PATH = Path(__file__).resolve().parent.parent / 'public' / 'repicker.js'
DEFAULT_VIEWPORT = {'width': 1280, 'height': 720}
START_TIMEOUT = 30
ARM_TIMEOUT = 30
PICK_SESSION_KIND = 'pick'
CAPTURE_SESSION_KIND = 'capture'  # #100：登录态捕获会话（干净 context，无注入）
# 下载等待上限：与平台 AGENT_FILE_ACTION_TIMEOUT（300s）对齐，避免 Playwright 默认 30s
# 在慢速大文件上先超时，也避免与下发 timeout 语义冲突
DOWNLOAD_WAIT_TIMEOUT_MS = 300_000
# action_result 冻结错误码（DESIGN #96 §四）；文件通道内部码统一映射回该表
FILE_RESULT_CODES = frozenset({
    'file_not_found', 'download_failed', 'size_exceeded', 'upload_failed',
    'assert_failed', 'action_failed',
})

# #102：整页导航瞬态（旧 JS 上下文销毁）不是浏览器崩溃；泵循环必须跳过。
_NAVIGATION_TRANSIENT_MARKERS = (
    'execution context',
    'context was destroyed',
    'navigating and changing',
    'cannot find context',
)
_PUMP_ERROR_THRESHOLD = 10


def _is_navigation_transient(exc) -> bool:
    message = str(exc).lower()
    return any(marker in message for marker in _NAVIGATION_TRANSIENT_MARKERS)


def _is_pick_config(config):
    """批量拾取会话以 config.kind='pick' 标识；缺省/record 一律按录制会话处理。"""
    return str(config.get('kind') or '').strip().lower() == PICK_SESSION_KIND


def _is_capture_config(config):
    """#100：登录态捕获会话以 config.kind='capture' 标识（干净 context，无脚本注入）。"""
    return str(config.get('kind') or '').strip().lower() == CAPTURE_SESSION_KIND


def _is_prechain_config(config):
    """WP4：带前置链的会话以 config.pre_chain 标识（先跑链、arm 后才注入 recorder）。"""
    return isinstance(config.get('pre_chain'), dict)


def _url_origin(url) -> str:
    """origin 归一（协议+主机+端口）：同站前置之间不重复导航。"""
    try:
        parts = urlsplit(str(url or ''))
    except ValueError:
        return ''
    if not parts.scheme or not parts.netloc:
        return ''
    return f'{parts.scheme}://{parts.netloc}'


class _AgentUploadProvider:
    """前置链上传取件：经 FileChannel 取到本地临时目录，复用 tools.upload_files 目录口径。

    平台侧 ``clients/client_<pid>/files/`` 是服务端路径知识；Agent 只能按文件名换一次性
    URL 取件，取完把目录写进 tools 模块态（与 .py 脚本通路口径一致），并在会话清理时删除。
    """

    def __init__(self, channel):
        self._channel = channel
        self._dirs = []

    def prepare_upload(self, filenames=None):
        names = [str(name).strip() for name in (filenames or []) if str(name).strip()]
        if not names:
            return None
        data = self._channel.request_download_urls(names)
        missing = data.get('missing') if isinstance(data, dict) else []
        if missing:
            raise RuntimeError(f'平台文件不存在: {missing}')
        by_name = {
            str(item.get('filename')): item
            for item in (data.get('results') or [])
            if isinstance(item, dict) and item.get('filename')
        }
        temp_dir = Path(tempfile.mkdtemp(prefix='uitest-agent-upload-'))
        self._dirs.append(temp_dir)
        for name in names:
            entry = by_name.get(name)
            if entry is None or not entry.get('ok') or not entry.get('url'):
                raise RuntimeError(f'文件不可用: {name}')
            self._channel.fetch_file(name, entry['url'], str(temp_dir))
        tools_mod._FILES_DIR = temp_dir
        return temp_dir

    def cleanup(self):
        tools_mod._FILES_DIR = None
        for directory in self._dirs:
            shutil.rmtree(directory, ignore_errors=True)
        self._dirs = []


class BrowserSession:
    """在专用线程中管理一个同步 Playwright 浏览器会话。"""

    def __init__(self, on_step, on_error, on_stop_requested, allow_script=False,
                 file_channel=None):
        self._on_step = on_step
        self._on_error = on_error
        self._on_stop_requested = on_stop_requested
        self._allow_script = allow_script
        self._file_channel = file_channel
        self._on_pick_result = None
        self._on_prep_event = None
        self._element_provider = None
        self._recorder_init_registered = False
        self._recorder_cache = None
        self._armed = False
        self._armed_pages = 0
        self._lock = threading.Lock()
        self._thread = None
        self._active = False
        self._session_id = None
        self._stop_event = None
        self._commands = None

    @property
    def is_active(self):
        with self._lock:
            return self._active

    def bind_pick_result(self, callback):
        """pick 会话点选载荷上行回调（runtime 构造后注入；非 pick 会话不会触发）。"""
        self._on_pick_result = callback

    def bind_prep_events(self, callback):
        """前置链事件回调（started/progress/result/armed/cleanup）。

        可选绑定：自定义浏览器实现不支持前置链时，runtime 在启动前按能力校验拒绝，
        不会走到这里。
        """
        self._on_prep_event = callback

    def bind_element_provider(self, provider):
        """元素库回源通道（get_element/self_heal）；前置链绑定元素步骤必需。"""
        self._element_provider = provider

    def arm_recorder(self, timeout=ARM_TIMEOUT) -> dict:
        """arm：先注册 init script，再逐现有页面注入 recorder（会话级幂等）。

        重复 arm（断线重连补发/重复指令）直接返回 ``already_armed``，不重复注入；
        前置链未完成时该指令会排在命令队列里，由 worker 在链结束后处理。
        """
        with self._lock:
            if self._armed:
                return {'ok': True, 'pages': self._armed_pages, 'already_armed': True}
            if not self._active or self._commands is None:
                return {'ok': False, 'code': 'session_inactive', 'error': '浏览器会话未激活'}
            command = {
                'arm': True, 'event': threading.Event(), 'result': None, 'cancelled': False,
            }
            self._commands.put(command)
        if not command['event'].wait(timeout=timeout):
            command['cancelled'] = True
            return {'ok': False, 'code': 'timeout', 'error': '录制注入超时'}
        return command['result']

    def start(self, session_id, config) -> dict:
        config = dict(config or {})
        # #114：步骤级变量渲染上下文（服务端可选下发 param/chain/env），缺省不渲染
        render_context = config.get('render_context')
        self._render_context = render_context if isinstance(render_context, dict) else {}
        with self._lock:
            if self._active or (self._thread and self._thread.is_alive()):
                return {'ok': False, 'code': 'session_active', 'error': '浏览器会话已激活'}
            stop_event = threading.Event()
            commands = queue.Queue()
            ready_event = threading.Event()
            start_result = {'ok': False}
            worker = threading.Thread(
                target=self._worker,
                args=(session_id, config, stop_event, commands, ready_event, start_result),
                daemon=True,
                name=f'agent-browser-{session_id}',
            )
            self._session_id = session_id
            self._stop_event = stop_event
            self._commands = commands
            self._thread = worker
            self._active = True

        try:
            worker.start()
        except Exception as exc:
            with self._lock:
                self._active = False
                self._thread = None
            return {'ok': False, 'code': 'browser_crashed', 'error': str(exc)}

        if not ready_event.wait(timeout=START_TIMEOUT):
            self.stop(timeout=0)
            return {'ok': False, 'code': 'start_timeout', 'error': '浏览器会话启动超时'}
        result = dict(start_result)
        if not result.get('ok'):
            self.stop()
        return result

    def execute(self, action, timeout=15) -> dict:
        if not isinstance(action, dict):
            return {'ok': False, 'code': 'action_failed', 'error': '动作必须为字典'}
        command = {
            'action': action, 'event': threading.Event(), 'result': None, 'cancelled': False,
        }
        with self._lock:
            if not self._active or self._commands is None:
                return {'ok': False, 'code': 'session_inactive', 'error': '浏览器会话未激活'}
            self._commands.put(command)
        if not command['event'].wait(timeout=timeout):
            command['cancelled'] = True
            return {'ok': False, 'code': 'timeout', 'error': '浏览器动作执行超时'}
        return command['result']

    def capture_storage_state(self, timeout=30) -> dict:
        """#100：capture 会话导出登录态（纯内存，不落盘不写日志）。

        返回 {'ok': True, 'storage_state': {...}} 或 {'ok': False, 'code', 'error'}。
        """
        command = {
            'capture': True, 'event': threading.Event(), 'result': None, 'cancelled': False,
        }
        with self._lock:
            if not self._active or self._commands is None:
                return {'ok': False, 'code': 'session_inactive', 'error': '浏览器会话未激活'}
            self._commands.put(command)
        if not command['event'].wait(timeout=timeout):
            command['cancelled'] = True
            return {'ok': False, 'code': 'timeout', 'error': '登录态导出超时'}
        return command['result']

    def stop(self, timeout=10):
        with self._lock:
            session_id = self._session_id
            stop_event = self._stop_event
            worker = self._thread
        if stop_event is not None:
            stop_event.set()
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=timeout)
            if worker.is_alive():
                self._kill_stale_processes(session_id)

    def _worker(self, session_id, config, stop_event, commands, ready_event, start_result):
        playwright = None
        browser = None
        failure = {}
        started = False
        prechain_started = False
        armed_ok = False
        failure_lock = threading.Lock()

        def mark_crashed(message):
            if stop_event.is_set():
                return
            with failure_lock:
                if not failure:
                    failure.update({'code': 'browser_crashed', 'error': message})
            stop_event.set()

        try:
            playwright = sync_playwright().start()
            browser = playwright.chromium.launch(
                headless=False,
                args=[f'--uitest-agent-session={session_id}'],
            )
            context = browser.new_context(
                viewport=config.get('viewport') or dict(DEFAULT_VIEWPORT),
                ignore_https_errors=bool(config.get('ignore_https_errors')),
            )
            self._inject_storage_state(
                context, config.get('auth_storage_state'), session_id)
            pick = _is_pick_config(config)
            capture = _is_capture_config(config)
            prechain = config.get('pre_chain') if _is_prechain_config(config) else None
            if pick:
                # pick 会话不产录制步骤：只注入定位链公共件 + picker（与 repair 拾取同源文件）
                for script_path in (PICKER_CHAIN_JS_PATH, PICKER_JS_PATH):
                    context.add_init_script(script_path.read_text(encoding='utf-8'))
            elif capture:
                # #100：capture 会话是人工登录用的干净 context，不注入任何脚本
                pass
            elif prechain is None:
                context.add_init_script(RECORDER_JS_PATH.read_text(encoding='utf-8'))
            # 前置模式：recorder 等 arm 后才注册/注入，前置步骤不得进入主录制流
            self._expose_callbacks(context, session_id, stop_event, pick=pick,
                                   capture=capture)

            page = context.new_page()
            page.on('crash', lambda *_: mark_crashed('页面已崩溃'))
            browser.on('disconnected', lambda *_: mark_crashed('浏览器已断开连接'))
            host = config.get('host')

            if prechain is not None:
                prechain_started = True
                if stop_event.is_set():
                    start_result.update({
                        'ok': False, 'code': 'session_inactive',
                        'error': '浏览器会话已停止',
                    })
                    ready_event.set()
                else:
                    started = True
                    start_result['ok'] = True
                    start_result['preparing'] = True
                    ready_event.set()
                    logger.info(f'Agent 浏览器会话已就绪，开始执行前置链: '
                                f'session={session_id}, '
                                f'entries={len(prechain.get("entries") or [])}')
                    armed_ok = self._run_prechain_phase(
                        session_id, context, page, prechain, commands, stop_event,
                        mark_crashed)
                    if armed_ok:
                        self._pump_loop(session_id, page, browser, commands,
                                        stop_event, mark_crashed)
                return

            if host:
                page.goto(host, wait_until='networkidle')

            if stop_event.is_set():
                start_result.update({
                    'ok': False, 'code': 'session_inactive', 'error': '浏览器会话已停止',
                })
            else:
                started = True
                start_result['ok'] = True
                logger.info(f'Agent 浏览器会话已启动: session={session_id}')
            ready_event.set()

            self._pump_loop(session_id, page, browser, commands, stop_event,
                            mark_crashed)
        except Exception as exc:
            logger.error(f'Agent 浏览器会话异常: session={session_id}, error={exc}')
            if not ready_event.is_set():
                start_result.update({
                    'ok': False, 'code': 'browser_crashed', 'error': str(exc),
                })
            mark_crashed(str(exc))
            ready_event.set()
        finally:
            ready_event.set()
            try:
                if browser is not None:
                    browser.close()
            except Exception:
                pass
            try:
                if playwright is not None:
                    playwright.stop()
            except Exception:
                pass
            if prechain_started and not armed_ok:
                # 前置未进入录制：本机浏览器已关闭、上传临时目录已清 → 回报清理态
                # （真正 cleaned；浏览器崩溃按 lost，不谎称正常关闭）
                self._emit_prep(session_id, 'cleanup', {
                    'cleanup_state': 'lost' if failure else 'cleaned',
                    'reason': failure.get('code') if failure else 'stopped',
                })

            pending = []
            with self._lock:
                self._active = False
                while True:
                    try:
                        pending.append(commands.get_nowait())
                    except queue.Empty:
                        break
            for command in pending:
                command['result'] = {
                    'ok': False,
                    'code': failure.get('code', 'session_inactive'),
                    'error': failure.get('error', '浏览器会话已停止'),
                }
                command['event'].set()
            if failure and started:
                # 启动失败只由 runtime 依据 start 返回值发带 request_seq 的 session_error，
                # 避免无 request_seq 的 browser_crashed 与 session_error 竞态。
                self._emit_error(session_id, failure['code'], failure['error'])
            logger.info(f'Agent 浏览器会话已退出: session={session_id}')

    # ---- 泵循环（录制期：只在同步调用里泵送 Playwright 事件） ----

    def _pump_loop(self, session_id, page, browser, commands, stop_event, mark_crashed):
        consecutive_errors = 0
        while not stop_event.is_set():
            try:
                page.evaluate('void 0')
            except Exception as exc:
                # #102：导航瞬态（整页跳转销毁旧上下文）跳过，不下崩溃结论
                if _is_navigation_transient(exc):
                    logger.debug(f'Agent 泵循环跳过导航瞬态异常: session={session_id}, error={exc}')
                    stop_event.wait(0.05)
                    continue
                crashed = self._is_crash_exception(exc)
                if not crashed:
                    try:
                        crashed = page.is_closed() is True
                    except Exception:
                        pass
                if not crashed:
                    try:
                        crashed = browser.is_connected() is False
                    except Exception:
                        pass
                if crashed:
                    mark_crashed(str(exc))
                    break
                consecutive_errors += 1
                if consecutive_errors >= _PUMP_ERROR_THRESHOLD:
                    mark_crashed(
                        f'页面连续 {consecutive_errors} 次异常，判定失联: {exc}')
                    break
                stop_event.wait(0.05)
                continue
            consecutive_errors = 0
            if stop_event.is_set():
                break
            page = self._run_next_command(browser, page, commands, mark_crashed) or page
            stop_event.wait(0.05)

    # ---- 前置链（WP4：同一 context 原地执行，arm 后才注入 recorder） ----

    def _run_prechain_phase(self, session_id, context, page, plan, commands,
                            stop_event, mark_crashed):
        """前置链 → 等 arm → 注入 recorder；返回是否进入录制。

        成功才 emit ``result(ok=True)``，再由服务端下发 ``arm_recorder``；取消时不上报
        结果（服务端已条件写取消），只由 worker 收口 ``cleanup``。
        """
        entries = plan.get('entries') or []
        self._emit_prep(session_id, 'started', {
            'total': len(entries), 'estimated_ms': plan.get('estimated_ms')})
        outcome = self._execute_prechain(session_id, context, page, plan, stop_event)
        if not outcome.get('ok'):
            error = outcome.get('error') or {}
            cancelled = stop_event.is_set() and error.get('category') == 'cancelled'
            if not cancelled:
                self._emit_prep(session_id, 'result', {'ok': False, 'error': error})
            return False
        self._emit_prep(session_id, 'result', {
            'ok': True, 'chain_vars': outcome.get('chain_vars') or {}})
        state = self._await_arm(session_id, context, commands, stop_event, plan)
        if state != 'armed':
            logger.info(f'前置链已完成但未进入录制（{state}）: session={session_id}')
            return False
        logger.info(f'前置链完成并已注入 recorder: session={session_id}, '
                    f'pages={self._armed_pages}')
        self._emit_prep(session_id, 'armed', {'pages': self._armed_pages})
        return True

    def _execute_prechain(self, session_id, context, page, plan, stop_event):
        """按序执行整链（共享执行核 step_executor）；返回 ``{ok, page, error, chain_vars}``。

        与本地前置同口径：首个前置必导航、后续仅 origin 变化才导航（保留终点页现场）；
        登录态按前置自身注入；对话框期望队列按条目安装/注销；等待步按分片检查取消与
        总预算。chain/extract 变量只在本线程内存累积，随结果一次性上行。
        """
        entries = plan.get('entries') or []
        total = len(entries)
        blocked = self._prechain_capability_error(entries)
        if blocked is not None:
            return {'ok': False, 'page': page, 'error': blocked}
        deadline = self._prep_deadline(plan)
        chain_vars = {}
        ctx = step_executor.ActionContext(
            page, element_provider=self._element_provider,
            deadline=deadline, stop_event=stop_event,
            render_context={'chain_vars': chain_vars, 'chain_generate': True})
        upload_provider = None
        if self._file_channel is not None:
            upload_provider = _AgentUploadProvider(self._file_channel)
            ctx.file_provider = upload_provider
        completed = []
        progress_seq = 0
        fallback_host = plan.get('host') or ''
        try:
            for index, entry in enumerate(entries):
                if stop_event.is_set():
                    return self._prep_failure(ctx, 'cancelled', '用户中止前置预备', entry)
                progress_seq += 1
                self._emit_prep(session_id, 'progress', {
                    'progress_seq': progress_seq, 'current_index': index,
                    'current_case_id': entry.get('case_id'),
                    'completed': list(completed)})
                if entry.get('error'):
                    return self._prep_failure(
                        ctx, 'locator', str(entry['error']), entry)
                ctx.secrets = entry.get('secrets') or {}

                # 登录态：每个前置按自身解析注入（失败按未注入继续，同本地口径）
                if entry.get('storage_state'):
                    try:
                        self._inject_storage_state(
                            context, entry['storage_state'], session_id)
                    except Exception as exc:
                        logger.warning(f'前置用例 {entry.get("case_id")} 登录态注入失败'
                                       f'（忽略）: {type(exc).__name__}')

                target_host = (entry.get('host') or fallback_host or '').strip()
                if target_host:
                    same_origin = _url_origin(getattr(ctx.page, 'url', '')) == \
                        _url_origin(target_host)
                    if index == 0 or not same_origin:
                        remaining_ms = 30000
                        if deadline is not None:
                            remaining_ms = max(
                                1000, int((deadline - time.monotonic()) * 1000))
                        try:
                            ctx.page.goto(target_host, wait_until='domcontentloaded',
                                          timeout=min(30000, remaining_ms))
                        except Exception as exc:
                            return self._prep_failure(
                                ctx, 'navigation',
                                f'前置页面打开失败（{target_host}）: {exc}', entry)

                steps = entry.get('steps') or []
                handler = None
                current_step = None
                try:
                    handler = self._install_prep_dialogs(ctx.page, steps)
                    for step in steps:
                        # 先记录当前步再判中止/超时：留痕必须指向真正未完成的步骤
                        current_step = step
                        if stop_event.is_set():
                            return self._prep_failure(
                                ctx, 'cancelled', '用户中止前置预备', entry, current_step)
                        if deadline is not None and time.monotonic() > deadline:
                            return self._prep_failure(
                                ctx, 'timeout', '前置链执行超时', entry, current_step)
                        step_executor.execute_step(ctx, step)
                except TimeoutError:
                    return self._prep_failure(
                        ctx, 'timeout', '前置链执行超时', entry, current_step)
                except Exception as exc:
                    return self._prep_failure(
                        ctx, step_executor.error_category(exc),
                        str(exc) or exc.__class__.__name__, entry, current_step)
                finally:
                    self._remove_prep_dialogs(ctx.page, handler)

                completed.append(entry.get('case_id'))
                progress_seq += 1
                self._emit_prep(session_id, 'progress', {
                    'progress_seq': progress_seq, 'current_index': index + 1,
                    'current_case_id': None, 'completed': list(completed)})

            return {'ok': True, 'page': ctx.page, 'chain_vars': dict(chain_vars)}
        finally:
            if upload_provider is not None:
                upload_provider.cleanup()

    def _await_arm(self, session_id, context, commands, stop_event, plan):
        """等 arm 指令（链已结束）：只接受 arm，其它指令按「前置未完成」明确拒绝。"""
        deadline = self._prep_deadline(plan)
        while not stop_event.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                return 'timeout'
            try:
                command = commands.get(timeout=0.2)
            except queue.Empty:
                continue
            if command.get('cancelled'):
                continue
            if command.get('arm'):
                result = self._apply_recorder_arm(context)
                command['result'] = result
                command['event'].set()
                return 'armed' if result.get('ok') else 'failed'
            command['result'] = {
                'ok': False, 'code': 'session_preparing',
                'error': '前置未完成，浏览器动作暂不可执行',
            }
            command['event'].set()
        return 'stopped'

    def _apply_recorder_arm(self, context) -> dict:
        """先 add_init_script（覆盖后续新文档），再逐现有 page evaluate（幂等标记防重复）。"""
        source = self._recorder_source()
        if not source:
            return {'ok': False, 'code': 'arm_failed',
                    'error': 'recorder.js 不存在，无法注入录制能力'}
        if not self._recorder_init_registered:
            try:
                context.add_init_script(source)
            except Exception as exc:
                return {'ok': False, 'code': 'arm_failed',
                        'error': f'注册录制脚本失败: {type(exc).__name__}'}
            self._recorder_init_registered = True
        injected = 0
        try:
            pages = list(context.pages)
        except Exception as exc:
            return {'ok': False, 'code': 'arm_failed',
                    'error': f'读取现有页面失败: {type(exc).__name__}'}
        for target in pages:
            try:
                target.evaluate(source)
            except Exception as exc:
                # 任一现有页注入失败不得谎称 armed（不刷新补救，交由失败清理）
                return {'ok': False, 'code': 'arm_failed',
                        'error': f'第 {injected + 1} 个页面注入录制脚本失败: '
                                 f'{type(exc).__name__}'}
            injected += 1
        with self._lock:
            self._armed = True
            self._armed_pages = injected
        return {'ok': True, 'pages': injected}

    def _recorder_source(self):
        if self._recorder_cache is None:
            try:
                self._recorder_cache = RECORDER_JS_PATH.read_text(encoding='utf-8')
            except OSError:
                self._recorder_cache = ''
        return self._recorder_cache

    @staticmethod
    def _prep_deadline(plan):
        """attempt 截止时间（wall clock ISO→epoch 由 runtime 换算）→ monotonic 预算。"""
        deadline_ts = plan.get('deadline_ts')
        if isinstance(deadline_ts, bool) or not isinstance(deadline_ts, (int, float)):
            return None
        return time.monotonic() + max(0.0, float(deadline_ts) - time.time())

    def _prechain_capability_error(self, entries):
        """执行前能力自检：缺元素通道/文件通道时给清晰受阻错误，不做静默降级。

        runtime 已在下发前校验一次；这里兜住直接调用 BrowserSession 的路径（测试/调试），
        保证绑定元素步骤不会被当成内联定位、上传步骤不会因目录未推导而报歧义错误。
        """
        needs_element = any(
            isinstance(step, dict) and step.get('element_id') is not None
            for entry in entries for step in (entry.get('steps') or []))
        if needs_element and self._element_provider is None:
            return {
                'code': 'element_provider_unavailable', 'category': 'protocol',
                'message': '前置链含元素库步骤，但未配置元素通道（element_provider）',
            }
        needs_file = any(
            isinstance(step, dict) and step.get('action') == 'upload'
            for entry in entries for step in (entry.get('steps') or []))
        if needs_file and self._file_channel is None:
            return {
                'code': 'file_channel_unavailable', 'category': 'protocol',
                'message': '前置链含上传步骤，但当前会话未配置文件通道（file_channel）',
            }
        return None

    @staticmethod
    def _prep_failure(ctx, category, message, entry, step=None):
        text = ' '.join(str(message or '').split())[:300]
        error = {'code': category, 'category': category, 'message': text}
        case_id = (entry or {}).get('case_id')
        if isinstance(case_id, int) and not isinstance(case_id, bool):
            error['case_id'] = case_id
        seq = (step or {}).get('seq') if isinstance(step, dict) else None
        if isinstance(seq, int) and not isinstance(seq, bool):
            error['step_seq'] = seq
        return {'ok': False, 'page': ctx.page, 'error': error}

    @staticmethod
    def _install_prep_dialogs(page, steps):
        """前置条目对话框期望队列（与本地 _install_pre_dialogs 同口径，链结束注销）。"""
        expectations = step_executor.dialog_expectations_of(steps)
        if not expectations:
            return None
        pending = list(expectations)

        def handler(dialog):
            if not pending:
                try:
                    dialog.dismiss()
                except Exception:
                    pass
                return
            exp = pending.pop(0)
            try:
                if exp.get('action') == 'dismiss':
                    dialog.dismiss()
                else:
                    dialog.accept(exp.get('prompt_text') or None)
            except Exception as exc:
                raise RuntimeError(
                    f'对话框处理失败（应有 {exp.get("type")} 未弹出或已变化）: {exc}')

        page.on('dialog', handler)
        return handler

    @staticmethod
    def _remove_prep_dialogs(page, handler):
        if handler is None:
            return
        try:
            page.remove_listener('dialog', handler)
        except Exception as exc:
            logger.debug(f'注销前置对话框处理器失败（忽略）: {exc}')

    def _emit_prep(self, session_id, event, payload):
        callback = self._on_prep_event
        if callback is None:
            logger.debug(f'Agent 前置事件无上行回调（丢弃）: session={session_id}, '
                         f'event={event}')
            return
        try:
            callback(session_id, event, dict(payload or {}))
        except Exception as exc:
            logger.error(f'Agent 前置事件回调失败: session={session_id}, '
                         f'event={event}, error={type(exc).__name__}')

    def _expose_callbacks(self, context, session_id, stop_event, pick=False, capture=False):
        tab_lock = threading.Lock()
        tab_pages = {}
        next_tab = [1]

        def register_page(new_page):
            if new_page is None:
                return
            with tab_lock:
                if new_page in tab_pages:
                    return
                tab_pages[new_page] = f'tab_{next_tab[0]}'
                next_tab[0] += 1

        def tab_id_of(page):
            if page is None:
                return 'tab_1'
            with tab_lock:
                if page not in tab_pages:
                    tab_pages[page] = f'tab_{next_tab[0]}'
                    next_tab[0] += 1
                return tab_pages[page]

        def save_step(source, step):
            try:
                if isinstance(step, str):
                    step = json.loads(step)
                if not isinstance(step, dict):
                    raise ValueError('录制步骤必须为字典')
                tab_id = tab_id_of((source or {}).get('page'))
                extra = step.get('extra')
                if not isinstance(extra, dict):
                    extra = {}
                    step['extra'] = extra
                extra['tab_id'] = tab_id
                self._on_step(session_id, step)
            except Exception as exc:
                logger.error(f'Agent 录制步骤回调失败: session={session_id}, error={exc}')

        def log_info(message):
            logger.info(f'[JS recorder] {message}')

        def pick_picked(source, payload):
            try:
                data = json.loads(payload) if isinstance(payload, str) else payload
            except (TypeError, ValueError):
                logger.warning(f'Agent 拾取载荷不是合法 JSON（忽略）: session={session_id}')
                return
            if not isinstance(data, dict):
                logger.warning(f'Agent 拾取载荷格式无效（忽略）: session={session_id}')
                return
            logger.info(f"Agent 拾取会话收到点选: session={session_id}, "
                        f"{data.get('method')}={str(data.get('value'))[:80]}")
            self._emit_pick_result(session_id, data)

        notify_lock = threading.Lock()
        notified = []

        def notify_stop():
            with notify_lock:
                if notified:
                    return
                notified.append(True)
            logger.info(f'JS 端请求停止 Agent 会话: session={session_id}')
            stop_event.set()
            threading.Thread(
                target=self._emit_stop_requested,
                args=(session_id,),
                daemon=True,
                name=f'agent-browser-stop-{session_id}',
            ).start()

        context.on('page', register_page)
        if pick:
            # pick 会话不产录制步骤：不注册 saveStep，只回传点选载荷
            context.expose_binding('__repickPicked', pick_picked)
        elif capture:
            # #100：capture 会话不注册任何业务 binding（人工登录不需要回传通道）
            pass
        else:
            context.expose_binding('saveStep', save_step)
        context.expose_function('logInfo', log_info)
        context.expose_function('__notifyStop', notify_stop)

    def _run_next_command(self, browser, page, commands, mark_crashed):
        try:
            command = commands.get_nowait()
        except queue.Empty:
            return
        if command['cancelled']:
            command['result'] = {
                'ok': False, 'code': 'timeout', 'error': '浏览器动作执行超时',
            }
            command['event'].set()
            return
        if command.get('capture'):
            # #100：capture 会话导出登录态（纯内存返回，不落盘不写日志）
            try:
                command['result'] = {
                    'ok': True, 'storage_state': page.context.storage_state(),
                }
            except Exception as exc:
                command['result'] = {
                    'ok': False, 'code': 'action_failed', 'error': str(exc),
                }
            finally:
                command['event'].set()
            return None
        # switch_tab 结果携带切换后的 Page（_next_page），须在唤醒调用方前摘除：
        # 该对象不可 JSON 序列化，流入 action_result 会让上行载荷编码失败
        next_page = None
        try:
            result = self._perform_action(page, command['action'])
            if isinstance(result, dict):
                next_page = result.pop('_next_page', None)
            command['result'] = result
        except Exception as exc:
            crashed = self._is_crash_exception(exc)
            if not crashed:
                try:
                    crashed = page.is_closed() is True
                except Exception:
                    pass
            if not crashed:
                try:
                    crashed = browser.is_connected() is False
                except Exception:
                    pass
            if crashed:
                mark_crashed(str(exc))
            command['result'] = {
                'ok': False,
                'code': 'browser_crashed' if crashed else 'action_failed',
                'error': str(exc),
            }
            if not crashed:
                logger.warning(f'Agent 浏览器动作执行失败: {exc}')
        finally:
            command['event'].set()
        return next_page

    _RENDER_ACTION_KEYS = ('input_value', 'expected', 'text', 'input', 'value',
                           'target', 'url', 'target_value', 'attribute', 'operator')

    def _render_action(self, action):
        """#114：Agent 步骤分发前对可渲染字段做三域渲染（param/chain/env/rand）。

        上下文来自会话 config.render_context（服务端可选下发）；未下发时零改动透传。
        缺链变量/环境变量按渲染函数显式抛错，保持「不静默空串」口径。
        """
        ctx = getattr(self, '_render_context', None)
        if not ctx:
            return action
        chain_vars = ctx.get('chain_vars') if isinstance(ctx.get('chain_vars'), dict) else {}
        group = ctx.get('param') if isinstance(ctx.get('param'), dict) else {}
        env = ctx.get('env') if isinstance(ctx.get('env'), dict) else {}
        chain_generate = bool(ctx.get('chain_generate'))
        rendered = dict(action)
        target_extra = rendered.get('extra') if isinstance(rendered.get('extra'), dict) else {}
        for key in self._RENDER_ACTION_KEYS:
            in_extra = key in ('target_value', 'attribute', 'operator')
            source = target_extra if in_extra else rendered
            value = source.get(key)
            if not isinstance(value, str) or '{{' not in value:
                continue
            rendered_value, _, _ = tools_mod.render_variables(
                value, group, chain_vars, chain_generate, env)
            if in_extra:
                target_extra = dict(target_extra)
                target_extra[key] = rendered_value
            else:
                rendered[key] = rendered_value
        if target_extra and target_extra is not action.get('extra'):
            rendered['extra'] = target_extra
        return rendered

    def _perform_action(self, page, action):
        action = self._render_action(action)
        name = action.get('action') or action.get('type') or action.get('name')
        name = str(name or '').strip().lower().replace('-', '_')
        if name == 'click':
            self._element(page, action).click()
        elif name == 'dblclick':
            self._element(page, action).dblclick()
        elif name == 'contextmenu':
            self._element(page, action).click(button='right')
        elif name in ('select_option', 'select'):
            # #109：原生 select 选择（label 优先、extra.option_value 兜底）
            extra = action.get('extra') if isinstance(action.get('extra'), dict) else {}
            tools_mod.select_option_smart(
                self._element(page, action),
                self._input_value(action),
                extra.get('option_value'),
            )
        elif name in ('fill', 'input'):
            locator = self._element(page, action)
            # #109 存量兼容：早期 select 被录成 input（input_value=option value），
            # fill() 遇 select 必抛错——探 tagName 后转 select_option（label 先、value 后）
            if self._is_select(locator):
                tools_mod.select_option_smart(locator, self._input_value(action), None)
            else:
                locator.fill(self._input_value(action))
        elif name == 'open':
            url = action.get('url') or action.get('value') or action.get('target')
            if not url:
                raise ValueError('open 缺少 url')
            page.goto(url)
        elif name == 'goto':
            url = action.get('url') or action.get('host') or action.get('target') or action.get('value')
            if not url:
                raise ValueError('goto 缺少 url')
            kwargs = {'wait_until': action['wait_until']} if action.get('wait_until') else {}
            page.goto(url, **kwargs)
        elif name in ('press_key', 'key_press'):
            # 录制步骤把键名放在 extra.key，value 是焦点元素定位值；
            # #108：extra.press_count 连按次数（录制侧 1s 窗口合并）
            extra = action.get('extra')
            key = extra.get('key') if isinstance(extra, dict) else None
            key = key or action.get('key') or action.get('value') or action.get('target')
            if not key:
                raise ValueError('press_key 缺少 key')
            try:
                times = max(1, int((extra or {}).get('press_count') or 1))
            except (TypeError, ValueError):
                times = 1
            locator = self._locator(page, action) if self._has_locator(action) else None
            for _ in range(times):
                if locator is not None:
                    locator.press(key)
                else:
                    page.keyboard.press(key)
        elif name == 'scroll':
            delta = self._scroll_delta(action)
            if self._is_window_scroll(action):
                page.mouse.wheel(0, delta)
            else:
                self._locator(page, action).evaluate(
                    '(element, delta) => element.scrollBy(0, delta)', delta)
        elif name == 'hover':
            self._element(page, action).hover()
        elif name in ('wait', 'sleep'):
            page.wait_for_timeout(self._wait_milliseconds(action))
        elif name in ('evaluate', 'script'):
            if not self._allow_script:
                return {
                    'ok': False,
                    'code': 'script_not_allowed',
                    'error': '当前会话禁止执行 evaluate/script 动作',
                }
            script = action.get('script') or action.get('expression') or action.get('value') or action.get('target')
            if not script:
                raise ValueError('evaluate 缺少 script')
            if 'arg' in action:
                result = page.evaluate(script, action['arg'])
            elif 'args' in action:
                result = page.evaluate(script, action['args'])
            else:
                result = page.evaluate(script)
            return {'ok': True, 'result': result}
        elif name in ('assert_text', 'assert_visible', 'assert_count', 'assert_hidden',
                      'assert_attribute', 'assert_url', 'assert_title'):
            # 与本地执行器同源（tools.assert_*）：frame_chain/locators 随 elem 字典传递；
            # 断言失败不中断会话，统一按业务失败收口为 assert_failed
            elem = self._element_dict(action)
            extra = action.get('extra') if isinstance(action.get('extra'), dict) else {}
            try:
                if name == 'assert_text':
                    expected = self._assert_expected(action)
                    if not expected:
                        raise ValueError('assert_text 缺少期望文本')
                    tools_mod.assert_text(page, elem, expected)
                elif name == 'assert_visible':
                    tools_mod.assert_visible(page, elem)
                elif name == 'assert_hidden':
                    tools_mod.assert_hidden(page, elem)
                elif name == 'assert_attribute':
                    expected = self._assert_expected(action)
                    if not str(extra.get('attribute') or '').strip():
                        raise ValueError('assert_attribute 缺少属性名（extra.attribute）')
                    tools_mod.assert_attribute(page, elem, expected)
                elif name in ('assert_url', 'assert_title'):
                    expected = self._assert_expected(action)
                    if not expected:
                        raise ValueError(f'{name} 缺少期望值')
                    fn = tools_mod.assert_url if name == 'assert_url' else tools_mod.assert_title
                    fn(page, expected, operator=extra.get('operator') or 'contains', elem=elem)
                else:
                    expected = self._assert_expected(action)
                    try:
                        expected = int(expected)
                    except (TypeError, ValueError):
                        expected = 1
                    tools_mod.assert_count(page, elem, expected)
            except AssertionError as exc:
                message = str(exc) or '断言失败'
                return {
                    'ok': False, 'code': 'assert_failed',
                    'error': message, 'message': message,
                }
        elif name == 'drag':
            extra = action.get('extra') if isinstance(action.get('extra'), dict) else {}
            target_value = extra.get('target_value') or action.get('target_value') or ''
            if not target_value:
                raise ValueError('drag 缺少目标元素')
            target = {
                'method': extra.get('target_method') or action.get('target_method') or 'css selector',
                'value': target_value,
                'elem_index': extra.get('target_elem_index',
                                        action.get('target_elem_index')) or 0,
            }
            # 终点在 iframe 内：target_frame_chain 并入终点 dict（find_element 逐层进入）
            target_frame_chain = (extra.get('target_frame_chain')
                                  or action.get('target_frame_chain'))
            if target_frame_chain:
                target['frame_chain'] = target_frame_chain
            drop_position = extra.get('drop_position') or action.get('drop_position')
            tools_mod.drag_element(page, self._element_dict(action), target, drop_position)
        elif name == 'switch_tab':
            extra = action.get('extra') if isinstance(action.get('extra'), dict) else {}
            tab_id = extra.get('tab_id') or action.get('tab_id') or 'tab_1'
            return {'ok': True, '_next_page': tools_mod.switch_tab(page, tab_id)}
        elif name == 'upload':
            return self._upload_files(page, action)
        elif name == 'download':
            return self._download_file(page, action)
        elif name == 'dialog':
            # 不支持的动作统一走专用错误码：dialog 依赖 debug 会话期望队列（见 #93）
            message = 'dialog 动作暂不支持：依赖 debug 会话的 dialog 期望队列（见 #93）'
            return {
                'ok': False, 'code': 'action_not_supported',
                'error': message, 'message': message,
            }
        else:
            # 未知动作同样按「不支持」收口，避免落到通用 action_failed 掩盖真实原因
            message = f'不支持的浏览器动作: {name!r}'
            return {
                'ok': False, 'code': 'action_not_supported',
                'error': message, 'message': message,
            }
        return {'ok': True}

    def _upload_files(self, page, action):
        channel = self._file_channel
        if channel is None:
            return self._file_channel_unavailable('upload')
        filenames = self._upload_filenames(action)
        if not filenames:
            raise ValueError('upload 缺少文件名（extra.filenames 或 input_value）')
        try:
            data = channel.request_download_urls(filenames)
            results = data.get('results') if isinstance(data, dict) else []
            missing = data.get('missing') if isinstance(data, dict) else []
            if missing:
                return {
                    'ok': False, 'code': 'file_not_found',
                    'error': f'平台文件不存在: {missing}',
                    'message': f'平台文件不存在: {missing}',
                    'missing': [str(name) for name in missing],
                }
            by_name = {
                str(item.get('filename')): item
                for item in results or []
                if isinstance(item, dict) and item.get('filename')
            }
            with tempfile.TemporaryDirectory(prefix='uitest-agent-upload-') as temp_dir:
                paths = []
                for filename in filenames:
                    entry = by_name.get(filename)
                    if entry is None or not entry.get('ok') or not entry.get('url'):
                        message = (entry or {}).get('message') or f'文件不可用: {filename}'
                        code = (entry or {}).get('code') or 'download_failed'
                        return self._file_failure(
                            code, message, fallback='download_failed')
                    fetched = channel.fetch_file(filename, entry['url'], temp_dir)
                    paths.append(str(fetched['path']))
                self._element(page, action).set_input_files(
                    paths if len(paths) > 1 else paths[0])
        except FileChannelError as exc:
            return self._file_failure(exc.code, exc.message, fallback='download_failed')
        return {'ok': True, 'uploaded': filenames}

    def _download_file(self, page, action):
        channel = self._file_channel
        if channel is None:
            return self._file_channel_unavailable('download')
        extra = action.get('extra') if isinstance(action.get('extra'), dict) else {}
        expected = str(extra.get('filename') or action.get('input_value') or '').strip()
        if not expected:
            raise ValueError('download 缺少文件名（extra.filename 或 input_value）')
        try:
            with page.expect_download(timeout=DOWNLOAD_WAIT_TIMEOUT_MS) as download_info:
                self._element(page, action).click()
        except PlaywrightTimeoutError as exc:
            # 与本地 download_and_assert 的「超时按失败」对齐；显式 300s 避免默认 30s 先死
            return self._file_failure(
                'download_failed',
                f'下载超时（{DOWNLOAD_WAIT_TIMEOUT_MS // 1000}s）: {exc}')
        download = download_info.value
        actual = download.suggested_filename or ''
        with tempfile.TemporaryDirectory(prefix='uitest-agent-download-') as temp_dir:
            target = Path(temp_dir) / (Path(actual).name or 'download.bin')
            download.save_as(str(target))
            size = target.stat().st_size
            digest = self._sha256_file(target)
            reference_size = 0
            try:
                reference_size = int(extra.get('size') or 0)
            except (TypeError, ValueError):
                reference_size = 0
            warnings = []
            if reference_size and reference_size != size:
                warnings.append(
                    f'下载文件大小与录制参考值不同：录制 {reference_size}，实际 {size}（仅警告）')
            limit = getattr(channel, 'max_file_bytes', 0) or 0
            if limit and size > limit:
                # 超限只回传元数据：步骤仍判成功，附 size_exceeded 标注（DESIGN #96 §三）
                artifact = self._report_skipped_artifact(
                    channel, actual, size, digest)
                message = f'下载文件超过大小限制: {size} > {limit}'
                artifact_ref = self._artifact_ref(artifact)
                result = {
                    'ok': True, 'code': 'size_exceeded', 'message': message,
                    'filename': actual, 'size': size,
                    'sha256': digest, 'skipped': True,
                    'artifact': self._artifact_payload(
                        actual, size, digest, artifact_ref,
                        skipped=True, reason='size_exceeded'),
                    'warnings': warnings,
                }
                if artifact_ref is not None:
                    result['artifact_ref'] = artifact_ref
                return result
            if expected and actual != expected:
                # 文件名不符：步骤失败，但元数据（实际文件名）仍回传，便于报告追溯
                artifact = self._report_skipped_artifact(
                    channel, actual, size, digest, reason='assert_mismatch')
                message = f'下载文件名不符: 期望 {expected}，实际 {actual}'
                artifact_ref = self._artifact_ref(artifact)
                result = {
                    'ok': False, 'code': 'assert_failed', 'error': message,
                    'message': message, 'filename_actual': actual,
                    'artifact': self._artifact_payload(
                        actual, size, digest, artifact_ref,
                        skipped=True, reason='assert_mismatch'),
                }
                if artifact_ref is not None:
                    result['artifact_ref'] = artifact_ref
                return result
            try:
                artifact = channel.upload_artifact(
                    target, actual, session_id=self._session_id,
                    size=size, sha256=digest)
            except FileChannelError as exc:
                return self._file_failure(
                    exc.code, exc.message, fallback='upload_failed')
        artifact_ref = self._artifact_ref(artifact)
        result = {
            'ok': True, 'filename': actual, 'size': size, 'sha256': digest,
            'artifact': self._artifact_payload(actual, size, digest, artifact_ref),
            'warnings': warnings,
        }
        if artifact_ref is not None:
            result['artifact_ref'] = artifact_ref
        return result

    def _report_skipped_artifact(self, channel, filename, size, digest,
                                 reason='size_exceeded'):
        try:
            return channel.upload_artifact(
                None, filename, session_id=self._session_id, size=size,
                sha256=digest, skipped=True, reason=reason)
        except Exception as exc:
            # 超限文件不回传内容；元数据回传失败不改变 size_exceeded 主结果
            logger.warning(f'Agent 下载超限元数据回传失败: session={self._session_id}, '
                           f'error={type(exc).__name__}')
            return None

    @staticmethod
    def _upload_filenames(action):
        extra = action.get('extra') if isinstance(action.get('extra'), dict) else {}
        raw = extra.get('filenames')
        if not raw:
            raw = action.get('input_value')
        if isinstance(raw, str):
            return [name.strip() for name in raw.replace('，', ',').split(',')
                    if name.strip()]
        if isinstance(raw, (list, tuple)):
            return [str(name).strip() for name in raw if str(name).strip()]
        return []

    @staticmethod
    def _file_channel_unavailable(name):
        message = f'{name} 动作暂不支持：当前会话未配置文件通道'
        return {
            'ok': False, 'code': 'action_not_supported',
            'error': message, 'message': message,
        }

    @staticmethod
    def _file_failure(code, message, fallback='download_failed'):
        message = str(message or '文件通道操作失败')
        raw = str(code or '')
        normalized = raw if raw in FILE_RESULT_CODES else fallback
        result = {
            'ok': False, 'code': normalized, 'error': message, 'message': message,
        }
        if raw and raw != normalized:
            # 保留内部精确原因（如 link_expired/auth_failed），不越出 action_result 冻结码表
            result['reason'] = raw
        return result

    @staticmethod
    def _sha256_file(path):
        digest = hashlib.sha256()
        with open(path, 'rb') as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _artifact_payload(filename, size, digest, artifact_ref=None, skipped=False,
                          reason=''):
        return {
            'filename': filename,
            'size': size,
            'sha256': digest,
            'artifact_ref': artifact_ref or '',
            'skipped': bool(skipped),
            'reason': reason,
        }

    @staticmethod
    def _artifact_ref(artifact):
        if not isinstance(artifact, dict):
            return None
        nested = artifact.get('artifact')
        if isinstance(nested, dict):
            artifact = nested
        value = artifact.get('artifact_ref')
        if not isinstance(value, str) or not value:
            return None
        return value

    @staticmethod
    def _selector(action):
        for key in ('selector', 'element', 'locator'):
            if key in action:
                selector = action[key]
                if isinstance(selector, str):
                    return {'method': 'css selector', 'value': selector}
                return selector
        target = action.get('target')
        if isinstance(target, dict):
            return target
        if isinstance(target, str):
            return {'method': 'css selector', 'value': target}
        return action

    @staticmethod
    def _has_locator(action):
        if any(key in action for key in ('selector', 'element', 'locator')):
            return True
        if action.get('method') or action.get('by') or isinstance(action.get('target'), dict):
            return True
        return False

    @classmethod
    def _element_dict(cls, action):
        """动作 → 工具库 elem 字典（tools.find_element / assert_* / drag_element 同契约）。"""
        selector = cls._selector(action)
        if not isinstance(selector, dict):
            raise ValueError('定位符必须为字典或字符串')
        extra = action.get('extra') if isinstance(action.get('extra'), dict) else {}
        return {
            'method': selector.get('method') or selector.get('by') or 'css selector',
            'value': selector.get('value') or '',
            'elem_index': selector.get('elem_index', selector.get(
                'index', action.get('elem_index', 0))) or 0,
            'frame_chain': (selector.get('frame_chain') or action.get('frame_chain')
                            or extra.get('frame_chain') or []),
            'locators': selector.get('locators') or action.get('locators') or [],
            # #111：断言等待配置（timeout_ms/nowait）随 extra 透传到 tools.assert_*
            'extra': extra,
        }

    @classmethod
    def _element(cls, page, action):
        """取元素定位器：有 frame_chain 走工具库 find_element（逐层进入 iframe），否则走本地映射。"""
        elem = cls._element_dict(action)
        if elem['frame_chain']:
            return tools_mod.find_element(page, elem)
        return cls._locator(page, action)

    @staticmethod
    def _is_select(locator):
        """#109：探 tagName 判定原生 select（探测失败按非 select，保持 fill 原路径）。"""
        try:
            return str(locator.evaluate('(el) => el.tagName')).strip().upper() == 'SELECT'
        except Exception:
            return False

    @staticmethod
    def _assert_expected(action):
        """断言期望值：录制步骤放 input_value，Agent 动作可用 expected/text。"""
        for key in ('input_value', 'expected', 'text'):
            if key in action:
                return action[key]
        return None

    @classmethod
    def _locator(cls, page, action):
        selector = cls._selector(action)
        if not isinstance(selector, dict):
            raise ValueError('定位符必须为字典或字符串')
        method = str(selector.get('method') or selector.get('by') or '').strip().lower()
        value = str(selector.get('value') or '')
        if not value:
            raise ValueError('定位符缺少 value')
        if method in ('css', 'css selector', 'css_selector'):
            locator = page.locator(value)
        elif method == 'xpath':
            locator = page.locator(value if value.startswith('xpath=') else f'xpath={value}')
        elif method == 'role':
            role, separator, accessible_name = value.partition(':')
            kwargs = {'exact': selector.get('exact', True)}
            if separator or selector.get('name') is not None:
                kwargs['name'] = selector.get('name') if selector.get('name') is not None else accessible_name
            locator = page.get_by_role(role.strip(), **kwargs)
        elif method == 'text':
            locator = page.get_by_text(value, exact=selector.get('exact', True))
        elif method == 'placeholder':
            locator = page.get_by_placeholder(value, exact=selector.get('exact', True))
        elif method == 'label':
            locator = page.get_by_label(value, exact=selector.get('exact', True))
        elif method == 'id':
            locator = page.locator(f'#{value}')
        elif method == 'name':
            locator = page.locator(f'[name={json.dumps(value, ensure_ascii=False)}]')
        else:
            raise ValueError(f'不支持的定位方式: {method!r}')
        index = selector.get('elem_index', selector.get('index', action.get('elem_index', 0)))
        return locator.nth(int(index or 0))

    @classmethod
    def _input_value(cls, action):
        for key in ('input_value', 'text', 'input'):
            if key in action:
                return action[key]
        if any(key in action for key in ('selector', 'element', 'locator')) or isinstance(action.get('target'), (dict, str)):
            return action.get('value', '')
        return ''

    @staticmethod
    def _wait_milliseconds(action):
        if 'ms' in action:
            return float(action['ms'])
        if 'duration_ms' in action:
            return float(action['duration_ms'])
        if 'timeout' in action:
            return float(action['timeout'])
        seconds = action.get('seconds')
        if seconds is None:
            seconds = action.get('duration', action.get('target', action.get('value', 0)))
        return float(seconds) * 1000

    @staticmethod
    def _scroll_delta(action):
        extra = action.get('extra')
        if isinstance(extra, dict) and extra.get('delta_y') is not None:
            return float(extra['delta_y'])
        if action.get('delta_y') is not None:
            return float(action['delta_y'])
        raise ValueError('scroll 缺少 delta_y')

    @classmethod
    def _is_window_scroll(cls, action):
        if not cls._has_locator(action):
            return True
        selector = cls._selector(action)
        if not isinstance(selector, dict):
            return False
        method = str(selector.get('method') or selector.get('by') or '').strip().lower()
        value = str(selector.get('value') or '').strip().lower()
        return method in ('css', 'css selector', 'css_selector') and value in ('html', 'body')

    @staticmethod
    def _is_crash_exception(exc):
        # #102：导航瞬态词优先排除（防未来 marker 扩充时误入崩溃分支）
        if _is_navigation_transient(exc):
            return False
        message = str(exc).lower()
        return any(marker in message for marker in (
            'crash', 'target closed', 'page closed', 'browser has been closed',
            'disconnected', 'connection closed', 'pipe closed',
        ))

    @staticmethod
    def _inject_storage_state(context, storage_state, session_id):
        if not storage_state:
            return
        if isinstance(storage_state, str):
            try:
                storage_state = json.loads(storage_state)
            except Exception as exc:
                logger.warning(f'Agent 登录态解析失败（按未注入继续）: session={session_id}, error={type(exc).__name__}')
                return
        if not isinstance(storage_state, dict):
            logger.warning(f'Agent 登录态格式无效（按未注入继续）: session={session_id}')
            return
        cookies = storage_state.get('cookies') or []
        if cookies:
            try:
                context.add_cookies(cookies)
            except Exception as exc:
                # 认证数据不落日志：只记录异常类型，异常正文可能含 cookie/凭据
                logger.warning(f'Agent cookies 注入失败（继续其余登录态）: session={session_id}, error={type(exc).__name__}')
        for origin_entry in storage_state.get('origins') or []:
            if not isinstance(origin_entry, dict):
                continue
            origin = origin_entry.get('origin') or ''
            items = origin_entry.get('localStorage') or []
            if not origin or not items:
                continue
            pairs = {
                item.get('name'): item.get('value')
                for item in items
                if isinstance(item, dict) and item.get('name')
            }
            script = (
                '(() => {'
                f'  if (location.origin === {json.dumps(origin, ensure_ascii=False)}) {{'
                f'    const items = {json.dumps(pairs, ensure_ascii=False)};'
                '    Object.entries(items).forEach(([k, v]) => {'
                '      try { localStorage.setItem(k, v); } catch (e) {}'
                '    });'
                '  }'
                '})();'
            )
            try:
                context.add_init_script(script)
            except Exception as exc:
                logger.warning(f'Agent localStorage 注入失败（继续启动）: session={session_id}, error={type(exc).__name__}')

    @staticmethod
    def _kill_stale_processes(session_id):
        """仅清理同时满足完整会话标签和 Playwright Chromium 路径条件的进程。"""
        tag = f'--uitest-agent-session={session_id}'
        try:
            killed = 0
            for proc in psutil.process_iter(['pid', 'cmdline']):
                try:
                    argv = proc.info.get('cmdline') or []
                    if isinstance(argv, (str, bytes)):
                        continue
                    cmdline = ' '.join(str(arg) for arg in argv).lower()
                    if tag in argv and 'chromium' in cmdline and 'ms-playwright' in cmdline:
                        proc.terminate()
                        proc.wait(timeout=5)
                        killed += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.TimeoutExpired):
                    continue
            if killed:
                logger.info(f'清理了 {killed} 个 Agent 孤儿进程 (session {session_id})')
        except Exception as exc:
            logger.error(f'清理 Agent 孤儿进程失败: session={session_id}, error={exc}')

    def _emit_error(self, session_id, code, message):
        try:
            self._on_error(session_id, code, message)
        except Exception as exc:
            logger.error(f'Agent 浏览器错误回调失败: session={session_id}, error={exc}')

    def _emit_pick_result(self, session_id, picked):
        callback = self._on_pick_result
        if callback is None:
            logger.warning(f'Agent 拾取载荷无上行回调（已丢弃）: session={session_id}')
            return
        try:
            callback(session_id, picked)
        except Exception as exc:
            logger.error(f'Agent 拾取载荷回调失败: session={session_id}, error={exc}')

    def _emit_stop_requested(self, session_id):
        try:
            self._on_stop_requested(session_id)
        except Exception as exc:
            logger.error(f'Agent 停止请求回调失败: session={session_id}, error={exc}')
