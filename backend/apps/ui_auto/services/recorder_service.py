"""录制器服务：管理 Playwright 录制会话的生命周期。"""
import hashlib
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict
from urllib.parse import urlparse

import psutil
from django.conf import settings
from django.db import DatabaseError, models, transaction
from django.utils import timezone
from playwright.sync_api import sync_playwright

from apps.ui_auto.models import RecordSession, RecordStep, TestCase
from apps.ui_auto.services import prep_attempt, prep_protocol
from apps.ui_auto.services.debug_interpreter import (
    StepContext, step_payload, upload_dir_provider,
)
from apps.ui_auto.services.element_autobuild import auto_bind_record_step

from client_runtime.public.step_executor import (
    DialogPolicy, dialog_expectations_of, execute_step,
)

# Playwright sync API 在调用线程内以 greenlet 运行 asyncio loop，loop 存活期间
# Django 会把同线程的 ORM 调用判为 async context（SynchronousOnlyOperation）。
# 本服务及 JS 回调（_save_step）均在同步 WSGI 线程模型下工作，故显式放行。
os.environ.setdefault('DJANGO_ALLOW_ASYNC_UNSAFE', 'true')

logger = logging.getLogger(__name__)

# #102：整页导航瞬间旧 JS 上下文销毁，Playwright evaluate 会抛 Execution context
# was destroyed / Navigating and changing the context 等瞬态异常——浏览器仍存活，
# 不能当浏览器死亡处理（MPA 点击链接必触发，SPA 多不触发）。
_NAVIGATION_TRANSIENT_MARKERS = (
    'execution context',
    'context was destroyed',
    'navigating and changing',
    'cannot find context',
)
# 未知异常连续失败阈值：浏览器仍连着但泵送连续失败，才收会话（防真异常空转烧 CPU）
_PUMP_ERROR_THRESHOLD = 10


def _is_navigation_transient(error) -> bool:
    message = str(error).lower()
    return any(marker in message for marker in _NAVIGATION_TRANSIENT_MARKERS)


def _is_browser_gone(page, browser) -> bool:
    """确凿证据：page 已关闭或 browser 已断开（探测本身失败按存活处理）。"""
    try:
        if page.is_closed() is True:
            return True
    except Exception:
        pass
    try:
        if browser.is_connected() is False:
            return True
    except Exception:
        pass
    return False


def effective_ignore_https_errors(session) -> bool:
    """US-ENV-01 有效值：会话级覆盖项目级（NULL 继承项目级，BR-1）。

    录制端 start_session 与试跑 dry-run 共用同一计算（双侧配置一致，BR-4）。
    """
    if session.ignore_https_errors is not None:
        return session.ignore_https_errors
    return session.project.ignore_https_errors


# US-ENV-02：录制端 viewport 回退默认（NULL=录制端现状值；执行端回退 1920x1080
# 由执行侧自理，两侧默认不同是有意的——存量用例零回归）
DEFAULT_RECORD_VIEWPORT = {'width': 1280, 'height': 720}

# viewport 合法范围（US-ENV-02 R-2 拍定；创建/序列化/重录/转正全入口同口径）
VIEWPORT_MIN_WIDTH, VIEWPORT_MAX_WIDTH = 320, 3840
VIEWPORT_MIN_HEIGHT, VIEWPORT_MAX_HEIGHT = 240, 2160
VIEWPORT_ERR_MSG = (
    f'viewport 不合法：宽需为 {VIEWPORT_MIN_WIDTH}~{VIEWPORT_MAX_WIDTH} 的整数、'
    f'高需为 {VIEWPORT_MIN_HEIGHT}~{VIEWPORT_MAX_HEIGHT} 的整数'
    f'（形如 {{"width":1280,"height":720}} 或 "1280x720"）'
)


def parse_viewport(raw):
    """viewport 入参统一解析（US-ENV-02 审核微项：两入口口径归一）。

    接受 {'width','height'} 对象（严格 int，bool/float/数字字符串拒）或 'WxH' 字符串；
    返回 (值 dict, None) / (None, 错误文案)；raw 为 None 返回 (None, None)（缺省语义）。
    """
    if raw is None:
        return None, None
    if isinstance(raw, str):
        m = re.fullmatch(r'\s*(\d+)\s*[xX×]\s*(\d+)\s*', raw)
        if not m:
            return None, VIEWPORT_ERR_MSG
        width, height = int(m.group(1)), int(m.group(2))
    elif isinstance(raw, dict):
        width, height = raw.get('width'), raw.get('height')
        # bool 是 int 子类但语义非法；float/str 等非整数一律拒绝
        if (not isinstance(width, int) or isinstance(width, bool)
                or not isinstance(height, int) or isinstance(height, bool)):
            return None, VIEWPORT_ERR_MSG
    else:
        return None, VIEWPORT_ERR_MSG
    if not (VIEWPORT_MIN_WIDTH <= width <= VIEWPORT_MAX_WIDTH
            and VIEWPORT_MIN_HEIGHT <= height <= VIEWPORT_MAX_HEIGHT):
        return None, VIEWPORT_ERR_MSG
    return {'width': width, 'height': height}, None


def effective_viewport(session) -> dict:
    """US-ENV-02 有效 viewport：会话配置优先；NULL/无会话回退录制端默认 1280x720。

    录制 worker、debug、体检、重新拾取、登录态重放提取/刷新统一走本计算（BR-2 一致性）；
    session 为 None（如刷新通道 source_session 缺失）时同样回退默认。返回新 dict 防串改。
    """
    vp = getattr(session, 'viewport', None) if session is not None else None
    if isinstance(vp, dict) and isinstance(vp.get('width'), int) and isinstance(vp.get('height'), int):
        return {'width': vp['width'], 'height': vp['height']}
    return dict(DEFAULT_RECORD_VIEWPORT)


SESSION_TTL_SECONDS = 3 * 60 * 60

# US-RECORD-05：整条前置链的保守动态超时——各前置最近成功耗时和 + 固定余量，
# 且不低于最小总时限（防逐前置无耗时记录时无限等待）。可经 settings 覆盖（测试用）。
PRE_CHAIN_TIMEOUT_MIN_SECONDS = 120
PRE_CHAIN_TIMEOUT_EXTRA_SECONDS = 120


def pre_chain_timeout_seconds(estimated_ms) -> float:
    """前置链总超时（秒）：max(最小 120s, 估算耗时 + 固定余量)。"""
    min_seconds = getattr(settings, 'RECORD_PRE_CHAIN_TIMEOUT_MIN',
                          PRE_CHAIN_TIMEOUT_MIN_SECONDS)
    extra = getattr(settings, 'RECORD_PRE_CHAIN_TIMEOUT_EXTRA',
                    PRE_CHAIN_TIMEOUT_EXTRA_SECONDS)
    try:
        estimated = max(0, int(estimated_ms or 0)) / 1000.0
    except (TypeError, ValueError):
        estimated = 0.0
    return max(float(min_seconds), estimated + float(extra))


PRE_SOURCE_STATUSES = ('stopped', 'generated')  # 可作为前置来源的会话状态（非进行中）


def pre_recordable_case_ids(project_id, case_ids) -> set:
    """US-RECORD-05：可作录制前置的用例 id 集合（有来源录制会话且该会话有步骤）。

    录制前置链要求目标用例是「录制形态」（步骤可由 debug_interpreter 原地回放）；
    纯脚本用例无来源会话/步骤，不能进入本地前置链。来源会话必须是「非进行中」
    （stopped=录制直存用例 / generated=生成脚本）：recording/preparing 的会话步骤
    仍在增长，作为前置会回放到半成品步骤集。
    """
    ids = [int(cid) for cid in (case_ids or []) if isinstance(cid, int)]
    if not ids:
        return set()
    return set(
        RecordSession.objects
        .filter(project_id=project_id, bound_case_id__in=ids,
                status__in=PRE_SOURCE_STATUSES, steps__isnull=False)
        .values_list('bound_case_id', flat=True).distinct())


def _step_extra_for_fingerprint(extra):
    """参与指纹的 extra 子集：执行相关键，排除 page_title 等展示噪声。"""
    if not isinstance(extra, dict):
        return {}
    return {k: v for k, v in extra.items() if k != 'page_title'}


def _step_attr(step, name, default=None):
    """步骤字段读取：ORM 步骤对象与纯 JSON 计划步骤同口径。"""
    if isinstance(step, dict):
        return step.get(name, default)
    return getattr(step, name, default)


def steps_fingerprint(steps) -> str:
    """前置步骤指纹（漂移检测）：序号/动作/定位/输入值与执行相关 extra 的稳定哈希。"""
    payload = []
    for step in steps or []:
        payload.append({
            'seq': _step_attr(step, 'seq'),
            'action': _step_attr(step, 'action', ''),
            'method': _step_attr(step, 'method', ''),
            'value': _step_attr(step, 'value', ''),
            'input_value': _step_attr(step, 'input_value', ''),
            'elem_index': _step_attr(step, 'elem_index', 0),
            'extra': _step_extra_for_fingerprint(_step_attr(step, 'extra')),
        })
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def session_host(session) -> str:
    """录制/前置计划统一的目标地址：会话 host 优先，其次项目第一个环境。"""
    project = session.project
    return session.host or (project.environments[0] if project.environments
                            else 'https://example.com')


def resolve_pre_source(project_id, pre_case):
    """前置用例的来源录制会话解析：脚本名锁定优先，否则取最新非进行中来源。

    返回 (source_session, error_message)；无法解析时会话为 None，error_message 区分
    「来源已删除」与「来源无可用步骤」，供 H5 漂移/失败文案直接使用。
    """
    script_match = re.fullmatch(r'recorded_(\d+)_(\d+)(?:_[0-9a-f]{32})?\.py', pre_case.script_name or '')
    if script_match and int(script_match.group(2)) == pre_case.id:
        source = (RecordSession.objects
                  .filter(id=int(script_match.group(1)), project_id=project_id,
                          bound_case_id=pre_case.id, status__in=PRE_SOURCE_STATUSES,
                          steps__isnull=False)
                  .first())
        if source is not None:
            return source, None
    source = (RecordSession.objects
              .filter(project_id=project_id, bound_case_id=pre_case.id,
                      status__in=PRE_SOURCE_STATUSES, steps__isnull=False)
              .order_by('-id').distinct().first())
    if source is not None:
        return source, None
    has_sessions = RecordSession.objects.filter(
        project_id=project_id, bound_case_id=pre_case.id).exists()
    if has_sessions:
        return None, '前置来源无可用录制步骤，需重新录制'
    return None, '前置来源已删除，需重新绑定'


