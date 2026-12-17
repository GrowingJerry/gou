"""定位体检服务（US-VERIFY-02）：会话步骤定位的在线命中数快筛。

形态（BR-7 拍板）：录制中复用录制浏览器（probe 经泵队列在 worker 线程执行，
所见即所检）；停录后新起临时 headless 浏览器（每次请求新起+finally 关闭，
无缓存=无泄漏面；批量共享同一实例串行）。
口径（BR-8 拍板，2026-10-24 修正）：当前页求命中——录制中=用户实时 tab 页；
停录后=导航录制起始 open 页（同源；无 open 步回退 session.host 首页），跨页/弹窗
未展开的步骤命中 0=红如实暴露（只读探测，不执行动作）。
纯只读（BR-3）：只求命中数，不执行动作、无副作用、不落库（BR-6 瞬态）。
US-VIEW-03 扩展：命中时同步采集详情（属性树/祖先链，R-1 拍定同端点同步——
停录路径体检完即关浏览器，按需取会口径漂移），响应 results 项带 detail 段。
"""
import logging
import threading
from pathlib import Path

from django.conf import settings
from playwright.sync_api import sync_playwright

from apps.ui_auto.models import RecordSession, RecordStep
from apps.ui_auto.services.element_matcher import MATCHABLE_ACTIONS
from apps.ui_auto.services.recorder_service import (
    effective_ignore_https_errors, effective_viewport,
)

logger = logging.getLogger(__name__)

# 会话级 probe 串行锁（BR-9 批量串行 + 防浏览器风暴，R-5 衍生）
_probe_locks = {}
_probe_locks_guard = threading.Lock()


def _session_probe_lock(session_id: int) -> threading.Lock:
    with _probe_locks_guard:
        return _probe_locks.setdefault(session_id, threading.Lock())


def _spec_of(step: RecordStep) -> dict:
    """步骤 → probe 规格（完整定位上下文：method+value+elem_index+frame_chain，BR-4）。"""
    extra = step.extra or {}
    return {
        'method': step.method,
        'value': step.value,
        'elem_index': step.elem_index,
        'frame_chain': extra.get('frame_chain') or [],
    }


def _is_env_error(e: Exception) -> bool:
    """导航/环境类错误判定（与"定位失效"区分——环境问题的责任不在定位，AC-边界 3）。"""
    msg = str(e).lower()
    return any(k in msg for k in ('goto', 'navigat', 'timeout', 'net::', 'unreachable', 'refused'))


# ========== US-VIEW-03：命中详情采集（元素查看器） ==========
# selector_chain.js 读盘一次缓存（内容与 recorder.js 同族，BR-9 稳定特征规则 JS 单源）
_SELECTOR_CHAIN_JS = None
_SELECTOR_CHAIN_PATH = (Path(settings.BASE_DIR) / 'client_runtime' / 'public'
                        / 'selector_chain.js')
_DETAIL_HITS_CAP = 10  # 黄态命中列表上限（超出仅标注总数）


def _selector_chain_js() -> str:
    global _SELECTOR_CHAIN_JS
    if _SELECTOR_CHAIN_JS is None:
        _SELECTOR_CHAIN_JS = _SELECTOR_CHAIN_PATH.read_text(encoding='utf-8')
    return _SELECTOR_CHAIN_JS


def _collect_hit_details(locator, hit_count: int):
    """命中详情同步求取（R-1 拍定同端点同步：停录路径体检完即关浏览器，按需取会漂移）。

    返回 {'hits': [...], 'total': int, 'truncated': bool}；逐 hit 容错（probe 后元素
    detached/evaluate 异常 → 该 hit None），全部失败 → 整体 None（前端按「命中已失效，
    请重新体检」提示）。frame 内零特判：_locate_raw 返回的 locator 已绑 frame 链，
    evaluate 自动在 frame 上下文执行。
    """
    try:
        locator.page.evaluate(_selector_chain_js())  # 幂等注入（__selectorChainInjected 守卫）
    except Exception as e:
        logger.warning(f'命中详情采集器注入失败（按无详情降级）: {e}')
        return None
    hits = []
    collected = 0
    for i in range(min(hit_count, _DETAIL_HITS_CAP)):
        try:
            hits.append(locator.nth(i).evaluate(
                '(el) => window.__selectorChain.collectElementDetail(el)'))
            collected += 1
        except Exception as e:  # noqa: BLE001 元素 detached 等，按该 hit 无详情降级
            logger.warning(f'命中详情采集失败（第 {i + 1} 个命中，按无详情降级）: {e}')
            hits.append(None)
    if collected == 0:
        return None
    return {'hits': hits, 'total': hit_count, 'truncated': hit_count > _DETAIL_HITS_CAP}


