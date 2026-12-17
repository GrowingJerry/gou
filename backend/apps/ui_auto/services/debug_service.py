"""debug 会话服务（US-VERIFY-03 BR-7 拍板）：常驻 debug 浏览器 + 专属 worker 线程。

形态：录制中禁用；停录后新起常驻 headless 浏览器（截图回传满足可视，不弹窗），
会话存续期间页面状态连续；每会话一个专属 worker 线程持有全部 Playwright 对象
（R-4 greenlet 安全，同录制 _session_worker 模式）——HTTP 请求线程只入队命令、
等 event，不直接碰 Playwright 对象。
生命周期：创建（导航失败=失败无半成品）→ 命令驱动（step/run/pause/rerun/
resume_from/restart/stop；US-SESSION-01 增 enter_pick/cancel_pick 拾取模式：
status=picking 显式建模 + 游标冻结 + 双落点回写，进程重启即弃）→ 闲置 30 分钟
自回收（T-2，worker 循环自查）→ stop 显式结束（浏览器关闭 + secrets 即弃）。
登记表内存态不落库（T-1），刷新经 get_by_record 查进行中接管。终态登记保留
TERMINAL_TTL_SECONDS 供前端拉取最后快照（step_results 大截图终态即剥离，#35），
到期驱逐出 _sessions。
"""
import base64
import itertools
import json
import logging
import threading
import time
from datetime import timedelta

from django.utils import timezone
from playwright.sync_api import sync_playwright

from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.debug_interpreter import (
    StepContext, dialog_expectations_of, execute_step,
)
from apps.ui_auto.services.recorder_service import (
    effective_ignore_https_errors, effective_viewport,
)

logger = logging.getLogger(__name__)

IDLE_RECYCLE_SECONDS = 30 * 60  # T-2：闲置回收（参照录制会话 30 分钟口径）
EXEC_TIMEOUT_SECONDS = 90       # 执行类命令等待上限（locator 30s 超时 ×2 + 截图兜底）
TERMINAL_TTL_SECONDS = 5 * 60   # #35：终态保留窗（供前端拉取最后快照），到期驱逐

# US-SESSION-01 拾取武装旗：init script 无移除 API，靠 localStorage 旗标门控——
# 拾取期间立旗（同源导航后 picker 复活），退出拾取摘旗（后续导航不再注入，
# 否则 picker 点击拦截会吞掉被测页自身 click）
_PICK_ARM_KEY = '__uitest_repick_armed'
_ARM_PICKER_JS = f"try {{ localStorage.setItem('{_PICK_ARM_KEY}','1') }} catch (e) {{}}"
_DISARM_PICKER_JS = f"try {{ localStorage.removeItem('{_PICK_ARM_KEY}') }} catch (e) {{}}"


def _armed_gate_js(js: str) -> str:
    """picker init script 的武装门控包装：仅当页面 localStorage 武装旗在时才执行本体。"""
    return ("if (function(){try{return localStorage.getItem('" + _PICK_ARM_KEY +
            "')==='1'}catch(e){return false}}()) {\n" + js + "\n}")