def build_pre_case_snapshot(project_id, pre_case_ids) -> dict:
    """H5：构造前置来源快照 {str(case_id): {source_session_id, step_count, fingerprint}}。

    绑定时/改链时写入；预备前用同一函数重算并与库中快照比对。缺失来源写 error 与
    source_deleted 标记，供重发门禁与文案复用；不含任何凭证或步骤明文。
    """
    snapshot = {}
    for pid in pre_case_ids or []:
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            continue
        pre_case = TestCase.objects.filter(id=pid, project_id=project_id).first()
        entry = {'case_id': pid}
        if pre_case is None:
            entry.update({'source_session_id': None, 'source_deleted': True,
                          'error': '前置用例不存在或已删除'})
            snapshot[str(pid)] = entry
            continue
        source, error = resolve_pre_source(project_id, pre_case)
        if source is None:
            entry.update({'source_session_id': None,
                          'source_deleted': '已删除' in (error or ''),
                          'error': error})
            snapshot[str(pid)] = entry
            continue
        steps = list(source.steps.all().order_by('seq'))
        entry.update({'source_session_id': source.id,
                      'step_count': len(steps),
                      'steps_fingerprint': steps_fingerprint(steps)})
        snapshot[str(pid)] = entry
    return snapshot


def diff_pre_snapshot(stored, current) -> dict:
    """比对库中快照与当前来源快照（H5）：返回首个漂移项或 None。

    来源删除/无可用步骤优先；随后按来源会话、步骤数、指纹判定。空快照（存量/未绑）
    不产生漂移，由调用方写入基线。运行期与 prep-retry 共用同一口径。
    """
    for key, cur in (current or {}).items():
        if not isinstance(cur, dict):
            continue
        if cur.get('error'):
            return {
                'case_id': cur.get('case_id'),
                'source_deleted': bool(cur.get('source_deleted')),
                'old_step_count': (stored.get(key) or {}).get('step_count')
                if isinstance(stored, dict) else None,
                'new_step_count': 0,
                'message': cur['error'],
            }
        old = stored.get(key) if isinstance(stored, dict) else None
        if not isinstance(old, dict):
            continue
        if (old.get('source_session_id') != cur.get('source_session_id')
                or old.get('step_count') != cur.get('step_count')
                or old.get('steps_fingerprint') != cur.get('steps_fingerprint')):
            return {
                'case_id': cur.get('case_id'),
                'source_deleted': False,
                'old_source_session_id': old.get('source_session_id'),
                'new_source_session_id': cur.get('source_session_id'),
                'old_step_count': old.get('step_count'),
                'new_step_count': cur.get('step_count'),
                'message': '前置步骤已变更，需确认使用最新步骤',
            }
    return None


def _url_origin(url: str) -> str:
    """URL → scheme://netloc（前置链页面态对比用；非法/空返回空串）。"""
    if not isinstance(url, str):
        return ''
    try:
        parsed = urlparse(url or '')
    except (TypeError, ValueError):
        return ''
    if not parsed.scheme or not parsed.netloc:
        return ''
    return f'{parsed.scheme}://{parsed.netloc}'.lower()


def _chain_shot(page) -> str:
    """前置失败现场截图（jpeg q60 data URL；失败不阻断收口，返回空串）。"""
    try:
        import base64
        return 'data:image/jpeg;base64,' + base64.b64encode(
            page.screenshot(type='jpeg', quality=60)).decode('ascii')
    except Exception:
        return ''


def _prep_failure_category(cancel_reason) -> str:
    """本地失败留痕的错误分类（与设计 7.3 词表一致；无法归类按 locator）。"""
    return {
        'cancelled': 'cancelled',
        'timeout': 'timeout',
        'sensitive_data': 'sensitive_data',
        'protocol': 'protocol',
    }.get(cancel_reason, 'locator')


def _step_failure_category(error) -> str:
    """步骤执行异常分类：超时/断言/导航/元素定位各有专属类别。"""
    name = type(error).__name__
    text = str(error).lower()
    if name in ('TimeoutError', 'PlaywrightTimeoutError') or 'timeout' in text:
        return 'timeout'
    if name == 'AssertionError':
        return 'assertion'
    if 'navigation' in text or 'net::err' in text:
        return 'navigation'
    return 'locator'


def _update_session_safely(session_id: int, **fields) -> bool:
    """worker 线程 DB 写保护：短暂锁冲突重试，避免进度/终态写丢导致会话卡 preparing。

    生产（PostgreSQL）通常一次成功；SQLite 测试库共享缓存下读多写少时可能瞬时
    「database table is locked」，重试即可收敛。最终失败只记日志不抛（worker 不得
    因进度写失败直接崩溃，浏览器清理仍需走完）。
    """
    for attempt in range(3):
        try:
            RecordSession.objects.filter(id=session_id).update(**fields)
            return True
        except DatabaseError as e:
            logger.warning(f'会话 {session_id} 状态写入失败（第 {attempt + 1} 次）: {e}')
            time.sleep(0.2)
    logger.error(f'会话 {session_id} 状态写入连续失败，放弃: {fields.keys()}')
    return False