def probe_steps(session: RecordSession, steps: list) -> dict:
    """对给定步骤列表逐个求命中数（调用方已做会话形态/权限/校验）。

    返回 {'results': [{step_id, hit_count, elem_index}], 'page_url': str}。
    抛 RuntimeError 区分两类：环境/浏览器问题（消息即文案）；定位异常按 hit_count=0
    如实呈现（这正是体检要暴露的问题）。
    """
    if session.status == 'recording':
        return _probe_via_recording_browser(session, steps)
    return _probe_via_temp_browser(session, steps)


def _probe_via_recording_browser(session: RecordSession, steps: list) -> dict:
    """录制中：probe 规格逐个入队（worker 泵循环在 worker 线程执行，R-4 greenlet 安全）。"""
    from apps.ui_auto.recorder_views import recorder_service  # 模块级单例（延迟 import 防环）

    results = []
    page_url = ''
    for step in steps:
        r = recorder_service.probe_in_recording(session.id, _spec_of(step))
        results.append({
            'step_id': step.id, 'hit_count': r['hit_count'], 'elem_index': step.elem_index,
            'detail': r.get('detail'),  # US-VIEW-03：命中详情（红态/采集失败=None）
        })
        page_url = r.get('page_url') or page_url
    return {'results': results, 'page_url': page_url}


def _probe_entry_url(session: RecordSession, steps: list) -> str:
    """停录体检入口页：默认 host；若首个受检步骤之前有同源 open 步，用该页。

    BR-8 原口径是「仅导航 host 首页」，但录制常从子页开始（如 /ui-auto/projects），
    只逛首页会让整页元素无差别变红；取录制起始 open 更接近「当前页求命中」的本意。
    跨源 open（外部站点跳转）不采用，仍回退 host。
    """
    from apps.ui_auto.services.recorder_service import _url_origin

    host_origin = _url_origin(session.host)
    if not steps:
        return session.host
    first_seq = min(step.seq for step in steps)
    entry = session.host
    for step in session.steps.filter(action='open').order_by('seq'):
        if step.seq > first_seq:
            break
        if _url_origin(step.value or '') == host_origin:
            entry = step.value
    return entry


def _probe_via_temp_browser(session: RecordSession, steps: list) -> dict:
    """停录后：新起临时 headless 浏览器（R-5），导航录制起始页后逐 spec 求命中。

    批量共享同一实例（BR-9 串行）；try/finally 保证关闭。
    入口页：首个受检步骤前最近一条同源 open（无则 host 首页）。
    登录态：与会话/环境默认同链注入（否则 host 若需登录会落 /login，全部步骤误判失效）。
    """
    from apps.ui_auto.services.auth_resolve import resolve_session_auth_profile
    from client_runtime.public.tools import _inject_storage_state, _locate_raw

    # 入口页在启动 Playwright 前算好（SQLite 测试库/长连接下避免浏览器运行期再查步骤表）
    entry_url = _probe_entry_url(session, steps)
    with _session_probe_lock(session.id):
        playwright = None
        browser = None
        try:
            playwright = sync_playwright().start()
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(
                # US-ENV-02：会话有效 viewport（BR-2 一致性；回退=录制端默认 1280x720）
                viewport=effective_viewport(session),
                ignore_https_errors=effective_ignore_https_errors(session),  # US-ENV-01 有效值
            )
            try:
                profile = resolve_session_auth_profile(session)
                if profile and profile.storage_state:
                    _inject_storage_state(context, profile.storage_state)
                    logger.info(f'试定位会话 {session.id} 已注入登录态: profile={profile.id}')
            except Exception as e:
                logger.warning(f'试定位会话 {session.id} 登录态注入失败（按未注入继续）: {e}')
            page = context.new_page()
            try:
                page.goto(entry_url, wait_until='domcontentloaded', timeout=15000)
            except Exception as e:
                raise RuntimeError(f'目标环境不可达或导航超时（{entry_url}）: {e}')
            page.wait_for_timeout(800)  # 短等待窗口：页面异步挂载（AC-边界 7，与回放隐式等待同族）

            results = []
            for step in steps:
                spec = _spec_of(step)
                locator = None
                try:
                    locator = _locate_raw(page, spec)[0]
                    hit_count = locator.count()
                except Exception as e:
                    if _is_env_error(e):
                        raise RuntimeError(f'目标环境异常（{session.host}）: {e}')
                    logger.warning(f'试定位步骤 {step.id} 定位表达式异常（按命中 0 呈现）: {e}')
                    hit_count = 0  # 定位语法错误等按失效呈现（红态正是体检要暴露的）
                # US-VIEW-03：命中即同步采集详情（属性树/祖先链）；红态/采集失败=None
                detail = None
                if hit_count >= 1 and locator is not None:
                    detail = _collect_hit_details(locator, hit_count)
                results.append({
                    'step_id': step.id, 'hit_count': hit_count, 'elem_index': step.elem_index,
                    'detail': detail,
                })
            return {'results': results, 'page_url': page.url}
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