class DebugSessionService:
    """debug 会话服务（模块级单例）。"""

    def __init__(self):
        self._sessions = {}     # debug_id -> session dict
        self._by_record = {}    # record_session_id -> debug_id（进行中）
        self._lock = threading.Lock()
        self._ids = itertools.count(1)

    # ---------- 查询 ----------

    def get(self, debug_id: int):
        with self._lock:
            entry = self._sessions.get(debug_id)
            if entry and self._terminal_expired(entry):
                self._sessions.pop(debug_id, None)  # 终态 TTL 到期：惰性驱逐（与定时器同出口）
                return None
            return entry

    def get_by_record(self, record_session_id: int):
        with self._lock:
            did = self._by_record.get(record_session_id)
            return self._sessions.get(did) if did else None

    # ---------- 生命周期 ----------

    def create(self, session: RecordSession, secrets: dict = None) -> int:
        """创建 debug 会话：起 worker 线程 + 常驻浏览器 + 导航起始页（失败抛错无半成品）。"""
        with self._lock:
            existing = self._by_record.get(session.id)
            if existing and self._sessions.get(existing, {}).get('state', {}).get('status') == 'ready':
                raise RuntimeError(f'该会话已有进行中的 debug（debug_id={existing}）')
            debug_id = next(self._ids)
            state = {
                'status': 'starting', 'cursor': 0, 'step_results': {},
                'running_continuous': False, 'paused': False,
                'page_url': '', 'secrets': secrets or {},
                'last_activity': time.monotonic(),
                'created_at': timezone.now().isoformat(),
                'record_session_id': session.id,
                # US-SESSION-01 拾取模式内存态（零 DB 变更，进程重启即弃）：
                # picking_target=失败步快照（step_id/seq/element_id/element_version）；
                # pick_result=回写结果；pick_pending=binding 回调记账、worker 泵循环处理；
                # pick_binding_ready=__repickPicked binding 已注册（Playwright 同名不可重复注册）；
                # pick_scripts_ready=门控 init script 已挂（无移除 API，全程只挂一次）
                'picking_target': None, 'pick_result': None, 'pick_binding_ready': False,
                'pick_pending': None, 'pick_scripts_ready': False, 'pick_processing': False,
            }
            ready = threading.Event()
            result = {'ok': False, 'error': ''}
            entry = {
                'state': state,
                'cmd_queue': [],
                'queue_lock': threading.Lock(),
            }
            worker = threading.Thread(
                target=self._worker,
                args=(debug_id, session, state, entry, ready, result),
                daemon=True, name=f'debug-{debug_id}',
            )
            entry['thread'] = worker
            self._sessions[debug_id] = entry
            self._by_record[session.id] = debug_id
        worker.start()
        if not ready.wait(timeout=45):
            self._teardown(debug_id)
            raise RuntimeError('debug 会话启动超时（目标环境无响应）')
        if not result['ok']:
            self._teardown(debug_id)
            raise RuntimeError(result['error'] or 'debug 会话创建失败')
        return debug_id

    def command(self, debug_id: int, action: str, payload: dict = None,
                timeout: float = EXEC_TIMEOUT_SECONDS) -> dict:
        """入队命令并等执行结果（请求线程不碰 Playwright 对象，R-4）。"""
        entry = self.get(debug_id)
        if not entry:
            raise RuntimeError('debug 会话不存在或已回收')
        state = entry['state']
        if state['status'] == 'picking':
            # US-SESSION-01：拾取中游标冻结——仅放行 cancel_pick/stop/pick_shot/pick_at，
            # 执行类命令一律拒绝
            if action not in ('cancel_pick', 'stop', 'pick_shot', 'pick_at'):
                raise RuntimeError('拾取中，请先完成点选或取消拾取')
        elif state['status'] != 'ready':
            raise RuntimeError(f'debug 会话已结束（{state["status"]}）')
        elif action == 'pick_at':
            raise RuntimeError('当前未处于拾取模式')
        # 并发保护（AC-边界 4）：连续执行中拒绝执行类命令
        if action in ('step', 'rerun', 'resume_from') and state['running_continuous']:
            raise RuntimeError('连续执行中，请先暂停')
        # 连续执行整轮在单个 worker 命令内完成，取帧需等暂停/停驻，避免请求排队到整轮结束
        if action == 'pick_shot' and state['running_continuous']:
            raise RuntimeError('连续执行中，请暂停后获取实时画面')
        # enter_pick 仅在 ready 且非连续执行时可进（与连续执行互斥，视图映射 400）
        if action == 'enter_pick' and state['running_continuous']:
            raise RuntimeError('当前状态不可拾取')
        cmd = {'action': action, 'payload': payload or {}, 'event': threading.Event(), 'result': None}
        with entry['queue_lock']:
            entry['cmd_queue'].append(cmd)
        state['last_activity'] = time.monotonic()
        if not cmd['event'].wait(timeout=timeout):
            raise RuntimeError('debug 执行超时（浏览器繁忙或页面异常）')
        if isinstance(cmd['result'], Exception):
            raise cmd['result']
        return cmd['result']

    def stop(self, debug_id: int) -> bool:
        entry = self.get(debug_id)
        if not entry:
            return True  # 幂等 no-op
        state = entry['state']
        if state['status'] in ('ready', 'picking'):
            try:
                self.command(debug_id, 'stop', timeout=10)
            except Exception as e:
                logger.warning(f'debug {debug_id} 停止命令异常（直接清理）: {e}')
        self._teardown(debug_id, mark='ended')
        return True

    def _teardown(self, debug_id: int, mark: str = None):
        """登记表清理（worker 已退出/未就绪时兜底；worker 自停路径自行标记后也会走到）。"""
        with self._lock:
            entry = self._sessions.get(debug_id)
            if not entry:
                return
            state = entry['state']
            if mark:
                state['status'] = mark
                state['secrets'] = {}
            sid = state.get('record_session_id')
            if sid is not None and self._by_record.get(sid) == debug_id:
                self._by_record.pop(sid, None)
            if not mark:
                self._sessions.pop(debug_id, None)
            elif state.get('terminal_at') is None:
                # #35：终态登记保留 TTL 窗供前端拉取最后快照——先剥离大体积截图，
                # 再挂到期驱逐（worker 已退出，驱逐不再依赖 worker 循环自查）
                state['terminal_at'] = time.monotonic()
                self._strip_step_screenshots(state)
                self._arm_terminal_evict(debug_id)

    @staticmethod
    def _strip_step_screenshots(state):
        """终态剥离内联 base64 截图（#35 内存大头）；状态/错误摘要保留。"""
        state['live_shot'] = ''
        for r in state['step_results'].values():
            r.pop('screenshot', None)

    @staticmethod
    def _terminal_expired(entry):
        terminal_at = entry['state'].get('terminal_at')
        return terminal_at is not None and time.monotonic() - terminal_at > TERMINAL_TTL_SECONDS

    def _arm_terminal_evict(self, debug_id):
        """到期 pop 登记项（daemon 不挡进程退出；与 get 惰性驱逐重叠时 pop 幂等）。"""
        timer = threading.Timer(TERMINAL_TTL_SECONDS, self._evict_terminal, args=(debug_id,))
        timer.daemon = True
        timer.start()

    def _evict_terminal(self, debug_id):
        with self._lock:
            self._sessions.pop(debug_id, None)

    # ---------- worker ----------

    def _inject_auth_state(self, debug_id, session, context):
        """按创建时同一口径注入登录态；无匹配配置时保持干净 context。"""
        try:
            from apps.ui_auto.services.auth_resolve import resolve_session_auth_profile
            from client_runtime.public.tools import _inject_storage_state
            profile = resolve_session_auth_profile(session)
            if profile:
                _inject_storage_state(context, profile.storage_state)
                logger.info(f'debug 会话 {debug_id} 已注入登录态: profile={profile.id}')
        except Exception as e:
            logger.warning(f'debug 会话 {debug_id} 登录态注入失败（按未注入继续）: {e}')

    def _worker(self, debug_id, session: RecordSession, state: dict, entry: dict,
                ready: threading.Event, result: dict):
        """debug worker：持有常驻浏览器，命令循环驱动（greenlet 安全）。"""
        playwright = None
        browser = None
        try:
            playwright = sync_playwright().start()
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(
                # US-ENV-02：会话有效 viewport（BR-2 一致性；回退=effective_viewport=录制端默认 1280x720）
                viewport=effective_viewport(session),
                ignore_https_errors=effective_ignore_https_errors(session),
            )
            # RECORD-04 BR-7 三通道同口径：webdriver 指纹覆盖（录制 recorder.js/执行 create_page/
            # debug 此处——漏注入会让 navigator.webdriver 相关断言在 debug 回放必挂，会话 147 实测）
            from client_runtime.public.tools import WEBDRIVER_STEALTH_SCRIPT
            context.add_init_script(WEBDRIVER_STEALTH_SCRIPT)
            page = context.new_page()
            # US-AUTH-02 BR-1：debug 通道登录态注入（服务端步骤解释器 context；
            # 解析=会话所选 auth_profile ?? 环境默认（BR-2 同链））
            self._inject_auth_state(debug_id, session, context)
            try:
                page.goto(session.host, wait_until='domcontentloaded', timeout=20000)
            except Exception as e:
                result['error'] = f'目标环境不可达或导航超时（{session.host}）: {e}'
                ready.set()
                return
            # RECORD-04：对话框期望队列一次安装（录制顺序与负载）
            from client_runtime.public import tools as tools_mod
            tools_mod._ACTIVE_REPORTER = None  # debug 不产正式报告（BR-4）
            tools_mod.install_dialog_expectations(page, dialog_expectations_of(
                list(session.steps.filter(action='dialog'))))
            ctx = StepContext(page, secrets=state['secrets'])
            state['page_url'] = page.url
            state['status'] = 'ready'
            result['ok'] = True
            ready.set()
            logger.info(f'debug 会话 {debug_id} 已启动: record_session={session.id}, host={session.host}')

            while True:
                # T-2：闲置自回收（有命令活动才续命）
                if time.monotonic() - state['last_activity'] > IDLE_RECYCLE_SECONDS:
                    logger.info(f'debug 会话 {debug_id} 闲置超 {IDLE_RECYCLE_SECONDS // 60} 分钟，自动回收')
                    state['status'] = 'recycled'
                    break
                cmd = self._pop_cmd(entry)
                if cmd is None:
                    if state['status'] == 'picking':
                        # binding 回调只记账（pick_pending），载荷在此由 worker 线程处理——
                        # 回调内嵌套 page.evaluate（回写链路经 _exit_pick 触发）有死锁风险
                        pending = state.get('pick_pending')
                        if pending is not None:
                            state['pick_pending'] = None
                            state['pick_processing'] = True
                            try:
                                self._process_pick(debug_id, state, ctx, pending)
                            finally:
                                state['pick_processing'] = False
                        if state['status'] != 'picking':
                            continue  # 回写已收口退出拾取
                        # US-SESSION-01：拾取中泵 playwright 事件（__repickPicked binding
                        # 借此派发，同 repick_worker 口径）+ 探活——用户关掉浏览器/页面
                        # → 既有崩溃收口 ended（映射随 _teardown 清理）
                        try:
                            ctx.page.wait_for_timeout(300)
                            closed = ctx.page.is_closed()
                        except Exception:
                            closed = True
                        if closed:
                            logger.info(f'debug 会话 {debug_id} 拾取中浏览器已关闭，会话收口')
                            state['status'] = 'ended'
                            break
                        time.sleep(0.1)
                        continue
                    if state['running_continuous'] and not state['paused']:
                        self._run_continuous(debug_id, session, state, entry, ctx)
                    else:
                        time.sleep(0.2)
                    continue
                try:
                    cmd['result'] = self._dispatch(cmd, debug_id, session, state, entry, ctx)
                except Exception as e:  # noqa: BLE001 单命令容错，循环不死
                    logger.error(f'debug {debug_id} 命令 {cmd["action"]} 异常: {e}')
                    cmd['result'] = e
                finally:
                    cmd['event'].set()
                    state['last_activity'] = time.monotonic()
                if cmd['action'] == 'stop':
                    break
        except Exception as e:
            logger.error(f'debug 会话 {debug_id} worker 异常: {e}')
            if not ready.is_set():
                result['error'] = f'debug 会话启动失败: {e}'
                ready.set()
            state['status'] = 'recycled'
        finally:
            state['running_continuous'] = False
            state['secrets'] = {}  # BR-5：会话结束即弃（含 recycled/异常路径）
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
            # worker 退出兜底：放行队列里未执行的命令 + 登记清理
            with entry['queue_lock']:
                pending, entry['cmd_queue'] = entry['cmd_queue'], []
            for c in pending:
                c['result'] = RuntimeError(f'debug 会话已结束（{state["status"]}）')
                c['event'].set()
            self._teardown(debug_id, mark=state['status'] if state['status'] != 'starting' else 'recycled')
            logger.info(f'debug 会话 {debug_id} worker 已退出（{state["status"]}）')

    @staticmethod
    def _pop_cmd(entry):
        with entry['queue_lock']:
            return entry['cmd_queue'].pop(0) if entry['cmd_queue'] else None

    def _dispatch(self, cmd, debug_id, session, state, entry, ctx):
        action = cmd['action']
        # worker 侧二次校验（竞态收口）：enter_pick 已入队未执行时请求线程看到的仍是 ready，
        # step/run 可尾随入队——picking 生效后在此拒掉，与 command() 请求侧口径一致
        if (state['status'] == 'picking'
                and action not in ('cancel_pick', 'stop', 'pick_shot', 'pick_at')):
            raise RuntimeError('拾取中，请先完成点选或取消拾取')
        if action in ('step', 'rerun', 'resume_from') and state['running_continuous']:
            raise RuntimeError('连续执行中，请先暂停')
        if action == 'pick_shot' and state['running_continuous']:
            raise RuntimeError('连续执行中，请暂停后获取实时画面')
        if action == 'stop':
            state['status'] = 'ended'
            return {'stopped': True}
        if action == 'pause':
            state['paused'] = True
            return {'paused': True}
        if action == 'step':
            state['paused'] = True  # 单步=逐站停靠（连续标志若亮先压下）
            state['running_continuous'] = False
            return self._exec_cursor_step(debug_id, session, state, ctx)
        if action == 'run':
            state['paused'] = False
            state['running_continuous'] = True
            return {'running': True}  # 连续循环由 worker 主循环驱动
        if action == 'rerun':
            step = RecordStep.objects.get(id=cmd['payload']['step_id'])
            if step.session_id != session.id:
                raise RuntimeError('步骤不属于该 debug 会话')
            return self._exec_one(debug_id, state, step, ctx, advance=False)
        if action == 'resume_from':
            steps = self._steps_of(session)
            ids = [s.id for s in steps]
            step_id = cmd['payload']['step_id']
            if step_id not in ids:
                raise RuntimeError('步骤不属于该 debug 会话')
            state['cursor'] = ids.index(step_id)
            state['paused'] = False
            state['running_continuous'] = True
            return {'running': True}
        if action == 'restart':
            # BR-9 操作③：回起始页重新导航 + 步骤状态清零（无时光机语义下唯一复位路径）。
            # 先清连续跑留下的登录态，再按创建时配置重注入，回到创建起点；
            # 无登录态配置时仍为干净 context，保留登录步骤从零回放的兼容语义
            try:
                ctx.page.context.clear_cookies()
            except Exception as e:
                logger.debug(f'restart 清 cookies 失败（忽略）: {e}')
            try:
                ctx.page.evaluate('try { localStorage.clear(); sessionStorage.clear(); } catch (e) {}')
            except Exception as e:
                logger.debug(f'restart 清 storage 失败（忽略）: {e}')
            self._inject_auth_state(debug_id, session, ctx.page.context)
            ctx.page.goto(session.host, wait_until='domcontentloaded', timeout=20000)
            state['step_results'] = {}
            state['cursor'] = 0
            state['paused'] = True
            state['running_continuous'] = False
            state['page_url'] = ctx.page.url
            return {'restarted': True, 'page_url': state['page_url']}
        if action == 'enter_pick':
            return self._enter_pick(cmd, debug_id, session, state, ctx)
        if action == 'cancel_pick':
            return self._cancel_pick(debug_id, state, ctx)
        if action == 'pick_shot':
            # headless 拾取的可视通道（BR-7 截图回传口径）：前端轮询实时画面
            return {'screenshot': self._shot(ctx.page)}
        if action == 'pick_at':
            # headless 拾取的点选通道：画面坐标 → page.mouse.click 触发 picker 捕获
            x, y = cmd['payload'].get('x'), cmd['payload'].get('y')
            if x is None or y is None:
                raise RuntimeError('缺少点选坐标（x/y）')
            ctx.page.mouse.click(float(x), float(y))
            return {'clicked': True}
        raise RuntimeError(f'未知 debug 命令: {action!r}')

    # ---------- 拾取模式（US-SESSION-01 PBI-01：picking 状态机 + 双落点回写） ----------

    def _enter_pick(self, cmd, debug_id, session, state, ctx):
        """enter_pick：ready 于失败步 → picker 注入当前页 + binding 注册 + 游标冻结。

        picker 脚本单源复用 repick_service._read_picker_scripts（不复制）；
        当前页 evaluate 立即生效 + context add_init_script 覆盖后续导航。
        进入条件=游标正停在该步且该步最近一次结果为失败（BR-3 失败闭环入口）。
        """
        step = RecordStep.objects.filter(id=cmd['payload'].get('step_id'),
                                         session_id=session.id).first()
        if step is None:
            raise RuntimeError('步骤不属于该 debug 会话')
        steps = self._steps_of(session)
        at_cursor = steps[state['cursor']] if state['cursor'] < len(steps) else None
        last = state['step_results'].get(step.id)
        if at_cursor is None or at_cursor.id != step.id or not last or last.get('ok'):
            raise RuntimeError('当前状态不可拾取')
        from apps.ui_auto.services.repick_service import _read_picker_scripts
        chain_js, picker_js = _read_picker_scripts()
        context = ctx.page.context
        if not state['pick_binding_ready']:
            context.expose_binding('__repickPicked',
                                   self._make_pick_handler(debug_id, state, ctx))
            state['pick_binding_ready'] = True
        # init script 只挂一次 + localStorage 武装门控：拾取中同源导航 picker 复活；
        # 摘旗后导航不再注入（无移除 API，重复挂会叠加多份脚本）
        if not state['pick_scripts_ready']:
            context.add_init_script(_armed_gate_js(chain_js))
            context.add_init_script(_armed_gate_js(picker_js))
            state['pick_scripts_ready'] = True
        ctx.page.evaluate(_ARM_PICKER_JS)
        ctx.page.evaluate(chain_js)
        ctx.page.evaluate(picker_js)
        # 乐观锁版本快照（enter_pick 时刻）：回写时随行传入，拾取窗口内他人改库 → 409 冲突
        element_version = None
        if step.element_id:
            element_version = Element.objects.filter(
                id=step.element_id).values_list('locators_version', flat=True).first()
        state['status'] = 'picking'
        state['picking_target'] = {'step_id': step.id, 'seq': step.seq,
                                   'element_id': step.element_id,
                                   'element_version': element_version}
        state['pick_result'] = None
        logger.info(f'debug 会话 {debug_id} 进入拾取: step={step.id} (seq={step.seq})')
        return {'picking': True, 'step_id': step.id}

    def _cancel_pick(self, debug_id, state, ctx):
        """cancel_pick：卸载 picker + 回 ready（于失败步，游标不动）；非 picking 幂等 no-op。"""
        if state['status'] != 'picking':
            return {'cancelled': True, 'already': True}
        self._exit_pick(state, ctx)
        logger.info(f'debug 会话 {debug_id} 取消拾取，回失败步待命')
        return {'cancelled': True}

    @staticmethod
    def _exit_pick(state, ctx):
        """拾取出口公共收口：摘武装旗 + 卸载页面 picker（监听/覆盖层 UI）+ 状态回 ready（游标不动）。"""
        try:
            ctx.page.evaluate(_DISARM_PICKER_JS)  # 先摘旗，后续导航不再复活 picker
            ctx.page.evaluate('window.__repickTeardown && window.__repickTeardown()')
        except Exception as e:  # noqa: BLE001 页面已坏死时卸载失败不阻断状态收口
            logger.debug(f'picker 卸载失败（忽略）: {e}')
        state['status'] = 'ready'
        state['picking_target'] = None

    def _make_pick_handler(self, debug_id, state, ctx):
        """__repickPicked binding：只把点选载荷记进 pick_pending，由 worker 泵循环处理。

        binding 回调跑在 Playwright 事件泵上，回调内嵌套 page.evaluate（回写链路
        经 _exit_pick 触发）有死锁风险；卸载窗口期残留事件直接忽略。
        """
        def _on_picked(source, payload):
            if state['status'] != 'picking':
                return  # 卸载窗口期残留事件忽略
            state['pick_pending'] = payload
        return _on_picked

    def _process_pick(self, debug_id, state, ctx, payload):
        """点选载荷在 worker 线程处理：非法载荷保持拾取可重点（T8 口径）；
        回写异常对用户可见（pick_result.error）并退出拾取，不再静默。"""
        try:
            data = json.loads(payload) if isinstance(payload, str) else payload
        except (ValueError, TypeError):
            data = None
        try:
            self._apply_pick(debug_id, state, ctx, data)
        except ValueError as e:
            logger.warning(f'debug {debug_id} 拾取载荷非法（保持拾取）: {e}')
        except Exception as e:  # noqa: BLE001
            logger.error(f'debug {debug_id} 拾取回写异常: {e}')
            state['pick_result'] = {'updated': None, 'conflict': False, 'error': str(e)}
            self._exit_pick(state, ctx)

    def _apply_pick(self, debug_id, state, ctx, data):
        """点选载荷双落点回写：已绑 → apply_locator 改库（唯一写入口，乐观锁语义随行）；
        未绑 → 回填步骤 method/value/elem_index/frame_chain + ElementMatcher 精确匹配顺手绑。"""
        if not isinstance(data, dict):
            raise ValueError('拾取载荷缺少定位（method/value）')
        method = str(data.get('method') or '').strip()
        value = str(data.get('value') or '').strip()
        if not method or not value:
            raise ValueError('拾取载荷缺少定位（method/value）')
        step = RecordStep.objects.filter(
            id=(state.get('picking_target') or {}).get('step_id')).first()
        if step is None:
            raise RuntimeError('目标步骤不存在或已删除')
        try:
            elem_index = max(0, int(data.get('elem_index') or 0))
        except (TypeError, ValueError):
            elem_index = 0
        locators = data.get('locators') if isinstance(data.get('locators'), list) else []
        frame_chain = data.get('frame_chain') if isinstance(data.get('frame_chain'), list) else []
        tag_html = str(data.get('tag_html') or '')[:500]  # Element.tag_html 上限同 repick 口径
        if step.element_id:
            self._apply_pick_to_element(debug_id, state, ctx, step,
                                        method, value, elem_index, locators,
                                        frame_chain, tag_html)
        else:
            self._apply_pick_to_step(debug_id, state, ctx, step,
                                     method, value, elem_index, locators, frame_chain)

    def _apply_pick_to_element(self, debug_id, state, ctx, step,
                               method, value, elem_index, locators, frame_chain, tag_html):
        """落点一（已绑）：apply_locator 改库；409 冲突 → pick_result.conflict + 最新定位快照。"""
        from apps.ui_auto.services.element_repair import LocatorConflict, apply_locator
        element = Element.objects.filter(id=step.element_id).first()
        if element is None:
            raise RuntimeError('关联元素已被删除，请先在步骤上解除关联或重新入库')
        new_extra = dict(element.extra or {})
        if frame_chain:
            new_extra['frame_chain'] = frame_chain
        else:
            new_extra.pop('frame_chain', None)  # 重选为主文档元素时清掉过期 frame 链
        try:
            res = apply_locator(element, method=method, value=value, elem_index=elem_index,
                                locators=locators, tag_html=tag_html, extra=new_extra,
                                expected_version=(state.get('picking_target') or {}).get(
                                    'element_version'),
                                source='debug_pick', run_id=None)
        except LocatorConflict as e:
            latest = e.element
            state['pick_result'] = {
                'updated': 'element', 'element_id': latest.id, 'conflict': True,
                'locator': {'method': latest.method, 'value': latest.value,
                            'elem_index': latest.elem_index,
                            'locators': latest.locators or [],
                            'locators_version': latest.locators_version},
            }
            self._exit_pick(state, ctx)
            logger.warning(f'debug 会话 {debug_id} 拾取改库冲突: element={latest.id}')
            return
        state['pick_result'] = {
            'updated': 'element', 'element_id': element.id, 'conflict': False,
            'same': res.get('same', False),
            'affected_steps': res['affected_steps'],
            'locators_version': res['locators_version'],
        }
        self._exit_pick(state, ctx)
        logger.info(f'debug 会话 {debug_id} 拾取回填元素库: element={element.id}, '
                    f'{method}={value[:80]}, 影响步骤={res["affected_steps"]}')

    def _apply_pick_to_step(self, debug_id, state, ctx, step,
                            method, value, elem_index, locators, frame_chain):
        """落点二（未绑）：回填步骤四字段（locators 随行沉淀）+ 精确匹配顺手绑。"""
        from apps.ui_auto.services.element_matcher import ElementMatcher
        new_extra = dict(step.extra or {})
        if frame_chain:
            new_extra['frame_chain'] = frame_chain
        else:
            new_extra.pop('frame_chain', None)
        step.method = method
        step.value = value
        step.elem_index = elem_index
        step.locators = locators
        step.extra = new_extra
        step.save(update_fields=['method', 'value', 'elem_index', 'locators',
                                 'extra', 'updated_at'])
        # 顺手绑：回填值与库中元素精确命中即关联（disabled 不绑，同 _match_single_step 口径）
        bound = ElementMatcher.exact_match(step.session.project_id, method, value)
        if bound is not None and not bound.disabled:
            step.element = bound
            step.save(update_fields=['element', 'updated_at'])
        else:
            bound = None
        state['pick_result'] = {
            'updated': 'step', 'step_id': step.id, 'conflict': False,
            'bound': bound is not None,
            'element_id': bound.id if bound is not None else None,
        }
        self._exit_pick(state, ctx)
        logger.info(f'debug 会话 {debug_id} 拾取回填步骤: step={step.id}, '
                    f'{method}={value[:80]}, 顺手绑={bound.id if bound else None}')

    # ---------- 步进执行 ----------

    @staticmethod
    def _steps_of(session) -> list:
        return list(session.steps.all().order_by('seq'))

    def _run_continuous(self, debug_id, session, state, entry, ctx):
        """连续执行一站（主循环每拍一站；失败/末尾即停——run_until 语义）。"""
        steps = self._steps_of(session)
        if state['cursor'] >= len(steps):
            state['running_continuous'] = False
            state['paused'] = True
            return
        step = steps[state['cursor']]
        r = self._exec_one(debug_id, state, step, ctx, advance=True)
        if not r.get('ok'):
            state['running_continuous'] = False
            state['paused'] = True

    def _exec_cursor_step(self, debug_id, session, state, ctx):
        steps = self._steps_of(session)
        if state['cursor'] >= len(steps):
            return {'ok': True, 'done': True, 'note': '已到末尾'}
        return self._exec_one(debug_id, state, steps[state['cursor']], ctx, advance=True)

    def _exec_one(self, debug_id, state, step: RecordStep, ctx, advance: bool) -> dict:
        """执行一步（从 DB 读最新值——未执行步的修改轮到即生效，AC-边界 5 前段）。"""
        fresh = RecordStep.objects.get(id=step.id)  # 最新值
        r = {'step_id': fresh.id, 'seq': fresh.seq, 'action': fresh.action}
        started = timezone.now()
        try:
            out = execute_step(ctx.page, fresh, ctx)
            page = ctx.page  # switch_tab 后读回
            shot = self._shot(page)
            r.update({
                'ok': True,
                'page_url': page.url,
                'screenshot': shot,
            })
            state['step_results'][fresh.id] = {
                'ok': True, 'executed_at': started.isoformat(), 'page_url': page.url,
            }
            state['live_shot'] = shot
            state['page_url'] = page.url
            self._broadcast_highlight(state, fresh.seq, 'passed')
            if advance:
                state['cursor'] += 1
        except Exception as e:
            err = str(e)
            try:
                shot = self._shot(ctx.page)
            except Exception:
                shot = None
            r.update({'ok': False, 'error': err, 'screenshot': shot,
                      'page_url': getattr(ctx.page, 'url', '')})
            state['step_results'][fresh.id] = {
                'ok': False, 'error': err, 'executed_at': started.isoformat(),
                'screenshot': shot,
            }
            state['live_shot'] = shot
            self._broadcast_highlight(state, fresh.seq, 'failed')
            # 失败不推进游标（停在失败步等待处置，BR-3 失败闭环入口）
        return r

    @staticmethod
    def _broadcast_highlight(state, step_seq, status):
        """调试高亮经 debug 组推给前端；失败不阻断本地调试主流程。"""
        try:
            from apps.ui_auto.services import agent_channel
            agent_channel.broadcast(
                agent_channel.debug_group(state['record_session_id']),
                'step_highlight',
                {'session_id': state['record_session_id'],
                 'step_seq': step_seq, 'status': status})
        except Exception as e:
            logger.warning(f'调试高亮广播失败（不影响执行）: {e}')

    @staticmethod
    def _shot(page) -> str:
        """jpeg q60 base64（R-5：执行响应内联 + 失败步缓存）。"""
        try:
            return 'data:image/jpeg;base64,' + base64.b64encode(
                page.screenshot(type='jpeg', quality=60)).decode('ascii')
        except Exception:
            return ''

    # ---------- 状态快照（A-2 轮询） ----------

    def snapshot(self, debug_id: int) -> dict:
        """状态快照：状态/游标/连续标志/页面 + 步骤结果流（失败步带截图；stale 服务端算好）。"""
        entry = self.get(debug_id)
        if not entry:
            return None
        state = entry['state']
        results = []
        stale_ids = set()
        if state['step_results']:
            from django.utils.dateparse import parse_datetime
            executed = {int(sid): r for sid, r in state['step_results'].items()}
            for s in RecordStep.objects.filter(id__in=executed.keys()):
                ex_at_str = (executed.get(s.id) or {}).get('executed_at')
                ex_at = parse_datetime(ex_at_str) if ex_at_str else None
                # 已执行步被后续修改 → 失效提示（AC-边界 5：无时光机，标"已修改未重跑"）
                if ex_at and s.updated_at and s.updated_at > ex_at:
                    stale_ids.add(s.id)
        for sid, r in state['step_results'].items():
            row = {
                'step_id': sid, 'ok': r['ok'],
                'error': r.get('error', ''),
                'stale': sid in stale_ids,
            }
            if not r['ok'] and r.get('screenshot'):
                row['screenshot'] = r['screenshot']
            results.append(row)
        return {
            'debug_id': debug_id,
            'status': state['status'],
            'cursor': state['cursor'],
            'running_continuous': state['running_continuous'],
            'paused': state['paused'],
            'page_url': state['page_url'],
            'live_shot': state.get('live_shot', '') if state['running_continuous'] else '',
            'created_at': state['created_at'],
            # US-SESSION-01：拾取中透出目标步；回写后透出 pick_result（含 conflict 分支）
            'picking_step': (state.get('picking_target') or {}).get('step_id'),
            'pick_result': state.get('pick_result'),
            'results': results,
        }