class RecordSessionService:
    """录制会话服务。"""

    def __init__(self):
        self._browsers = {}  # session_id -> {'playwright', 'browser', 'context', 'page', 'host'}
        self._lock = threading.Lock()
        # US-RECORD-01：会话级 tab 状态（序号分配 + 断流判定）
        # session_id -> {'next_tab': int（下一可用序号）, 'last_tab': str（最近步骤 tab_id）}
        self._tab_state = {}
        # US-VERIFY-02：录制中试定位队列（BR-7 复用录制浏览器；请求线程不直接碰
        # Playwright 对象——spec 入队，worker 泵循环排干执行，greenlet 天然安全 R-4）
        self._probe_queues = {}  # session_id -> [probe dict: {spec, event, result}]

    def start_session(self, session_id: int) -> bool:
        """启动录制会话：专用 worker 线程持有 Playwright（greenlet 安全），
        headed Chromium + recorder.js 注入 + 绑定回调泵循环（B2 根因修复）。

        根因：Playwright Python 同步 API 的绑定回调（expose_function）只在同步调用
        进行中被泵送处理。旧实现 goto 返回后不再做任何 sync 调用，用户后续点击/输入
        的 saveStep 消息永远排队——只有初始 open 步骤能进来（恰好在 goto 内部被泵送）。
        """
        try:
            session = RecordSession.objects.get(id=session_id)
            if session.status not in ('recording', 'preparing'):
                logger.warning(f'会话 {session_id} 状态不是 recording/preparing，跳过启动')
                return False

            # US-AGENT-01：会话登记 Redis 化（DB 仍是事实源，Redis 映射只做活跃性标识）
            try:
                from apps.ui_auto.services.redis_runtime import get_client, is_available
                if is_available():
                    get_client().set(
                        f'session:{session_id}', f'local:{os.getpid()}', ex=SESSION_TTL_SECONDS)
            except Exception as e:
                logger.warning(f'会话登记 Redis 写入失败（不影响录制）: {e}')

            project = session.project
            # 被测环境地址：session.host 优先，其次项目第一个环境
            host = session_host(session)
            # US-ENV-01：HTTPS 证书放行有效值——会话级覆盖项目级（NULL 继承；启动时定型，BR-1/BR-6）
            ignore_https_errors = effective_ignore_https_errors(session)
            # US-ENV-02：viewport 有效值（请求线程读 fresh session 定型后内存直传 worker，
            # 同 ignore_https_errors 先例；NULL=录制端回退 1280x720）
            viewport = effective_viewport(session)
            # 登录态按会话三态策略解析，anonymous 不注入也不回落环境默认
            from apps.ui_auto.services.auth_resolve import resolve_session_auth_profile
            auth_profile = resolve_session_auth_profile(session)
            auth_storage_state = auth_profile.storage_state if auth_profile else None
            # US-RECORD-05：前置链计划（步骤/登录态）在请求线程一次取齐内存直传 worker；
            # storage_state 绝不写入 prep_state/DB（BR-7 红线）。
            # WP2：计划为纯 JSON，并先建本地 attempt（失败留痕/重试门禁/进度均以 DB 为准）
            pre_plan = None
            if session.pre_cases:
                pre_plan = self.build_pre_chain_plan(session, host=host)
                try:
                    prep_attempt.validate_plan(pre_plan)
                except prep_attempt.PrepPlanInvalid as e:
                    logger.error(f'录制会话 {session_id} 前置计划校验失败，未启动浏览器: {e}')
                    self._mark_prep_failed(
                        session_id, f'前置计划校验失败: {e}', cancel_reason='failed')
                    return False
                attempt = prep_attempt.create_attempt(
                    session_id,
                    plan_fingerprint=prep_attempt.plan_fingerprint(pre_plan),
                    deadline_at=timezone.now() + timedelta(
                        seconds=pre_plan['timeout_seconds']),
                    total=len(pre_plan['entries']),
                    estimated_ms=pre_plan['estimated_ms'],
                    execution=prep_attempt.EXECUTION_LOCAL,
                    secrets=[entry.get('secrets') for entry in pre_plan['entries']])
                if attempt is None:
                    logger.warning(f'录制会话 {session_id} 前置 attempt 未创建'
                                   f'（已有未收口 attempt 或状态竞争），不启动重复 worker')
                    return False
                pre_plan['attempt_id'] = attempt['attempt_id']
                pre_plan['deadline_at'] = attempt['deadline_at']

            stop_event = threading.Event()
            ready_event = threading.Event()
            result = {'ok': False, 'armed': False}
            worker = threading.Thread(
                target=self._session_worker,
                args=(session_id, host, stop_event, ready_event, result, ignore_https_errors,
                      auth_storage_state, viewport, pre_plan),
                daemon=True,
                name=f'recorder-{session_id}',
            )
            with self._lock:
                self._browsers[session_id] = {
                    'thread': worker, 'stop_event': stop_event, 'host': host,
                }
            worker.start()

            # 等待启动结果（goto 完成或失败）；超时兜底防挂死
            if not ready_event.wait(timeout=45):
                logger.error(f'录制会话 {session_id} 启动超时')
                stop_event.set()
                with self._lock:
                    self._browsers.pop(session_id, None)
                return False
            if not result['ok']:
                with self._lock:
                    self._browsers.pop(session_id, None)
            return result['ok']
        except RecordSession.DoesNotExist:
            logger.error(f'会话 {session_id} 不存在')
            return False

    def _session_worker(self, session_id: int, host: str,
                        stop_event: threading.Event, ready_event: threading.Event,
                        result: dict, ignore_https_errors: bool = False,
                        auth_storage_state: str | None = None,
                        viewport: dict | None = None, pre_plan: list | None = None):
        """会话 worker：拥有 Playwright 全部对象（同线程 greenlet 安全）。

        生命周期：启动 → goto → 泵循环（0.3s 一次廉价 sync 调用泵送绑定回调）
        → stop_event 置位/浏览器被手关 → 本线程内关闭清理。
        ignore_https_errors：US-ENV-01 有效值（会话级覆盖项目级，start_session 定型传入）。
        auth_storage_state：US-AUTH-02 登录态（start_session 请求线程取值后内存直传）。
        viewport：US-ENV-02 有效视口（start_session 定型传入；None=录制端回退 1280x720）。
        pre_plan：US-RECORD-05 前置链计划（start_session 请求线程取齐；空/None=无前置）。
        """
        playwright = None
        browser = None
        try:
            playwright = sync_playwright().start()
            browser = playwright.chromium.launch(
                headless=False,  # 有头模式，录制必须可见
                args=[
                    '--start-maximized',
                    '--window-size=1280,720',  # 麒麟 V10 等 Linux 下 maximized 可能被忽略时的等效兜底
                    # 会话标签：Chromium 忽略未知参数但保留在 cmdline，
                    # 供 _kill_stale_processes 精确匹配孤儿进程（防误杀用户日常浏览器）
                    f'--uitest-record-session={session_id}',
                ],
            )
            context = browser.new_context(
                # US-ENV-02：有效 viewport（会话配置；回退=录制端现状 1280x720）
                viewport=viewport or dict(DEFAULT_RECORD_VIEWPORT),
                ignore_https_errors=ignore_https_errors,  # US-ENV-01：HTTPS 证书放行（有效值）
            )

            # US-AUTH-02 BR-1/BR-3：启动登录态注入（会话所选 AuthProfile；
            # 内存直传不注入 recorder.js 之外的任何脚本，BR-7 红线）
            from client_runtime.public.tools import _inject_storage_state, _wait_login_redirect
            auth_injected = False
            if auth_storage_state:
                try:
                    _inject_storage_state(context, auth_storage_state)
                    auth_injected = True
                    logger.info(f'录制会话 {session_id} 已注入登录态')
                except Exception as e:
                    logger.error(f'录制会话 {session_id} 登录态注入失败（按未注入继续）: {e}')

            # recorder.js 内容一次读取：无前置路径页面创建前注册（首文档即生效）；
            # 有前置链时等链跑完再注入（录制流不得包含前置步骤）
            recorder_js_path = Path(settings.BASE_DIR) / 'client_runtime' / 'public' / 'recorder.js'
            recorder_js = recorder_js_path.read_text(encoding='utf-8') if recorder_js_path.exists() else None

            # US-RECORD-05：有前置链 → 浏览器/context 就绪即放行 HTTP 请求（ready），
            # 预备链在本 worker 线程继续异步执行；请求返回后会话页轮询 preparing/prep_failed
            if pre_plan is not None:
                page = context.new_page()
                result['ok'] = True
                result['chain_started'] = True
                ready_event.set()
                logger.info(f'录制会话 {session_id} 浏览器就绪，开始执行前置链'
                            f'（{len(pre_plan.get("entries") or [])} 个）')
                ok, page = self._run_pre_chain(
                    session_id, pre_plan, page, context, stop_event, host)
                if not ok:
                    return
                pre_attempt_id = str(pre_plan.get('attempt_id') or '')
                if pre_attempt_id and prep_attempt.mark_arming(
                        session_id, pre_attempt_id) is None:
                    # 取消/停止/旧 attempt 竞争先到：不得注入 recorder，按中止收口
                    logger.warning(f'录制会话 {session_id} 前置 arm 阶段竞争失败'
                                   f'（已取消/停止/旧 attempt），不注入 recorder: '
                                   f'{pre_attempt_id}')
                    return
                self._arm_recorder(session_id, context, page, recorder_js)
                if pre_attempt_id and prep_attempt.mark_recording(
                        session_id, pre_attempt_id) is None:
                    # 注入后状态被并发改写（停止/旧 attempt）：不进入录制泵循环
                    logger.warning(f'录制会话 {session_id} 开录条件写失败'
                                   f'（状态已被并发改写），停止使用当前浏览器: '
                                   f'{pre_attempt_id}')
                    prep_attempt.record_failure(
                        session_id, attempt_id=pre_attempt_id,
                        legacy={'error': {'code': 'prep_recording_conflict',
                                          'category': 'cancelled',
                                          'message': '开录前状态已被并发变更'}},
                        cancel_reason='cancelled')
                    return
                result['armed'] = True
                logger.info(f'录制会话 {session_id} 前置链完成，已注入 recorder.js 开录')
                self._pump_loop(session_id, page, browser, stop_event)
                return

            # US-RECORD-01：tab 跟踪——绑定/init 注入全部挂 context 级（覆盖当前与未来
            # 所有 page，弹窗首文档也生效；page 级注册会错过弹窗首导航）。tab 序号按
            # page 创建顺序分配（BR-2）；任何新 page 无差别接管（BR-4，含 Ctrl+T/「+」）。
            with self._lock:
                self._tab_state[session_id] = {'pages': {}, 'next_tab': 1, 'last_tab': 'tab_1'}

            if recorder_js:
                context.add_init_script(recorder_js)
                logger.info(f'已注入 recorder.js（context 级，覆盖所有 tab）: {recorder_js_path}')
            else:
                logger.warning('recorder.js 不存在，跳过注入，页面将无录制能力')

            def _on_new_page(new_page):
                """新 page 登记：分配递增 tab 序号（主 page=tab_1；BR-2/BR-4）。"""
                try:
                    with self._lock:
                        state = self._tab_state.get(session_id)
                        if state is None:
                            return
                        tab_no = state['next_tab']
                        state['next_tab'] = tab_no + 1
                        state['pages'][new_page] = f'tab_{tab_no}'
                    # US-RECORD-03：下载捕获（新 tab 同样注册，边界 4 tab 归属）
                    new_page.on('download', lambda d: self._on_download(session_id, d))
                    # US-RECORD-04：对话框保持打开（不响应，等用户操作；recorder.js 包装器记录真实选择）
                    new_page.on('dialog', lambda d: None)
                    logger.info(f'录制会话 {session_id} 新 tab 已接管: tab_{tab_no}')
                except Exception as e:
                    logger.warning(f'新 tab 接管失败（不影响主 tab 录制）: {e}')

            context.on('page', _on_new_page)

            # saveStep 走 expose_binding（回调带 source.page → 服务端盖 tab 章，JS 零注入）；
            # logInfo/__notifyStop 无 page 归属需求，context 级 expose_function 即可
            context.expose_binding('saveStep', self._save_step_handler(session_id))
            context.expose_function('logInfo', self._log_handler)
            context.expose_function('__notifyStop', self._notify_stop_handler(session_id))

            page = context.new_page()
            # US-VERIFY-02：page 引用回填登记表（录制中试定位经泵循环在 worker 线程内
            # 操作它——请求线程只入队 spec，不直接碰 Playwright 对象）
            with self._lock:
                if session_id in self._browsers:
                    self._browsers[session_id]['page'] = page
            # US-RECORD-03：下载捕获（主 page；recorder.js 无法感知浏览器下载，service 层捕获）
            page.on('download', lambda d: self._on_download(session_id, d))
            # US-RECORD-04：对话框保持打开（不响应，等用户操作；无监听则 Playwright 自动 dismiss）
            page.on('dialog', lambda d: None)

            page.goto(host, wait_until='networkidle')
            # US-AUTH-02 BR-4：登录态失效检测（仅注入后检测；被重定向回登录页 →
            # auth_status=invalid 落库，会话侧提示刷新引导；未注入不检测，D12 零扰动）
            if auth_injected:
                try:
                    # SPA 路由守卫重定向常晚于 networkidle，轮询等待判定（实测单次漏判）
                    if _wait_login_redirect(page, host):
                        RecordSession.objects.filter(id=session_id).update(auth_status='invalid')
                        logger.warning(f'录制会话 {session_id} 登录态已失效（首次导航被重定向回登录页: {page.url}）')
                except Exception as e:
                    logger.warning(f'录制会话 {session_id} 失效检测异常（忽略）: {e}')
            result['ok'] = True
            result['armed'] = True
            ready_event.set()
            logger.info(f'录制会话 {session_id} 已启动（worker 线程 + 绑定回调泵循环），目标: {host}')

            self._pump_loop(session_id, page, browser, stop_event)
        except Exception as e:
            logger.error(f'录制会话 {session_id} 启动失败: {e}')
            result['ok'] = False
            ready_event.set()
            # 前置链已开始但未开录（链内未预期异常）→ 兜底 prep_failed，避免卡 preparing
            if result.get('chain_started') and not result.get('armed'):
                try:
                    previous_state = (RecordSession.objects.filter(id=session_id)
                                      .values_list('prep_state', flat=True).first() or {})
                except DatabaseError:
                    previous_state = {}
                self._mark_prep_failed(
                    session_id, f'前置链执行异常: {e}', state=previous_state,
                    attempt_id=(pre_plan or {}).get('attempt_id') or None)
        finally:
            # 在拥有线程内关闭（greenlet 安全；旧实现的跨线程 close 必抛异常兜底不再必需）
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
            # 兜底：标签进程清理（进程已脱管的边角场景）
            self._kill_stale_processes(session_id)
            # WP2：未开录就退出 = 本进程已清理浏览器（真实 cleaned），收口 attempt 清理态；
            # 开录成功则尝试保留录制现场（attempt 已 finished，cleanup_state 保持 None）
            pre_attempt_id = str((pre_plan or {}).get('attempt_id') or '')
            if pre_attempt_id and not result.get('armed'):
                prep_attempt.mark_cleanup(
                    session_id, pre_attempt_id, prep_attempt.CLEANUP_CLEANED)
            # BUG-030：录制成功启动后 worker 退出即收口会话状态（浏览器被手关时泵循环
            # break 到此处；stop_session/超时回收已置 stopped 的路径幂等覆盖，无冲突；
            # 会话一次性使用不存在 stopped 后重启，不会误覆盖 generated）。
            # 启动失败/前置失败（armed=False）不写 stopped：前者保持原状态可重试，
            # 后者由 _run_pre_chain 收口为 prep_failed（含用户中止）。
            if result.get('armed'):
                _update_session_safely(session_id, status='stopped')
            else:
                # US-RECORD-05：前置失败/启动失败时 worker 已终结，清理会话映射
                # （防 get_browser/probe 误判浏览器仍存活）
                with self._lock:
                    info = self._browsers.get(session_id)
                    if info and info.get('thread') is threading.current_thread():
                        self._browsers.pop(session_id, None)
            # US-RECORD-01：会话生命周期结束，清理 tab 跟踪状态
            with self._lock:
                self._tab_state.pop(session_id, None)
                pending_probes = self._probe_queues.pop(session_id, [])
            # US-VERIFY-02：worker 退出兜底放行未执行的试定位请求（防请求线程挂到超时）
            for probe in pending_probes:
                probe['result'] = RuntimeError('录制浏览器已关闭')
                probe['event'].set()
            logger.info(f'录制会话 {session_id} worker 已退出')

    def _pump_loop(self, session_id: int, page, browser, stop_event: threading.Event):
        """泵循环：Playwright sync 绑定回调只在同步调用内被处理（B2 根因）。

        持续廉价 sync 调用让 saveStep 事件回调到达 Python 端。
        #102：evaluate 异常先分导航瞬态（continue）→ 确凿关闭证据（break）
        → 未知异常连续 10 次才 break，避免整页导航误杀会话/浏览器。
        """
        consecutive_errors = 0
        while not stop_event.is_set():
            try:
                page.evaluate('void 0')
            except Exception as e:
                if _is_navigation_transient(e):
                    logger.debug(f'录制会话 {session_id} 泵循环跳过导航瞬态异常: {e}')
                    stop_event.wait(0.3)
                    continue
                if _is_browser_gone(page, browser):
                    logger.info(f'录制会话 {session_id} 泵循环退出（浏览器已关闭）: {e}')
                    break
                consecutive_errors += 1
                if consecutive_errors >= _PUMP_ERROR_THRESHOLD:
                    logger.info(
                        f'录制会话 {session_id} 泵循环连续 {consecutive_errors} 次异常，'
                        f'判定页面失联: {e}')
                    break
                logger.debug(f'录制会话 {session_id} 泵循环异常（浏览器仍存活，继续）: {e}')
                stop_event.wait(0.3)
                continue
            consecutive_errors = 0
            try:
                self._drain_probe_queue(session_id)  # US-VERIFY-02：排干试定位队列
            except Exception as e:
                logger.warning(f'录制会话 {session_id} 试定位队列处理异常（忽略）: {e}')
            stop_event.wait(0.3)

    # ============ 前置链（US-RECORD-05：同 context/page 原地执行后再开录） ============

    def build_pre_chain_plan(self, session, *, host=None, attempt_id='',
                             deadline_at=None) -> dict:
        """构建前置链纯 JSON 计划（start_session/Agent 下发共用，内存传递）。

        每个前置取「最新非进行中且带步骤的来源会话」的步骤（seq 升序；脚本名
        recorded_<来源会话>_<用例>.py 命中时优先按该会话）；登录态遵守用例三态策略，
        会话 anonymous 同时屏蔽前置导出与环境默认。

        返回 ``{attempt_id, session_id, host, viewport, ignore_https_errors, auth,
        estimated_ms, timeout_seconds, deadline_at, entries}``；entry 为
        ``{case_id, index, name, host, source_session_id, source_deleted, steps,
        steps_fingerprint, storage_state, secrets, error, last_duration_ms}``，steps 是
        共享执行核的归一化纯 JSON（不是 ORM 对象）。storage_state/secrets 只随计划内存
        传递，绝不写入 prep_state（BR-7 红线），也不参与 plan_fingerprint。
        """
        from apps.ui_auto.services.auth_resolve import resolve_auth_profile
        from apps.ui_auto.serializers import success_duration_map

        pre_ids = []
        for raw in session.pre_cases or []:
            try:
                pre_ids.append(int(raw))
            except (TypeError, ValueError):
                continue  # 脏数据（非 id）跳过，不阻断其余前置
        duration_map = success_duration_map(pre_ids)
        entries = []
        for index, pid in enumerate(pre_ids):
            pre_case = TestCase.objects.filter(
                id=pid, project_id=session.project_id).first()
            if pre_case is None:
                entries.append({
                    'case_id': pid, 'index': index, 'name': f'用例#{pid}',
                    'host': '', 'steps': [], 'steps_fingerprint':
                        steps_fingerprint([]),
                    'storage_state': None, 'secrets': {},
                    'source_session_id': None, 'source_deleted': True,
                    'error': '前置用例不存在或已删除',
                    'last_duration_ms': duration_map.get(pid)})
                continue
            source, source_error = resolve_pre_source(session.project_id, pre_case)
            if source is None:
                entries.append({
                    'case_id': pid, 'index': index, 'name': pre_case.name,
                    'host': '', 'steps': [], 'steps_fingerprint':
                        steps_fingerprint([]),
                    'storage_state': None,
                    'secrets': pre_case.secrets or {},
                    'source_session_id': None,
                    'source_deleted': '已删除' in (source_error or ''),
                    'error': source_error,
                    'last_duration_ms': duration_map.get(pid)})
                continue
            target_host = (source.host or session.host or '').strip()
            try:
                profile = resolve_auth_profile(case=pre_case, host=target_host,
                                               project=session.project)
                if session.auth_mode == 'anonymous':
                    profile = None
            except Exception as e:
                logger.warning(f'前置用例 {pid} 登录态解析失败（按不注入继续）: {e}')
                profile = None
            steps = [step_payload(step) for step in
                     source.steps.select_related('session').order_by('seq')]
            entries.append({
                'case_id': pid,
                'index': index,
                'name': pre_case.name,
                'host': target_host,
                'source_session_id': source.id,
                'source_deleted': False,
                'steps': steps,
                'steps_fingerprint': steps_fingerprint(steps),
                'storage_state': profile.storage_state if profile else None,
                'secrets': pre_case.secrets or {},
                'error': None,
                'last_duration_ms': duration_map.get(pid),
            })
        estimated_ms = sum(int(entry.get('last_duration_ms') or 0)
                           for entry in entries)
        timeout_seconds = pre_chain_timeout_seconds(estimated_ms)
        if deadline_at is None:
            deadline_at = timezone.now() + timedelta(seconds=timeout_seconds)
        from apps.ui_auto.services.auth_resolve import resolve_session_auth_profile
        session_profile = resolve_session_auth_profile(session)
        return {
            'attempt_id': attempt_id or '',
            'session_id': session.id,
            'host': host if host is not None else session_host(session),
            'viewport': effective_viewport(session),
            'ignore_https_errors': effective_ignore_https_errors(session),
            'auth': {
                'storage_state': session_profile.storage_state if session_profile else None,
            },
            'estimated_ms': estimated_ms,
            'timeout_seconds': timeout_seconds,
            'deadline_at': deadline_at.isoformat() if isinstance(
                deadline_at, datetime) else str(deadline_at),
            'entries': entries,
        }

    def _persist_prep_state(self, session_id, state, chain_vars=None, status=None):
        """预备进度落库（可跨进程轮询）；不写任何凭证。

        仅用于没有 attempt 的旧会话/旧路径；有 attempt 的进度统一走
        ``prep_attempt`` 的条件写（避免整字段覆盖丢失 attempt 元数据）。
        """
        updates = {'prep_state': state, 'updated_at': timezone.now()}
        if chain_vars is not None:
            updates['pre_chain_vars'] = dict(chain_vars)
        if status:
            updates['status'] = status
        _update_session_safely(session_id, **updates)

    def _foreign_local_worker_alive(self, session_id) -> bool:
        """是否存在「另一个」存活的本地 worker（外部失败写不得抢写 worker 的 attempt）。"""
        with self._lock:
            info = self._browsers.get(session_id)
        thread = (info or {}).get('thread')
        return bool(thread is not None and thread.is_alive()
                    and thread is not threading.current_thread())

    def _mark_prep_failed(self, session_id, message, case_id=None, case_name='',
                          step_seq=0, step_action='', screenshot='', state=None,
                          drift=None, attempt_id=None, cancel_reason='failed',
                          category=None, secrets=None):
        """预备失败收口：status=prep_failed + 失败留痕（保留已完成进度）。

        drift 非空时一并写入 prep_state.drift（H5：快照/指纹不一致的具体信息），
        prep-retry 据此要求用户显式确认「使用最新」。

        WP2/WP3：有 attempt 时走条件写（必须带当前 attempt_id），阶段进入
        cleanup_pending；``cleanup_state`` 只由执行方（worker 退出时）或 ``prep_ack``
        设置，外部调用不得凭「本进程看不到 worker」推断 cleaned。旧 attempt 的迟到失败
        只丢弃，不覆盖新 attempt。另一存活的 worker 正在执行时外部调用不写，
        由该 worker 自己收口失败（防重复/抢占）。
        """
        if self._foreign_local_worker_alive(session_id):
            logger.warning(f'录制会话 {session_id} 另一本地 worker 仍在执行，'
                           f'忽略外部失败留痕: {message}')
            return
        legacy = dict(state or {})
        # 失败留痕统一走 prep_protocol：URL 查询串/HTML/input_value/页面明文不上行，
        # 命中本次计划 secrets 的真实值一并抹除（短值也处理）
        redaction = prep_protocol.redaction_values(secrets) if secrets else []
        legacy['error'] = prep_protocol.prepare_state_error(
            {'code': f'prep_{cancel_reason}',
             'category': category or _prep_failure_category(cancel_reason),
             'message': message, 'case_id': case_id, 'step_seq': step_seq,
             'screenshot': screenshot},
            case_name=case_name, step_action=step_action, secrets=redaction,
            allow_data_screenshot=True)
        if drift:
            legacy['drift'] = drift
        else:
            legacy.pop('drift', None)
        # cleanup_state 只能由执行方（worker 退出时的 mark_cleanup）或 prep_ack 设置：
        # 本进程看不到 worker 不代表现场已清理（可能是其它进程/远端仍在执行）。
        result = prep_attempt.record_failure(
            session_id, attempt_id=attempt_id, legacy=legacy,
            cancel_reason=cancel_reason)
        if result is prep_attempt.NO_ATTEMPT:
            # 旧口径会话（无 attempt）：条件写避免覆盖并发创建的新 attempt
            updated = RecordSession.objects.filter(
                id=session_id, prep_state__attempt_id__isnull=True).update(
                prep_state=legacy, status='prep_failed',
                updated_at=timezone.now())
            if not updated:
                logger.warning(f'录制会话 {session_id} 旧口径失败留痕被跳过'
                               f'（attempt 已创建或状态已变更）')
        elif result is None and attempt_id:
            logger.warning(f'录制会话 {session_id} 旧 attempt 失败回执已失效: '
                           f'attempt={attempt_id}')
        logger.warning(f'录制会话 {session_id} 预备失败: case={case_id}, '
                       f'step={step_seq}({step_action}), error={message}')

    def _pre_chain_drift(self, session_id, plan):
        """H5 预备前比对源快照：返回 (drift, baseline_snapshot)。

        drift：首个不一致项（来源删除/会话切换/步骤数或指纹变化），非空则整链不执行；
        baseline_snapshot：库中缺失快照的条目（存量会话/新建未写），由调用方落库作为基线。
        同一漂移确认后快照已更新，不会再报。判定与 prep-retry 共用 diff_pre_snapshot。
        """
        row = (RecordSession.objects.filter(id=session_id)
               .values('pre_case_snapshot').first() or {})
        stored = row.get('pre_case_snapshot') if isinstance(
            row.get('pre_case_snapshot'), dict) else {}
        current = {}
        baseline = {}
        names = {}
        for entry in plan.get('entries') or []:
            pid = entry.get('case_id')
            key = str(pid)
            names[key] = entry.get('name', '')
            if entry.get('error'):
                current[key] = {
                    'case_id': pid,
                    'source_deleted': bool(entry.get('source_deleted')),
                    'error': entry.get('error'),
                }
            else:
                current[key] = {
                    'case_id': pid,
                    'source_session_id': entry.get('source_session_id'),
                    'step_count': len(entry.get('steps') or []),
                    'steps_fingerprint': steps_fingerprint(entry.get('steps') or []),
                }
            if key not in stored:
                baseline[key] = current[key]
        drift = diff_pre_snapshot(stored, current)
        if drift:
            drift['case_name'] = names.get(str(drift.get('case_id')), '')
        return drift, baseline

    def _run_pre_chain(self, session_id, plan, page, context, stop_event, fallback_host):
        """同一 context/page 原地按序执行前置链；返回 (是否成功, 最终 page)。

        成功：持久化完成进度+链变量，返回最终页面（供随后注入 recorder.js，不导航回主
        host，保留前置终点页态）。失败/中止/超时：停在当前步，落 prep_state.error +
        status=prep_failed，由 worker finally 关闭浏览器并清理映射。
        H5：开跑前先比对来源快照，来源删除/会话切换/步骤变化 → 一步都不执行，
        prep_state 带 drift 信息，由用户确认（accept_drift）或改链后重发。

        WP2：plan 是纯 JSON；进度与结果按当前 attempt 条件写（DB 为事实源），
        未提交变量不落库，成功时经变量安全校验后与阶段一次原子写。
        """
        entries = plan.get('entries') or []
        total = len(entries)
        attempt_id = str(plan.get('attempt_id') or '')
        completed = []
        chain_vars = {}
        dialog_handlers = []
        ctx = StepContext(page)
        # 变量渲染归属共享执行核（前置链一次完成三域渲染，chain_generate 生成/复用
        # {{chain.x}}）；上传取件目录按项目 files/ 经 file_provider 适配。
        ctx.render_context = {'chain_vars': chain_vars, 'chain_generate': True}
        project_id = (RecordSession.objects.filter(id=session_id)
                      .values_list('project_id', flat=True).first())
        if project_id:
            ctx.file_provider = upload_dir_provider(project_id)
        estimated_ms = plan.get('estimated_ms')
        if not isinstance(estimated_ms, int):
            estimated_ms = sum(int(e.get('last_duration_ms') or 0) for e in entries)
        timeout_seconds = plan.get('timeout_seconds')
        if not isinstance(timeout_seconds, (int, float)):
            timeout_seconds = pre_chain_timeout_seconds(estimated_ms)
        deadline_at = prep_attempt.deadline_of(plan)
        if deadline_at is not None:
            remaining = max(0.0, (deadline_at - timezone.now()).total_seconds())
        else:
            remaining = float(timeout_seconds)
        deadline = time.monotonic() + remaining
        # 等待/睡眠步按剩余额度与中止信号分片推进（此前只在步骤间检查，长等待可
        # 无限阻塞、整链远超配置上限）
        ctx.deadline = deadline
        ctx.stop_event = stop_event
        state = {
            'current_index': 0, 'current_case_id': None, 'current_case_name': '',
            'completed': [], 'total': total, 'estimated_ms': estimated_ms,
            'error': None,
        }
        stored_fingerprint = None
        if attempt_id:
            row = (RecordSession.objects.filter(id=session_id)
                   .values('prep_state').first()) or {}
            attempt_state = prep_attempt.state_of(row.get('prep_state'))
            if attempt_state.get('attempt_id') == attempt_id:
                stored_fingerprint = attempt_state.get('plan_fingerprint')
        try:
            # 执行前按 attempt 创建时存储的指纹复核：计划被篡改/漂移则一步都不执行
            prep_attempt.validate_plan(plan, fingerprint=stored_fingerprint)
        except prep_attempt.PrepPlanInvalid as e:
            logger.error(f'录制会话 {session_id} 前置计划校验失败，未执行任何步骤: {e}')
            return self._fail_pre_chain(
                session_id, attempt_id, f'前置计划校验失败，未执行任何步骤: {e}',
                {'case_id': None, 'name': ''}, state, drift=None,
                cancel_reason='failed', ctx=ctx)
        if attempt_id:
            started = prep_attempt.mark_started(session_id, attempt_id)
            if started is None:
                # 旧 attempt/已取消/竞争失败：不执行任何步骤，也不覆盖当前 attempt 状态
                logger.warning(f'录制会话 {session_id} 前置 attempt 不可执行（旧 attempt/'
                               f'已取消/竞争失败）: {attempt_id}')
                return False, ctx.page
        else:
            # 兼容：无 attempt 的旧会话/直接调用路径沿用整字段落库
            self._persist_prep_state(session_id, dict(state))
        logger.info(f'录制会话 {session_id} 前置链开始: total={total}, '
                    f'estimated={estimated_ms}ms, timeout={timeout_seconds}s')

        def _fail(message, entry, step=None, drift=None, cancel_reason='failed',
                  category=None):
            return self._fail_pre_chain(
                session_id, attempt_id, message, entry, state, step=step,
                drift=drift, cancel_reason=cancel_reason, ctx=ctx,
                completed=completed, estimated_ms=estimated_ms,
                category=category or _prep_failure_category(cancel_reason),
                secrets=[item.get('secrets') for item in entries])

        # H5：整链开跑前比对来源快照（来源删除/会话切换/步骤变化 → 一步都不执行）。
        # 库中缺失快照的条目（存量会话/新建未写）落为基线，不改写已有一致条目。
        drift, baseline = self._pre_chain_drift(session_id, plan)
        if baseline:
            row = (RecordSession.objects.filter(id=session_id)
                   .values('pre_case_snapshot').first() or {})
            merged = dict(row.get('pre_case_snapshot') or {})
            merged.update(baseline)
            _update_session_safely(session_id, pre_case_snapshot=merged)
        if drift:
            message = ('前置来源已删除，需重新绑定' if drift.get('source_deleted')
                       else (drift.get('message') or '前置步骤已变更，需确认使用最新步骤'))
            logger.warning(f'录制会话 {session_id} 前置漂移，未执行: {drift}')
            return _fail(message, {'case_id': drift.get('case_id'),
                                   'name': drift.get('case_name', '')},
                         drift=drift)

        progress_seq = 0
        for index, entry in enumerate(entries):
            if stop_event.is_set():
                return _fail('用户中止前置预备', entry, cancel_reason='cancelled')
            progress_seq += 1
            if attempt_id:
                progress = prep_attempt.record_progress(
                    session_id, attempt_id, progress_seq=progress_seq,
                    current_index=index, current_case_id=entry.get('case_id'),
                    current_case_name=entry.get('name', ''),
                    completed=list(completed))
                if progress is None:
                    logger.warning(f'录制会话 {session_id} 进度写入被拒（attempt 已变更）')
                    return False, ctx.page
            state.update({'current_index': index, 'current_case_id': entry.get('case_id'),
                          'current_case_name': entry.get('name', '')})
            if entry.get('error'):
                return _fail(entry['error'], entry)
            # 前置自身 secret 只在内存参与掩码步回放（与 debug 同口径，不落 prep_state）
            ctx.secrets = entry.get('secrets') or {}

            # 登录态：每个前置按自身解析注入（同 context 后续页面态优先，失败按未注入继续）
            if entry.get('storage_state'):
                try:
                    from client_runtime.public.tools import _inject_storage_state
                    _inject_storage_state(context, entry['storage_state'])
                except Exception as e:
                    logger.warning(f'前置用例 {entry.get("case_id")} 登录态注入失败（忽略）: {e}')

            # 导航：首个前置必导航；后续仅当 origin 变化才导航（保留同站前置终点页态）
            target_host = (entry.get('host') or fallback_host or '').strip()
            if target_host:
                same_origin = _url_origin(getattr(ctx.page, 'url', '')) == _url_origin(target_host)
                if index == 0 or not same_origin:
                    remaining_ms = max(1000, int((deadline - time.monotonic()) * 1000))
                    try:
                        ctx.page.goto(target_host, wait_until='domcontentloaded',
                                      timeout=min(30000, remaining_ms))
                    except Exception as e:
                        return _fail(f'前置页面打开失败（{target_host}）: {e}', entry,
                                     category='navigation')

            steps = entry.get('steps') or []
            dialog_policy = DialogPolicy(dialog_expectations_of(steps))
            ctx.dialog_policy = dialog_policy
            if dialog_policy.expectations:
                try:
                    handler = self._install_pre_dialogs(ctx.page, dialog_policy.expectations)
                    if handler is not None:
                        dialog_handlers.append((ctx.page, handler))
                except Exception as e:
                    logger.warning(f'前置用例 {entry.get("case_id")} 对话框期望安装失败（忽略）: {e}')

            current_step = None
            try:
                for step in steps:
                    # 先记录当前步再判中止/超时：此前超时留痕记的是上一步成功步骤
                    current_step = step
                    if stop_event.is_set():
                        return _fail('用户中止前置预备', entry, current_step,
                                     cancel_reason='cancelled')
                    if time.monotonic() > deadline:
                        return _fail(f'前置链执行超时（上限 {int(timeout_seconds)}s）',
                                     entry, current_step, cancel_reason='timeout')
                    # 共享执行核：变量渲染在核内一次完成（value/input_value 等 9 字段），
                    # 提取值直接累积进 chain_vars（同名后者非空覆盖）
                    execute_step(ctx, step)
            except TimeoutError:
                return _fail(f'前置链执行超时（上限 {int(timeout_seconds)}s）',
                             entry, current_step, cancel_reason='timeout')
            except AssertionError as e:
                return _fail(str(e) or e.__class__.__name__, entry, current_step,
                             category='assertion')
            except Exception as e:
                return _fail(str(e) or e.__class__.__name__, entry, current_step,
                             category=_step_failure_category(e))

            # 本前置结束即注销其对话框处理器（同页后续前置/主录制不得被旧空队列 handler
            # 抢先 dismiss）；失败路径由浏览器关闭一并释放。
            self._remove_pre_dialogs(dialog_handlers)
            completed.append(entry.get('case_id'))
            progress_seq += 1
            if attempt_id:
                progress = prep_attempt.record_progress(
                    session_id, attempt_id, progress_seq=progress_seq,
                    current_index=index + 1, current_case_id=None,
                    current_case_name='', completed=list(completed))
                if progress is None:
                    logger.warning(f'录制会话 {session_id} 完成进度写入被拒（attempt 已变更）')
                    return False, ctx.page
            state.update({'current_index': index + 1, 'current_case_id': None,
                          'current_case_name': '', 'completed': list(completed)})

        state.update({'current_index': total, 'current_case_id': None,
                      'current_case_name': '', 'completed': list(completed),
                      'error': None})
        chain_secrets = prep_attempt.SecretMaterial(
            [entry.get('secrets') for entry in entries])
        if attempt_id:
            matched_fingerprint = prep_attempt.plan_fingerprint(plan)
            try:
                accepted = prep_attempt.accept_success(
                    session_id, attempt_id, fingerprint=matched_fingerprint,
                    chain_vars=chain_vars, secrets=chain_secrets)
            except prep_attempt.PrepVariablesRejected as e:
                logger.warning(f'录制会话 {session_id} 前置变量未通过安全校验: {e}')
                return _fail(f'前置变量未通过安全校验，未提交: {e}', {'case_id': None},
                             cancel_reason='sensitive_data')
            if accepted is None:
                logger.warning(f'录制会话 {session_id} 成功结果未被接受（截止/取消/旧 attempt）')
                return _fail('前置成功结果未被接受（已截止或已取消）', {'case_id': None},
                             cancel_reason='timeout')
        else:
            # 旧口径（无 attempt）路径直写 DB：提交前同样 fail-closed，防未来直调绕过校验
            try:
                chain_vars = prep_attempt.validate_chain_vars(
                    chain_vars, chain_secrets)
            except prep_attempt.PrepVariablesRejected as e:
                logger.warning(f'录制会话 {session_id} 前置变量未通过安全校验: {e}')
                return _fail(f'前置变量未通过安全校验，未提交: {e}', {'case_id': None},
                             cancel_reason='sensitive_data')
            self._persist_prep_state(session_id, dict(state), chain_vars)
        logger.info(f'录制会话 {session_id} 前置链完成: completed={completed}, '
                    f'vars={list(chain_vars)}')
        return True, ctx.page

    def _fail_pre_chain(self, session_id, attempt_id, message, entry, state,
                        step=None, drift=None, cancel_reason='failed', ctx=None,
                        completed=None, estimated_ms=None, category=None,
                        secrets=None):
        """前置链失败收口：留痕 + 阶段 cleanup_pending（本地 worker 退出后标记 cleaned）。"""
        self._mark_prep_failed(
            session_id, message,
            case_id=entry.get('case_id'), case_name=entry.get('name', ''),
            step_seq=_step_attr(step, 'seq', 0) or 0,
            step_action=_step_attr(step, 'action', '') or '',
            screenshot=_chain_shot(ctx.page) if ctx is not None else '',
            state={
                'current_index': state.get('current_index', 0),
                'current_case_id': entry.get('case_id'),
                'current_case_name': entry.get('name', ''),
                'completed': list(completed or state.get('completed') or []),
                'total': state.get('total', 0),
                'estimated_ms': estimated_ms if estimated_ms is not None
                else state.get('estimated_ms'),
            },
            drift=drift, attempt_id=attempt_id or None,
            cancel_reason=cancel_reason, category=category, secrets=secrets)
        return False, (ctx.page if ctx is not None else None)

    @staticmethod
    def _remove_pre_dialogs(dialog_handlers):
        """注销前置链对话框处理器（保留主录制通道「保持打开」语义）。"""
        for dialog_page, handler in dialog_handlers:
            try:
                dialog_page.remove_listener('dialog', handler)
            except Exception as e:
                logger.debug(f'注销前置对话框处理器失败（忽略）: {e}')
        dialog_handlers.clear()

    @staticmethod
    def _install_pre_dialogs(page, expectations):
        """前置链对话框期望队列（口径来自共享 dialog_expectations_of）。

        与 tools.install_dialog_expectations 语义一致，但返回 handler 供链结束注销
        （主录制通道需要「保持打开」，不能被残留的空队列处理器自动 dismiss）。
        """
        if not expectations:
            return None
        queue = list(expectations)
        page._dialog_expect_queue = queue

        def handler(dialog):
            if not queue:
                try:
                    dialog.dismiss()
                except Exception:
                    pass
                return
            exp = queue.pop(0)
            if dialog.message != (exp.get('message') or ''):
                logger.warning(f'前置对话框文案漂移（按录制选择处理）: '
                               f'录制「{exp.get("message")}」实际「{dialog.message}」')
            try:
                if exp.get('action') == 'dismiss':
                    dialog.dismiss()
                else:
                    dialog.accept(exp.get('prompt_text') or None)
            except Exception as e:
                raise RuntimeError(
                    f'对话框处理失败（应有 {exp.get("type")} 未弹出或已变化）: {e}')

        page.on('dialog', handler)
        return handler

    def _arm_recorder(self, session_id, context, page, recorder_js):
        """前置链成功后在当前 page 注入录制能力：context add_init_script 覆盖后续
        导航/新 tab，page.evaluate 让当前页面立即生效；随后初始化 tab 追踪/binding。

        预备期已存在的 page 不触发 context 'page' 事件（主 page 亦如此），此前首个
        开录后新 tab 会抢到 tab_1、主 page 被懒分配成 tab_2，且预备遗留页面无录制
        能力——此处显式登记主 page=tab_1、遗留页面顺延 tab_2.. 并逐页补注入。
        """
        self._setup_tab_tracking(session_id, context)
        self._setup_bindings(session_id, context)
        self._register_page(session_id, page, tab_id='tab_1')
        self._attach_page_handlers(session_id, page)
        existing_pages = [p for p in (context.pages or []) if p is not page]
        for offset, extra_page in enumerate(existing_pages, start=2):
            self._register_page(session_id, extra_page, tab_id=f'tab_{offset}')
            self._attach_page_handlers(session_id, extra_page)
        if recorder_js:
            context.add_init_script(recorder_js)
            injected, failed = 0, 0
            for target_page in [page] + existing_pages:
                try:
                    target_page.evaluate(recorder_js)
                    injected += 1
                except Exception as e:
                    failed += 1
                    logger.warning(f'recorder.js 注入页面失败（后续导航仍生效）: '
                                   f'session={session_id}, url={getattr(target_page, "url", "")}, {e}')
            logger.info(f'录制会话 {session_id} recorder.js 已注入当前页与后续页面'
                        f'（当前/遗留页成功 {injected}，失败 {failed}）')
        else:
            logger.warning('recorder.js 不存在，跳过注入，页面将无录制能力')

    def _setup_tab_tracking(self, session_id, context):
        """US-RECORD-01：tab 跟踪——绑定/init 注入挂 context 级（覆盖当前与未来所有 page）。"""
        with self._lock:
            self._tab_state[session_id] = {'pages': {}, 'next_tab': 1, 'last_tab': 'tab_1'}

        def _on_new_page(new_page):
            """新 page 登记：分配递增 tab 序号（主 page=tab_1；BR-2/BR-4）。"""
            try:
                with self._lock:
                    tab_state = self._tab_state.get(session_id)
                    if tab_state is None:
                        return
                    tab_no = tab_state['next_tab']
                    tab_state['next_tab'] = tab_no + 1
                    tab_state['pages'][new_page] = f'tab_{tab_no}'
                # US-RECORD-03：下载捕获（新 tab 同样注册，边界 4 tab 归属）
                new_page.on('download', lambda d: self._on_download(session_id, d))
                # US-RECORD-04：对话框保持打开（不响应，等用户操作）
                new_page.on('dialog', lambda d: None)
                logger.info(f'录制会话 {session_id} 新 tab 已接管: tab_{tab_no}')
            except Exception as e:
                logger.warning(f'新 tab 接管失败（不影响主 tab 录制）: {e}')

        context.on('page', _on_new_page)

    def _setup_bindings(self, session_id, context):
        """saveStep 走 expose_binding（source.page 盖 tab 章）；logInfo/__notifyStop 走
        context 级 expose_function。"""
        context.expose_binding('saveStep', self._save_step_handler(session_id))
        context.expose_function('logInfo', self._log_handler)
        context.expose_function('__notifyStop', self._notify_stop_handler(session_id))

    def _register_page(self, session_id, page, tab_id=None):
        """page 引用回填登记表（试定位经泵循环在同一 worker 线程操作）。

        tab_id 非空时同步登记 tab 序号（预备期遗留页面按创建顺序顺延），并推进
        next_tab，避免后续新 tab 与主 page 重号。
        """
        with self._lock:
            if session_id in self._browsers:
                self._browsers[session_id]['page'] = page
            state = self._tab_state.get(session_id)
            if tab_id and state is not None and page not in state['pages']:
                state['pages'][page] = tab_id
                try:
                    no = int(str(tab_id).rsplit('_', 1)[-1])
                except (TypeError, ValueError):
                    no = 0
                state['next_tab'] = max(state.get('next_tab', 1), no + 1)

    def _attach_page_handlers(self, session_id, page):
        """主 page 下载捕获 + 对话框保持打开。"""
        page.on('download', lambda d: self._on_download(session_id, d))
        page.on('dialog', lambda d: None)

    def _on_download(self, session_id: int, download):
        """下载捕获（US-RECORD-03 BR-5）：download 事件与触发点击时序关联落 download 步骤。

        recorder.js 无法感知浏览器下载，由 service 层捕获：回溯会话最近一条 click
        步骤（5s 窗口）取其定位与 tab_id 并**删除该 click**（回放 expect_download
        包裹触发动作单步执行，不重复点击）；文件名/大小（参考值）走 extra。
        无关联 click（自动下载类）不录（登记边界）。
        """
        try:
            filename = download.suggested_filename or ''
            size = 0
            try:
                path = download.path()  # 等下载完成取临时路径
                if path:
                    size = os.path.getsize(str(path))
            except Exception as e:
                logger.warning(f'下载文件大小获取失败（按 0 记录）: {e}')

            cutoff = timezone.now() - timedelta(seconds=5)
            last_click = (RecordStep.objects
                          .filter(session_id=session_id, action='click', created_at__gte=cutoff)
                          .order_by('-seq').first())
            if not last_click:
                logger.info(f'下载无关联触发点击，不录步骤: session={session_id}, file={filename}')
                return

            extra = {'filename': filename, 'size': size}
            tab_id = (last_click.extra or {}).get('tab_id')
            if tab_id:
                extra['tab_id'] = tab_id
            locator = {'method': last_click.method, 'value': last_click.value,
                       'elem_index': last_click.elem_index}
            # 关联 click 被 download 步骤吸收（回放 expect_download 包裹，单步执行）
            last_click.delete()
            self._save_step(session_id, {
                'action': 'download',
                'method': locator['method'],
                'value': locator['value'],
                'elem_index': locator['elem_index'],
                'input_value': filename,
                'extra': extra,
            })
            logger.info(f'下载步骤已记录: session={session_id}, file={filename}, size={size}')
        except Exception as e:
            logger.error(f'下载步骤记录失败: {e}')

    def _tab_id_of(self, session_id: int, page):
        """page → tab 序号（US-RECORD-01 BR-2 创建序号）。未登记的 page 兜底分配下一号。"""
        with self._lock:
            state = self._tab_state.get(session_id)
            if state is None:
                return 'tab_1'  # 会话已清理/单测直调：按主 tab 口径
            if page in state['pages']:
                return state['pages'][page]
            tab_no = state['next_tab']
            state['next_tab'] = tab_no + 1
            state['pages'][page] = f'tab_{tab_no}'
            return f'tab_{tab_no}'

    def _save_step_handler(self, session_id: int):
        """生成步骤保存回调函数（expose_binding 通道：source 含 page，服务端盖 tab 章）。

        JS 侧调用形态不变（window.saveStep(json)）；tab 归属由 source.page 查注册表，
        不依赖 JS 注入的 window.__tabId（弹窗首文档时序竞态的根治，BR-2/BR-4）。
        """
        def handler(source, step_data: str):
            try:
                tab_id = self._tab_id_of(session_id, (source or {}).get('page'))
                data = json.loads(step_data)
                extra = data.get('extra') or {}
                extra['tab_id'] = tab_id  # 服务端为准（覆盖 JS 携带值）
                data['extra'] = extra
                self._save_step(session_id, data)
            except Exception as e:
                logger.error(f'保存步骤失败: {e}')
        return handler

    def _log_handler(self, msg: str):
        """JS 日志回调。"""
        logger.info(f'[JS recorder] {msg}')

    def _notify_stop_handler(self, session_id: int):
        """JS 端用户点击"停止录制"后的回调：通知 Python 端关闭会话。

        注意：Playwright sync API 不允许在回调/异线程中直接调用（greenlet 限制），
        故经 daemon 线程调 stop_session；其中 browser.close() 跨线程必抛异常，
        由 stop_session 既有 except 兜底落 _kill_stale_processes（psutil 标签清理），
        状态置 stopped 不受影响（1.2.2 E2E 场景 3 已验证该路径）。
        """
        def handler():
            logger.info(f'JS 端请求停止录制: session={session_id}')
            threading.Thread(target=self.stop_session, args=(session_id,), daemon=True).start()
        return handler

    @staticmethod
    def _touch_session_mapping(session_id: int):
        """录制活动只续期现存映射；映射已过期时不重建，由 sweeper 按 DB 活动判定。"""
        try:
            from apps.ui_auto.services.redis_runtime import get_client, is_available
            if is_available():
                get_client().expire(f'session:{session_id}', SESSION_TTL_SECONDS)
        except Exception as e:
            logger.warning(f'会话活动 Redis TTL 续期失败（不影响录制）: {e}')

    def save_agent_step(self, session_id: int, data: Dict[str, Any]):
        """Agent 通道步骤落库入口（US-AGENT-03）：复用人工录制同款脱敏/去重/定位清洗。

        返回落库的 RecordStep；会话非 recording / 2s 内重复 / 落库异常返回 None。
        """
        return self._save_step(session_id, data)

    def _save_step(self, session_id: int, data: Dict[str, Any]):
        """将步骤数据写入数据库（去重 + 容错；Playwright 回调线程执行）。"""
        try:
            session = RecordSession.objects.get(id=session_id)
            if session.status != 'recording':
                logger.warning(f'会话 {session_id} 不在录制状态，丢弃步骤')
                return

            self._touch_session_mapping(session_id)

            # 去重：2 秒窗口内 action+value+input_value 完全相同的步骤丢弃
            # （防 JS 事件双发；同字段输入不同值不误判）
            recent_cutoff = timezone.now() - timedelta(seconds=2)
            dedup_q = dict(
                session_id=session_id,
                action=data.get('action'),
                value=data.get('value', ''),
                input_value=data.get('input_value', ''),
                created_at__gte=recent_cutoff,
            )
            # #108：按键的键名只存在 extra，不纳入去重会静默吞掉相邻不同键
            # （Esc→ArrowDown/Enter 等 2s 内序列），与客户端去重键同口径
            if data.get('action') == 'key_press':
                raw_extra = data.get('extra') if isinstance(data.get('extra'), dict) else {}
                dedup_q['extra__key'] = raw_extra.get('key', '')
            exists = RecordStep.objects.filter(**dedup_q).exists()
            if exists:
                logger.debug(f'重复步骤已丢弃: {data.get("action")} {data.get("value")}')
                return

            with transaction.atomic():
                max_seq = RecordStep.objects.filter(session_id=session_id).aggregate(
                    max_seq=models.Max('seq')
                )['max_seq'] or 0

                # 脱敏：敏感输入（密码框等）不落明文。extra.sensitive 由 recorder.js
                # 识别 input[type=password] / autocomplete=current|new-password 打标；
                # BUG-031 兜底：眼睛图标把 type 切成 text 后 JS 打不上标，
                # 服务端按 tag_html 信号（type=password / autocomplete）强制掩码并统一打标
                extra = data.get('extra', {})
                input_value = data.get('input_value', '')
                tag = (data.get('tag_html') or '').lower()
                # 仅 input/assert_text 步骤掩码（click 等动作的 input_value 无意义，不动——防过度掩码）
                sensitive_signal = (
                    extra.get('sensitive')
                    or 'type="password"' in tag or "type='password'" in tag
                    or 'autocomplete="current-password"' in tag or "autocomplete='current-password'" in tag
                    or 'autocomplete="new-password"' in tag or "autocomplete='new-password'" in tag
                )
                if data.get('action') == 'input' and sensitive_signal:
                    input_value = '***'
                    extra['sensitive'] = True
                elif data.get('action') == 'assert_text' and sensitive_signal:
                    # 安全红线：#113 断言预填不得落密码明文；recorder 已阻断新录制，
                    # 此处兜底旧客户端/手工构造的 assert_text（空期望保持空）
                    if input_value:
                        input_value = '***'
                    extra['sensitive'] = True
                elif data.get('action') == 'assert_attribute' and sensitive_signal \
                        and str(input_value).strip().lower() not in ('true', 'false', '1', '0'):
                    # #112：属性值断言同样可能取到密码明文（value 直通车）；布尔态不掩码
                    input_value = '***'
                    extra['sensitive'] = True

                # US-RECORD-01 BR-5：active tab 断流判定——步骤 tab_id 与该会话最近
                # tab 不同，先落 switch_tab 步骤（seq 连排同事务）；tab_1 首步不插
                tab_id = extra.get('tab_id') or 'tab_1'
                with self._lock:
                    state = self._tab_state.get(session_id)
                    last_tab = (state or {}).get('last_tab', 'tab_1')
                    if state is not None and tab_id != last_tab:
                        state['last_tab'] = tab_id
                    elif state is None:
                        state = {'next_tab': 2, 'last_tab': tab_id}
                        self._tab_state[session_id] = state
                        last_tab = tab_id  # 状态缺失（如单元测试直调）不插切换
                if tab_id != last_tab:
                    max_seq += 1
                    RecordStep.objects.create(
                        session_id=session_id, seq=max_seq, action='switch_tab',
                        extra={'tab_id': tab_id},
                    )
                    logger.info(f'tab 切换步骤已记录: session={session_id}, seq={max_seq}, → {tab_id}')

                # US-RECORD-04 BR-9：prompt 输入值敏感启发式掩码——对话框文案命中
                # 密码关键词时按三通道同族口径掩码（对话框无法像 input[type=password]
                # 打标，关键词启发式误判面接受）
                if data.get('action') == 'dialog':
                    prompt_text = extra.get('prompt_text') or ''
                    msg = (extra.get('message') or '').lower()
                    if prompt_text and prompt_text != '***' and (
                            '密码' in msg or 'password' in msg or '口令' in msg):
                        extra['prompt_text'] = '***'
                        extra['sensitive'] = True

                # US-REPAIR-01：备用定位候选落库——仅接受 list 且每项含非空字符串
                # method/value（generateSelector 链产出物），非法整体退 [] 不阻断步骤保存
                locators = data.get('locators')
                if not (isinstance(locators, list) and all(
                        isinstance(item, dict)
                        and isinstance(item.get('method'), str) and item.get('method')
                        and isinstance(item.get('value'), str) and item.get('value')
                        for item in locators)):
                    locators = []

                step = RecordStep.objects.create(
                    session_id=session_id,
                    seq=max_seq + 1,
                    action=data.get('action', 'click'),
                    label=(data.get('label') or '')[:50],  # #114 步骤业务段标签
                    method=data.get('method', ''),
                    value=data.get('value', ''),
                    input_value=input_value,
                    tag_html=data.get('tag_html', ''),
                    elem_index=data.get('elem_index') or 0,  # 容器内序号（US-SELECTOR-01）
                    extra=extra,
                    locators=locators,
                )

            # US-ELEM-01：步骤事务提交后再自动建库（命中绑定 / 未命中新建并绑定）；
            # 独立 try 兜底，自动建库任何异常都不得影响已落库的步骤
            try:
                auto_bind_record_step(step, page_title=(extra or {}).get('page_title', ''))
            except Exception as e:
                logger.warning(f'步骤 {step.id} 自动建库异常（忽略）: {e}')
            logger.info(f'步骤已保存: session={session_id}, seq={step.seq}, action={step.action}')
            return step
        except RecordSession.DoesNotExist:
            logger.error(f'会话 {session_id} 不存在，丢弃步骤')
        except Exception as e:
            logger.error(f'步骤保存失败: {e}')

    def get_browser(self, session_id: int):
        """获取浏览器实例。"""
        with self._lock:
            return self._browsers.get(session_id)

    def stop_session(self, session_id: int) -> bool:
        """停止录制会话；Agent 会话委托 agent_service 收口（下发 stop_session + 广播）。

        本地会话沿用原逻辑：无本地 worker 时按会话标签清理孤儿 Chromium。
        US-RECORD-05：preparing（前置预备中）停止只中断预备链，由 worker 收口为
        prep_failed（原因=用户中止），不得把会话误置 stopped。
        """
        status = (RecordSession.objects.filter(id=session_id)
                  .values_list('status', flat=True).first())
        preparing = status == 'preparing'
        agent_id = (RecordSession.objects.filter(id=session_id)
                    .values_list('agent_id', flat=True).first())
        if agent_id:
            # 懒导入：agent_service 反向依赖本模块（_session_service），模块级导入会成环
            from apps.ui_auto.services import agent_service
            agent_session = RecordSession.objects.filter(id=session_id).first()
            if agent_session is not None:
                return agent_service.stop_agent_session(agent_session)

        # US-AGENT-01：注销 Redis 会话映射（不影响主流程）
        try:
            from apps.ui_auto.services.redis_runtime import get_client, is_available
            if is_available():
                get_client().delete(f'session:{session_id}')
        except Exception as e:
            logger.warning(f'会话映射 Redis 删除失败（不影响停止）: {e}')

        with self._lock:
            info = self._browsers.get(session_id)

        worker_alive = False
        if info and 'stop_event' in info:
            info['stop_event'].set()
            thread = info.get('thread')
            if thread and thread.is_alive():
                thread.join(timeout=10)  # 等 worker 在拥有线程内关完浏览器（greenlet 安全）
                worker_alive = thread.is_alive()
            if worker_alive:
                # worker 未退出：保留登记，交给 worker 自己收口终态；此时抢占写
                # prep_failed 会让旧 worker 与新 worker 并存（重复执行前置 + 标签误清）
                logger.warning(f'会话 {session_id} worker 10s 内未退出，等待其自行收口')
            else:
                with self._lock:
                    if self._browsers.get(session_id) is info:
                        self._browsers.pop(session_id, None)
            logger.info(f'会话 {session_id} worker 已通知停止')
        elif info and info.get('browser'):
            # 旧形态登记（历史/测试兼容）：直接关闭
            with self._lock:
                if self._browsers.get(session_id) is info:
                    self._browsers.pop(session_id, None)
            try:
                info['browser'].close()
                pw = info.get('playwright')
                if pw:
                    pw.stop()
                logger.info(f'会话 {session_id} 浏览器已关闭')
            except Exception as e:
                logger.error(f'关闭浏览器失败: {e}')
                self._kill_stale_processes(session_id)
        else:
            logger.warning(f'会话 {session_id} 没有本地 worker，执行标签孤儿清理')
            self._kill_stale_processes(session_id)

        if preparing:
            if worker_alive:
                logger.info(f'会话 {session_id} 前置预备中止信号已下发，等待 worker 收口')
                return True
            # 无存活 worker：此处兜底收口（正常路径由 worker 置 prep_failed）
            latest = (RecordSession.objects.filter(id=session_id)
                      .values_list('status', flat=True).first())
            if latest == 'preparing':
                current = (RecordSession.objects.filter(id=session_id)
                           .values_list('prep_state', flat=True).first()) or {}
                self._mark_prep_failed(
                    session_id, '用户中止前置预备',
                    state={k: current.get(k) for k in
                           ('current_index', 'current_case_id', 'current_case_name',
                            'completed', 'total', 'estimated_ms') if k in current},
                    attempt_id=current.get('attempt_id') or None,
                    cancel_reason='cancelled')
            logger.info(f'会话 {session_id} 前置预备已中止')
            return True

        RecordSession.objects.filter(id=session_id).update(status='stopped')
        logger.info(f'会话 {session_id} 已停止')
        return True

    def _kill_stale_processes(self, session_id: int):
        """强制清理本会话的孤儿 Chromium 进程（psutil 兜底）。

        双条件精确匹配：ms-playwright 托管 Chromium + 启动时注入的
        --uitest-record-session=<id> 标签，避免误杀用户日常浏览器。
        """
        tag = f'--uitest-record-session={session_id}'
        try:
            killed = 0
            for proc in psutil.process_iter(['pid', 'cmdline']):
                try:
                    argv = proc.info['cmdline'] or []
                    cmdline = ' '.join(argv).lower()
                    if 'ms-playwright' in cmdline and 'chromium' in cmdline and tag in argv:
                        proc.terminate()
                        proc.wait(timeout=5)
                        killed += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.TimeoutExpired):
                    continue
            if killed:
                logger.info(f'清理了 {killed} 个孤儿进程 (session {session_id})')
        except Exception as e:
            logger.error(f'清理孤儿进程失败: {e}')

    def verify_session_processes_cleaned(self, session_id: int) -> dict:
        """只读核对（#128 D1 批二 L6）：本地会话资源是否确已回收，不 terminate。

        ok = 无「ms-playwright 托管 Chromium + --uitest-record-session=<id> 标签」
        进程 ∧ Redis ``session:{id}`` 映射已删。匹配谓词与 ``_kill_stale_processes``
        同口径（该函数保持逐字节不变，两处谓词需同步修改）。OS 假设：psutil cmdline
        匹配在 Linux 容器（生产部署形态）实测；Windows 下浏览器子进程 argv 可见性
        未验证，非生产形态，测试以 psutil mock 覆盖两态。
        """
        matched = []
        tag = f'--uitest-record-session={session_id}'
        try:
            for proc in psutil.process_iter(['pid', 'cmdline']):
                try:
                    argv = proc.info['cmdline'] or []
                    cmdline = ' '.join(argv).lower()
                    if 'ms-playwright' in cmdline and 'chromium' in cmdline \
                            and tag in argv:
                        matched.append(proc.info['pid'])
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except Exception as e:
            logger.warning(f'会话 {session_id} 进程核对失败（按未清理处理）: {e}')
            return {'ok': False, 'matched': []}
        from apps.ui_auto.services.redis_runtime import get_client, is_available
        if is_available():
            try:
                redis_cleared = not get_client().exists(f'session:{session_id}')
            except Exception as e:
                logger.warning(f'会话 {session_id} 映射核对失败（按未清理处理）: {e}')
                redis_cleared = False
        else:
            redis_cleared = False  # 安全侧：映射不可读时不伪称已回收
        return {'ok': not matched and redis_cleared, 'matched': matched}

    def recycle_stale_sessions(self, timeout_minutes: int = 30) -> int:
        """超时回收：启动超过 timeout_minutes 仍为 recording/preparing 的会话，自动停止并清理。"""
        cutoff = timezone.now() - timedelta(minutes=timeout_minutes)
        stale_sessions = RecordSession.objects.filter(
            status__in=('recording', 'preparing'),
            created_at__lt=cutoff,
        )

        count = 0
        for session in stale_sessions:
            # WP2：Agent 前置 attempt 在截止前合法断线/长链执行时不得提前回收
            if prep_attempt.is_agent_attempt_waiting(
                    session, now=timezone.now()):
                logger.info(f'超时回收跳过：Agent 前置 attempt 仍在截止前 '
                            f'(session={session.id})')
                continue
            logger.info(f'超时回收会话 {session.id} (创建于 {session.created_at})')
            self.stop_session(session.id)
            count += 1

        if count:
            logger.info(f'超时回收完成：{count} 个会话被清理')
        return count

    def sweep_redisless_recordings(self) -> int:
        """回收无 Redis 映射且 3h 无录制活动的 recording/preparing 会话；Redis 不可用时返回 0。

        由 run_scheduler/APScheduler 周期执行；DB 最近步骤用于覆盖 Redis 故障期间的活动。
        preparing 无主录制步骤，按创建时间判断（有 Redis 映射的长链不会被误收）。
        """
        from apps.ui_auto.services.redis_runtime import get_client, is_available
        if not is_available():
            return 0
        client = get_client()
        cutoff = timezone.now() - timedelta(seconds=SESSION_TTL_SECONDS)
        count = 0
        for session in RecordSession.objects.filter(
                status__in=('recording', 'preparing')):
            if client.exists(f'session:{session.id}'):
                continue
            latest_step_at = (RecordStep.objects.filter(session_id=session.id)
                              .order_by('-created_at')
                              .values_list('created_at', flat=True)
                              .first())
            last_activity_at = max(session.created_at, latest_step_at or session.created_at)
            if last_activity_at >= cutoff:
                continue
            logger.info(f'会话无 Redis 映射且 3h 无录制活动，执行回收: session={session.id}')
            self.stop_session(session.id)
            count += 1
        return count

    def get_session_status(self, session_id: int) -> dict:
        """获取会话状态（含浏览器存活信息与步骤数）。"""
        session = RecordSession.objects.get(id=session_id)
        with self._lock:
            has_browser = session_id in self._browsers

        return {
            'id': session.id,
            'status': session.status,
            'created_at': session.created_at,
            'browser_alive': has_browser,
            'step_count': RecordStep.objects.filter(session_id=session_id).count(),
        }

    # ============ 试定位（US-VERIFY-02：录制中复用录制浏览器，BR-7/R-4 泵队列） ============

    def probe_in_recording(self, session_id: int, spec: dict, timeout: float = 10) -> dict:
        """录制中试定位：spec 入队 → worker 泵循环在用户实时页执行 → 等结果。

        返回 {'hit_count': int, 'page_url': str}；浏览器已回收/超时抛 RuntimeError。
        spec: {method, value, elem_index, frame_chain}（count 在应用 elem_index 前，BR-5）。
        """
        with self._lock:
            alive = session_id in self._browsers
            queue = self._probe_queues.setdefault(session_id, [])
        if not alive:
            raise RuntimeError('录制浏览器已关闭（可能已被回收/手关），无法试定位')
        probe = {'spec': spec, 'event': threading.Event(), 'result': None}
        queue.append(probe)
        if not probe['event'].wait(timeout=timeout):
            with self._lock:
                q = self._probe_queues.get(session_id, [])
                if probe in q:
                    q.remove(probe)
            raise RuntimeError('试定位超时（录制浏览器繁忙或页面异常）')
        if isinstance(probe['result'], Exception):
            raise probe['result']
        return probe['result']

    def _drain_probe_queue(self, session_id: int):
        """泵循环每轮排干试定位队列（worker 线程内执行，greenlet 安全）。

        逐 probe 容错：单个失败只回写该 probe 的错误，不影响泵循环与其它 probe。
        """
        with self._lock:
            queue = self._probe_queues.get(session_id)
            pending = list(queue) if queue else []
            if queue is not None:
                queue.clear()
            info = self._browsers.get(session_id) or {}
            page = info.get('page')
        if not pending:
            return
        for probe in pending:
            try:
                if page is None:
                    raise RuntimeError('录制浏览器页面不可用')
                target = self._probe_target_page(session_id, page)
                probe['result'] = self._count_hits(target, probe['spec'])
            except Exception as e:  # noqa: BLE001 逐 probe 容错
                probe['result'] = e
            finally:
                probe['event'].set()

    def _probe_target_page(self, session_id: int, main_page):
        """probe 目标页=用户实时 tab（BR-8 当前页口径）：last_tab 映射 page，无则主 page。"""
        with self._lock:
            state = self._tab_state.get(session_id) or {}
            last_tab = state.get('last_tab')
            pages = state.get('pages') or {}
        for pg, tid in pages.items():
            if tid == last_tab:
                return pg
        return main_page

    @staticmethod
    def _count_hits(page, spec: dict) -> dict:
        """命中数求取（BR-4/BR-5）：与回放同一 _locate_raw 映射（frame 链进入同款），
        count 在应用 elem_index 前（否则多命中黄态永远出不来）。纯只读不执行动作。
        US-VIEW-03：命中即同步采集详情（属性树/祖先链；泵队列内执行，线程安全）。"""
        from client_runtime.public.tools import _locate_raw
        locator = _locate_raw(page, spec)[0]
        hit_count = locator.count()
        detail = None
        if hit_count >= 1:
            from apps.ui_auto.services.locator_probe import _collect_hit_details  # 延迟 import 防环
            detail = _collect_hit_details(locator, hit_count)
        return {
            'hit_count': hit_count,
            'page_url': page.url,
            'detail': detail,
        }
