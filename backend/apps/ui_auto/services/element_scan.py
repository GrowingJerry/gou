"""扫描建库服务（US-ELEM-03）：目标页 headless 采集可交互元素 → 暂存人工勾选 → 批量入库。

形态（R-1/R-4 拍板）：
- 暂存载体 = Redis 键 ``element_scan:<pid>:<scan_id>``（JSON，TTL 30 分钟），
  start/get/patch/confirm/cancel 分属不同请求必须跨请求可见；Redis 不可用或操作
  异常时退化为模块级 dict（带过期清理），进程内功能不降级、只是不跨进程。
- 执行形态 = 异步 daemon 线程 + 前端轮询：start 立即返回 scanning，边界 6「扫描中
  取消」才有落点；线程 finally 关浏览器，取消只置标志，由线程写回时丢弃。
- 撞库口径 = ``ElementMatcher.exact_match``（method+value 严格相等，US-ELEM-01 同源）。
- 确认幂等 = 已 confirmed 的暂存保留首次结果，重复 confirm 原样返回（不重复入库）。
- 纯只读采集：不点不填，只读 outerHTML/文本/属性（敏感值不碰，日志只记项目与数量）。
"""
import copy
import json
import logging
import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from urllib.parse import urlparse

from django.db import IntegrityError, transaction
from django.utils import timezone
from playwright.sync_api import sync_playwright

from apps.core.ai_service.output_cleaner import strip_code_fence
from apps.core.ai_service.providers.base import get_current
from apps.core.utils.validators import is_valid_host
from apps.ui_auto.models import AuthProfile, Element
from apps.ui_auto.services import redis_runtime
from apps.ui_auto.services.element_matcher import ElementMatcher
from apps.ui_auto.services.live_candidates import _allowed_origins
from apps.ui_auto.services.locator_probe import _selector_chain_js
from client_runtime.public.tools import _looks_like_login_page, _wait_login_redirect

logger = logging.getLogger(__name__)

SCAN_MAX_ITEMS = 300          # 单页采集上限（超出 truncated=true，前端分页）
SCAN_TTL_SECONDS = 1800       # 暂存有效期（30 分钟）
SCAN_DEADLINE_SECONDS = 60    # 扫描兜底超时（线程无法强杀，收集/命名后判定）
SCAN_STALE_SECONDS = 90       # 扫描中超过该时长按中断置 failed（进程重启后线程已丢失）
SCAN_LOCK_TIMEOUT = 5         # 项目级扫描锁获取上限（并发 start 映射 409）
AI_NAME_LIMIT = 120           # 单次 AI 批量命名上限；超量部分走规则命名
AI_NAME_TIMEOUT_SECONDS = 20  # AI 命名等待上限；超时降级规则命名（不得拖垮整轮扫描）
AI_PROMPT_MAX_CHARS = 20000   # 单次提示词元素行总量上限（防超大页面撑爆请求）
MAX_CONCURRENT_SCANS = 2      # 全局同时采集的 headless 浏览器上限（取消后旧线程收尾期间仍占位）
GOTO_TIMEOUT_MS = 20000
RENDER_WAIT_MS = 800          # domcontentloaded 后等组件挂载（与实时候选/体检同口径）
TAG_HTML_LIMIT = 500          # 与 Element.tag_html 列宽一致
PAGE_TITLE_LIMIT = 100        # 与 Element.page 列宽一致
NAME_LIMIT = 500              # 与 Element.name 列宽一致
AI_NAME_MAX_LENGTH = 100      # AI 命名可读性上限（超长截断、空/非法字符剔除）
NAME_SUFFIX_LIMIT = 50        # 项目内同名后缀探测上限（同录制自动建库口径）
CREATE_RETRIES = 3            # 逐条入库撞唯一约束的重试次数（撞定位=转跳过）
SCAN_INTERRUPTED_MESSAGE = '扫描中断，请重试'

_DEFAULT_PORTS = {'http': 80, 'https': 443}
_WS_RE = re.compile(r'\s+')
_URL_IN_TEXT_RE = re.compile(r'https?://\S+')
_ILLEGAL_NAME_RE = re.compile(r'[<>\x00-\x1f]')
_ID_ATTR_RE = re.compile(r'\bid="([^"]{1,80})"')
_ARIA_ATTR_RE = re.compile(r'\baria-label="([^"]{1,80})"')

# 角色中文名（R-2 规则命名）：显式 role 优先，其次 tag，最后按 contenteditable 判可编辑区
_ROLE_LABELS = {
    'button': '按钮', 'link': '链接', 'textbox': '输入框', 'combobox': '下拉框',
    'searchbox': '输入框',
}
_TAG_LABELS = {
    'button': '按钮', 'a': '链接', 'input': '输入框', 'select': '下拉框',
    'textarea': '文本域',
}

# 采集脚本：白名单 + 可见性过滤 + 定位链生成 + 按 (method,value) 去重 + 上限截断。
# 依赖先注入的 window.__selectorChain（selector_chain.js 服务端副本，单源不漂移）。
_COLLECT_JS = """({ limit }) => {
  const WHITELIST = [
    'button',
    'input:not([type="hidden"])',
    'textarea',
    'select',
    'a[href]',
    '[role="button"]',
    '[role="link"]',
    '[role="textbox"]',
    '[role="combobox"]',
    '[contenteditable="true"]'
  ].join(',');
  const isVisible = (el) => {
    if (!el.getClientRects().length) return false;
    const style = window.getComputedStyle(el);
    if (!style) return false;
    return style.display !== 'none' && style.visibility !== 'hidden'
      && style.visibility !== 'collapse';
  };
  const chain = window.__selectorChain;
  if (!chain) return { page_title: document.title || '', truncated: false, items: [], error: 'selector_chain' };
  const items = [];
  const seen = {};
  let truncated = false;
  for (const el of document.querySelectorAll(WHITELIST)) {
    if (!isVisible(el)) continue;
    let primary;
    try { primary = chain.generateSelector(el); } catch (e) { continue; }
    if (!primary || !primary.method || !primary.value) continue;
    const dedupeKey = primary.method + '|' + primary.value;
    if (seen[dedupeKey]) continue;
    seen[dedupeKey] = true;
    if (items.length >= limit) { truncated = true; break; }
    let locators = [];
    try { locators = chain.generateCandidates(el, primary) || []; } catch (e) { locators = []; }
    let detail = {};
    try { detail = chain.collectElementDetail(el) || {}; } catch (e) { detail = {}; }
    items.push({
      method: primary.method,
      value: primary.value,
      elem_index: primary.elemIndex || 0,
      locators: locators,
      tag_html: (el.outerHTML || '').slice(0, %d),
      role: detail.role || '',
      text: detail.text || '',
      tag: detail.tag || (el.tagName || '').toLowerCase()
    });
  }
  return { page_title: document.title || '', truncated: truncated, items: items, error: '' };
}""" % TAG_HTML_LIMIT


class ScanConflict(Exception):
    """该项目已有扫描进行中（视图映射 409）。"""


class ScanTimeout(Exception):
    """扫描超过 deadline（线程无法强杀，采集完成后判定并置 failed）。"""


class ScanCancelled(Exception):
    """取消标志在采集关键点被观测到（线程尽早退出，不再继续 evaluate）。"""


# ---------------- 暂存存取（Redis 优先 + 进程内兜底） ----------------

_MEMORY = {}
_MEMORY_LOCK = threading.Lock()


def _scan_key(project_id, scan_id) -> str:
    return f'element_scan:{int(project_id)}:{scan_id}'


def _memory_put(key, scan):
    with _MEMORY_LOCK:
        _MEMORY[key] = (time.time() + SCAN_TTL_SECONDS, copy.deepcopy(scan))


def _memory_get(key):
    with _MEMORY_LOCK:
        entry = _MEMORY.get(key)
        if entry is None:
            return None
        expires_at, scan = entry
        if expires_at <= time.time():
            _MEMORY.pop(key, None)
            return None
        return copy.deepcopy(scan)


def _memory_delete(key):
    with _MEMORY_LOCK:
        _MEMORY.pop(key, None)


def reset_for_tests():
    """测试专用：清空进程内暂存/锁/并发槽（Redis 侧由 fakeredis/测试前缀自行隔离）。"""
    global _active_scans
    with _MEMORY_LOCK:
        _MEMORY.clear()
    with _scan_owner_guard:
        _scan_owner.clear()
    with _project_locks_guard:
        _project_locks.clear()
    with _active_scans_guard:
        _active_scans = 0


def _read(key):
    if redis_runtime.is_available():
        try:
            raw = redis_runtime.get_client().get(key)
        except Exception as e:  # noqa: BLE001 连接抖动按进程内兜底，不断扫描
            logger.warning(f'扫描暂存读取失败（降级进程内）: {e}')
            redis_runtime.mark_unavailable()
        else:
            if not raw:
                return _memory_get(key)
            try:
                data = json.loads(raw)
            except (TypeError, ValueError):
                logger.warning('扫描暂存内容损坏（按不存在处理）')
                return None
            if not isinstance(data, dict):
                logger.warning('扫描暂存内容损坏（按不存在处理）')
                return None
            return data
    return _memory_get(key)


def _write(key, scan):
    # 进程内始终留副本：Redis 抖动/跨进程不可见时 GET 仍有落点（同进程内一致）
    _memory_put(key, scan)
    if not redis_runtime.is_available():
        return
    try:
        redis_runtime.get_client().set(
            key, json.dumps(scan, ensure_ascii=False), ex=SCAN_TTL_SECONDS)
    except Exception as e:  # noqa: BLE001 写失败保留进程内副本
        logger.warning(f'扫描暂存写入失败（保留进程内副本）: {e}')
        redis_runtime.mark_unavailable()


def delete_scan(project_id, scan_id):
    key = _scan_key(project_id, scan_id)
    _memory_delete(key)
    if not redis_runtime.is_available():
        return
    try:
        redis_runtime.get_client().delete(key)
    except Exception as e:  # noqa: BLE001 删除失败由 TTL 兜底
        logger.warning(f'扫描暂存删除失败（等 TTL 过期）: {e}')
        redis_runtime.mark_unavailable()


def save_scan(scan):
    key = _scan_key(scan['project_id'], scan['scan_id'])
    current = _read(key)
    # 取消优先：取消与 ready 写回竞态时不得复活已取消暂存（N-6）
    if current is not None and current.get('cancelled') and not scan.get('cancelled'):
        logger.info(f'扫描已取消，丢弃本次写回: scan={scan.get("scan_id")}')
        return current
    scan['updated_at'] = timezone.now().isoformat()
    _write(key, scan)
    return scan


def create_scan(project, user, url, auth_profile_id=None):
    """建暂存（status=scanning）；scan_id 用 uuid hex，跨项目同名 id 互不可见（键含 pid）。"""
    now = timezone.now().isoformat()
    scan = {
        'scan_id': uuid.uuid4().hex,
        'project_id': project.id,
        'status': 'scanning',
        'url': url,
        'auth_profile_id': auth_profile_id,
        'page_title': '',
        'naming_source': '',
        'truncated': False,
        'total': 0,
        'items': [],
        'error': '',
        'result': None,
        'cancelled': False,
        'created_by': getattr(user, 'id', None),
        'created_at': now,
        'updated_at': now,
    }
    _write(_scan_key(project.id, scan['scan_id']), scan)
    return scan


def _expire_if_stale(scan) -> bool:
    """扫描中超过 SCAN_STALE_SECONDS 自动 failed（进程重启后线程已丢失，避免永远轮询）。"""
    if scan.get('status') != 'scanning':
        return False
    try:
        updated = datetime.fromisoformat(scan.get('updated_at') or '')
        age = timezone.now() - updated
    except (TypeError, ValueError):
        return False
    if age <= timedelta(seconds=SCAN_STALE_SECONDS):
        return False
    scan['status'] = 'failed'
    scan['error'] = SCAN_INTERRUPTED_MESSAGE
    return True


def get_scan(project_id, scan_id):
    scan = _read(_scan_key(project_id, scan_id))
    if scan is None:
        return None
    if _expire_if_stale(scan):
        _release_project_lock(project_id, scan_id)  # stale 收口同时回收锁（N-5）
        save_scan(scan)
        logger.warning(f'元素扫描超时中断置 failed: project={project_id}, scan={scan_id}')
    return scan


def scan_payload(scan):
    """GET/PATCH 响应体（storage_state 永不透出）。"""
    items = scan.get('items') or []
    return {
        'scan_id': scan.get('scan_id'),
        'status': scan.get('status'),
        'url': scan.get('url') or '',
        'page_title': scan.get('page_title') or '',
        'naming_source': scan.get('naming_source') or '',
        'truncated': bool(scan.get('truncated')),
        'total': len(items),
        'items': items,
        'error': scan.get('error') or '',
        'result': scan.get('result'),
    }


# ---------------- URL / 登录态 ----------------

def _origin(url) -> str:
    """URL → scheme://host:port 归一化（登录态 host 匹配基准；非法/非 http(s) 返回空串）。"""
    try:
        parsed = urlparse(str(url or '').strip())
        port = parsed.port
    except ValueError:
        return ''
    scheme = (parsed.scheme or '').lower()
    if scheme not in _DEFAULT_PORTS:
        return ''
    host = (parsed.hostname or '').lower()
    if not host:
        return ''
    return f'{scheme}://{host}:{port or _DEFAULT_PORTS[scheme]}'


def resolve_scan_target(project, url, auth_profile_id=None):
    """扫描目标校验：URL 合法 + 登录态属于本项目且 host 归一匹配，否则 ValueError（400）。"""
    target_url = str(url or '').strip()
    if not is_valid_host(target_url):
        raise ValueError('目标地址不合法（需 http(s):// 完整地址）')
    allowed = _allowed_origins(project)
    if _origin(target_url) not in allowed:
        raise ValueError('目标地址不在项目环境配置内，请先在项目设置中添加该环境')

    storage_state = None
    if auth_profile_id not in (None, ''):
        try:
            profile_id = int(auth_profile_id)
        except (TypeError, ValueError):
            raise ValueError('登录态不存在或不属于该项目')
        profile = AuthProfile.objects.filter(id=profile_id, project=project).first()
        if profile is None:
            raise ValueError('登录态不存在或不属于该项目')
        if _origin(profile.host) != _origin(target_url):
            raise ValueError('登录态与目标地址不匹配（host 需一致）')
        storage_state = profile.storage_state or None
    return {
        'url': target_url,
        'storage_state': storage_state,
        'ignore_https_errors': bool(getattr(project, 'ignore_https_errors', False)),
    }


# ---------------- 页面采集 ----------------

def _close(playwright, browser, context):
    """finally 关闭：context → browser → playwright，逐层吞异常（不影响已有返回值）。"""
    for closer in (context, browser):
        if closer is None:
            continue
        try:
            closer.close()
        except Exception:  # noqa: BLE001 浏览器已崩/已关，无需处理
            pass
    if playwright is not None:
        try:
            playwright.stop()
        except Exception:  # noqa: BLE001 同上
            pass


def _clean_page_title(page_title, url) -> str:
    """page 字段：页面 title 截 100；无 title 回退 URL host（M-3 拍板）。"""
    title = _WS_RE.sub(' ', str(page_title or '')).strip()[:PAGE_TITLE_LIMIT].strip()
    if title:
        return title
    try:
        host = urlparse(str(url or '')).hostname or ''
    except ValueError:
        host = ''
    return host[:PAGE_TITLE_LIMIT]


_LOGIN_ROUTE_SEGMENTS = {'login', 'signin', 'sso', 'passport', 'auth'}


def _is_login_route(url) -> bool:
    """目标 URL 自身是否登录路由（选登录态扫登录页建表单元素是常见场景，不能判失效）。"""
    try:
        path = urlparse(str(url or '')).path.lower()
    except ValueError:
        return False
    segments = [seg.rsplit('.', 1)[0] for seg in path.split('/') if seg]
    return any(seg in _LOGIN_ROUTE_SEGMENTS for seg in segments)


def _login_expired(page) -> bool:
    """登录态失效判定：落在登录页且等待窗口后仍未跳走（供 collect_elements 只读检测）。"""
    try:
        if not _looks_like_login_page(page):
            return False
        _wait_login_redirect(page, page.url, timeout_ms=3000)  # SPA 路由守卫跳转窗口
        return bool(_looks_like_login_page(page))
    except Exception as e:  # noqa: BLE001 检测失败不误伤正常扫描
        logger.warning(f'登录态失效检测异常（按未失效继续）: {e.__class__.__name__}')
        return False


def collect_elements(url, storage_state=None, ignore_https_errors=False,
                     should_stop=None):
    """headless 打开目标页采集可交互元素（纯只读）；浏览器/导航异常由调用方收口。

    ``should_stop`` 在导航/注入前轮询，取消后尽早抛 ``ScanCancelled`` 退出（线程不可强杀）。
    """
    playwright = browser = context = None
    try:
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={'width': 1280, 'height': 720},
            ignore_https_errors=bool(ignore_https_errors),
            storage_state=storage_state or None,
        )
        page = context.new_page()
        page.goto(url, wait_until='domcontentloaded', timeout=GOTO_TIMEOUT_MS)
        page.wait_for_timeout(RENDER_WAIT_MS)  # SPA 组件 domcontentloaded 后常未挂载
        if should_stop and should_stop():
            raise ScanCancelled('扫描已取消')
        # 目标本身是登录路由时允许扫描（选登录态建登录表单元素）；仅被重定向到登录页才判失效
        if storage_state and not _is_login_route(url) and _login_expired(page):
            raise RuntimeError('登录态已失效或被重定向到登录页，请刷新登录态后重试')
        if should_stop and should_stop():
            raise ScanCancelled('扫描已取消')
        page.evaluate(_selector_chain_js())    # 幂等注入（__selectorChainInjected 守卫）
        raw = page.evaluate(_COLLECT_JS, {'limit': SCAN_MAX_ITEMS})
    finally:
        _close(playwright, browser, context)

    data = raw if isinstance(raw, dict) else {}
    if data.get('error'):
        raise RuntimeError('定位链脚本注入失败（selector_chain.js）')

    items = []
    for index, row in enumerate(data.get('items') or []):
        if not isinstance(row, dict):
            continue
        method = str(row.get('method') or '')
        value = str(row.get('value') or '')
        if not method or not value:
            continue
        items.append({
            'key': index + 1,
            'method': method,
            'value': value,
            'elem_index': row.get('elem_index') or 0,
            'locators': row.get('locators') or [],
            'tag_html': str(row.get('tag_html') or '')[:TAG_HTML_LIMIT],
            'role': str(row.get('role') or ''),
            'text': str(row.get('text') or ''),
            'tag': str(row.get('tag') or ''),
        })
    result = {
        'page_title': _clean_page_title(data.get('page_title'), url),
        'truncated': bool(data.get('truncated')),
        'items': items,
    }
    logger.info(f'元素扫描采集完成: host={_origin(url)}, 元素={len(items)}, '
                f'truncated={result["truncated"]}')
    return result


# ---------------- 命名（规则 + AI 可选） ----------------

def _role_label(item) -> str:
    role = str(item.get('role') or '').strip().lower()
    if role in _ROLE_LABELS:
        return _ROLE_LABELS[role]
    tag = str(item.get('tag') or '').strip().lower()
    if tag in _TAG_LABELS:
        return _TAG_LABELS[tag]
    if 'contenteditable="true"' in str(item.get('tag_html') or ''):
        return '可编辑区'
    return '元素'


def _name_fragment(item) -> str:
    """命名片段：可见文本 → aria-label → id → 序号（R-2 规则命名降级链）。"""
    text = _WS_RE.sub(' ', str(item.get('text') or '')).strip()
    if text:
        return text[:30]
    html = str(item.get('tag_html') or '')
    for pattern in (_ARIA_ATTR_RE, _ID_ATTR_RE):
        match = pattern.search(html)
        if match:
            return match.group(1)[:30]
    return f'序号{item.get("key") or 1}'


def _rule_name(item) -> str:
    return f'{_role_label(item)}-{_name_fragment(item)}'


def _unique_local_name(used, name) -> str:
    """暂存区名称去重：同批同名追加 -2/-3…（入库时再按项目库唯一化一次）。"""
    base = (_WS_RE.sub(' ', str(name or '')).strip() or '元素')[:NAME_LIMIT]
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f'{base}-{suffix}'[:NAME_LIMIT]
        suffix += 1
    used.add(candidate)
    return candidate


def _ai_prompt(page_title, rows) -> str:
    return (
        '你是 UI 自动化测试平台的元素命名助手。请为下列页面元素生成简短、可读的中文元素名称。\n'
        '要求：\n'
        '1. 只输出 JSON 数组，不要输出任何解释或代码围栏；\n'
        '2. 每项形如 {"index": 0, "name": "登录按钮", "keep": true}；\n'
        '3. index 必须与输入一致；name 不超过 100 字，不含尖括号等非法字符；\n'
        '4. 元素不可交互或无意义时 keep 置 false（将从待入库列表剔除）；\n'
        '5. 名称体现元素用途（按钮/输入框/链接等），不要照抄整段文本。\n'
        f'页面标题：{page_title or "(无标题)"}\n'
        f'元素列表（JSON）：{json.dumps(rows, ensure_ascii=False)}'
    )


def _parse_ai_names(raw, total):
    """解析 AI 输出为 {index: (name, keep)}；非法项逐条剔除，整体不可解析返回 None。"""
    text = strip_code_fence(str(raw or ''))
    start, end = text.find('['), text.rfind(']')
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except (TypeError, ValueError):
        return None
    if not isinstance(data, list):
        return None
    parsed = {}
    for row in data:
        if not isinstance(row, dict):
            continue
        try:
            index = int(row.get('index'))
        except (TypeError, ValueError):
            continue
        if index < 0 or index >= total:
            continue
        name = row.get('name')
        name = _WS_RE.sub(' ', name).strip()[:AI_NAME_MAX_LENGTH] if isinstance(name, str) else ''
        if not name or _ILLEGAL_NAME_RE.search(name):
            continue
        keep = row.get('keep', True)
        if isinstance(keep, str):
            keep = keep.strip().lower() not in ('false', '0', 'no')
        parsed[index] = (name, bool(keep))
    return parsed or None


def _ai_names(items, page_title):
    """单次批量 AI 命名；不可用/超时/异常/解析失败返回 None（调用方整体降级规则命名）。

    提示词按 AI_PROMPT_MAX_CHARS 截断（未纳入的元素按规则命名）；AI 调用最多等待
    AI_NAME_TIMEOUT_SECONDS，超时立即降级，不拖垮整轮扫描。
    """
    try:
        provider = get_current()
        available, reason = provider.is_available()
        if not available:
            logger.info(f'AI 命名跳过（Provider 不可用）: {reason}')
            return None
        rows, used = [], 0
        for index, item in enumerate(items):
            row = {
                'index': index,
                'tag': item.get('tag') or '',
                'role': item.get('role') or '',
                'text': str(item.get('text') or '')[:60],
                'tag_html': str(item.get('tag_html') or '')[:200],
            }
            size = len(json.dumps(row, ensure_ascii=False))
            if rows and used + size > AI_PROMPT_MAX_CHARS:
                break
            rows.append(row)
            used += size
        if not rows:
            return None
        prompt = _ai_prompt(page_title, rows)
        result = {}

        def call():
            try:
                result['raw'] = provider.generate(
                    prompt, context={'page_title': page_title, 'elements': rows})
            except Exception as exc:  # noqa: BLE001 交给外层统一降级
                result['error'] = exc

        worker = threading.Thread(target=call, daemon=True, name='element-scan-ai')
        worker.start()
        worker.join(AI_NAME_TIMEOUT_SECONDS)
        if worker.is_alive():
            logger.warning(f'AI 命名超时（>{AI_NAME_TIMEOUT_SECONDS}s），降级规则命名')
            return None
        if 'error' in result:
            raise result['error']
        return _parse_ai_names(result.get('raw') or '', len(rows))
    except Exception as e:  # noqa: BLE001 AI 不可用必须无感降级
        logger.warning(f'AI 命名失败（降级规则命名）: {e.__class__.__name__}')
        return None


def suggest_names(items, page_title='', use_ai=True):
    """规则命名 + AI 可选批量命名（≤120 条）。

    返回 {'items': [...], 'naming_source': 'ai'|'rule'}；AI 命中项与规则项可混合，
    keep=false 的项从结果剔除（不进入暂存区）。
    """
    prepared = [dict(item) for item in (items or []) if isinstance(item, dict)]
    ai_map = None
    if use_ai and 0 < len(prepared) <= AI_NAME_LIMIT:
        ai_map = _ai_names(prepared, page_title)

    named, used = [], set()
    for index, item in enumerate(prepared):
        name, keep, source = '', True, 'rule'
        if ai_map and index in ai_map:
            name, keep = ai_map[index]
            source = 'ai'
        if not keep:
            continue
        item['name'] = _unique_local_name(used, name or _rule_name(item))
        item['selected'] = True
        item['naming_source'] = source
        named.append(item)
    aggregate = 'ai' if any(item.get('naming_source') == 'ai' for item in named) else 'rule'
    return {'items': named, 'naming_source': aggregate}


# ---------------- 扫描线程 ----------------

_project_locks = {}
_project_locks_guard = threading.Lock()
_scan_owner = {}  # project_id -> 当前持锁 scan_id（取消后旧线程不得释放新扫描的锁）
_scan_owner_guard = threading.Lock()


def _project_lock(project_id) -> threading.Lock:
    """项目级扫描锁（同项目同时只允许一个扫描：浏览器资源 + 暂存歧义双重考虑）。"""
    with _project_locks_guard:
        return _project_locks.setdefault(int(project_id), threading.Lock())


_active_scans = 0
_active_scans_guard = threading.Lock()


def _acquire_scan_slot():
    """全局并发上限：取消后旧线程收尾期间仍占位，避免同项目连续起多个浏览器。"""
    global _active_scans
    with _active_scans_guard:
        if _active_scans >= MAX_CONCURRENT_SCANS:
            raise ScanConflict('扫描任务繁忙，请稍后重试')
        _active_scans += 1


def _release_scan_slot():
    global _active_scans
    with _active_scans_guard:
        if _active_scans > 0:
            _active_scans -= 1


def _set_scan_owner(project_id, scan_id):
    with _scan_owner_guard:
        _scan_owner[int(project_id)] = scan_id


def _release_project_lock(project_id, scan_id=None):
    """释放项目级扫描锁；指定 scan_id 时仅当自己仍是持锁方才释放（防旧线程误放新锁）。"""
    if scan_id is not None:
        with _scan_owner_guard:
            if _scan_owner.get(int(project_id)) != scan_id:
                return
            _scan_owner.pop(int(project_id), None)
    lock = _project_lock(project_id)
    if lock.locked():
        try:
            lock.release()
        except RuntimeError:
            pass


def _safe_error(error) -> str:
    """异常文案脱敏：整段 URL（含 query 敏感值）替换掉，空白坍缩后截 200。"""
    text = _URL_IN_TEXT_RE.sub('<url>', str(error or ''))
    return _WS_RE.sub(' ', text).strip()[:200] or error.__class__.__name__


def _discard_if_cancelled(project_id, scan) -> bool:
    """取消后写回丢弃：暂存不存在或已置 cancelled → 删除暂存并结束线程。"""
    if scan is None:
        return True
    if not scan.get('cancelled'):
        return False
    delete_scan(project_id, scan.get('scan_id'))
    logger.info(f'元素扫描已取消（丢弃暂存）: project={project_id}, '
                f'scan={scan.get("scan_id")}')
    return True


def _run_scan(project_id, scan_id, target):
    """扫描线程：采集 → 命名 → 写 ready；异常写 failed；取消/超时丢弃。

    取消在采集关键点（goto/注入前）被观测后立即退出；命名阶段超时只降级规则命名，
    不把已采集结果判失败（AI 慢不得拖垮整轮扫描）。
    """
    deadline = time.monotonic() + SCAN_DEADLINE_SECONDS

    def cancelled() -> bool:
        return bool((get_scan(project_id, scan_id) or {}).get('cancelled'))

    try:
        collected = collect_elements(
            target['url'], target.get('storage_state'),
            target.get('ignore_https_errors', False), should_stop=cancelled)
        if _discard_if_cancelled(project_id, get_scan(project_id, scan_id)):
            return
        if time.monotonic() > deadline:
            raise ScanTimeout(f'扫描超时（超过 {SCAN_DEADLINE_SECONDS} 秒）')

        # 采集已用满 deadline 时直接规则命名，不再等 AI；AI 自身超时由 _ai_names 兜底
        named = suggest_names(collected['items'], collected['page_title'],
                              use_ai=time.monotonic() <= deadline)

        scan = get_scan(project_id, scan_id)
        if _discard_if_cancelled(project_id, scan):
            return
        scan.update(
            status='ready',
            items=named['items'],
            naming_source=named['naming_source'],
            page_title=collected['page_title'],
            truncated=bool(collected['truncated']),
            total=len(named['items']),
            error='',
        )
        # 先放锁再写 ready：避免前端看到 ready 后立刻重扫仍拿 409（审核 P1）
        _release_project_lock(project_id, scan_id)
        if save_scan(scan).get('cancelled'):
            # 写回期间被取消：与 _discard_if_cancelled 同口径删除，不留 scanning 僵尸暂存
            delete_scan(project_id, scan_id)
            logger.info(f'元素扫描已取消（写回被丢弃）: project={project_id}, scan={scan_id}')
            return
        logger.info(f'元素扫描完成: project={project_id}, scan={scan_id}, '
                    f'元素={len(named["items"])}, 命名={named["naming_source"]}')
    except ScanCancelled:
        logger.info(f'元素扫描已取消（采集阶段退出）: project={project_id}, scan={scan_id}')
        scan = get_scan(project_id, scan_id)
        if scan is not None and scan.get('cancelled'):
            delete_scan(project_id, scan_id)
    except Exception as e:  # noqa: BLE001 线程内异常必须收口为 failed，不能悬空
        logger.warning(f'元素扫描失败: project={project_id}, scan={scan_id}, '
                       f'err={_safe_error(e)}')
        try:
            scan = get_scan(project_id, scan_id)
            if scan is not None and not scan.get('cancelled'):
                scan['status'] = 'failed'
                scan['error'] = f'扫描失败：{_safe_error(e)}'
                save_scan(scan)
        except Exception as save_error:  # noqa: BLE001 暂存不可写时仅日志
            logger.warning(f'元素扫描失败状态写回失败: {save_error}')
    finally:
        _release_project_lock(project_id, scan_id)
        _release_scan_slot()


def start_scan(project, user, url, auth_profile_id=None):
    """启动扫描：项目级锁 5s 超 409，全局采集槽满 409；起 daemon 线程（锁与槽由线程 finally 释放）。"""
    target = resolve_scan_target(project, url, auth_profile_id)
    lock = _project_lock(project.id)
    if not lock.acquire(timeout=SCAN_LOCK_TIMEOUT):
        raise ScanConflict('该项目已有扫描进行中，请等待完成或取消')
    scan = None
    slot_acquired = False
    started = False
    try:
        _acquire_scan_slot()
        slot_acquired = True
        scan = create_scan(project, user, target['url'], auth_profile_id)
        _set_scan_owner(project.id, scan['scan_id'])
        worker = threading.Thread(
            target=_run_scan, args=(project.id, scan['scan_id'], target),
            daemon=True, name=f'element-scan-{scan["scan_id"]}')
        worker.start()
        started = True
    except Exception:
        if slot_acquired and not started:
            _release_scan_slot()
        _release_project_lock(project.id, scan['scan_id'] if scan else None)
        raise
    logger.info(f'元素扫描已启动: project={project.id}, scan={scan["scan_id"]}')
    return scan


# ---------------- 暂存编辑 / 确认入库 / 取消 ----------------

def update_scan_items(scan, items):
    """按 key 更新 selected/name，删除 deleted 标记项；仅 ready 可改（只动暂存不落库）。"""
    if scan.get('status') != 'ready':
        raise ValueError('仅扫描完成的暂存区可编辑')
    if not isinstance(items, list):
        raise ValueError('items 必须是数组')

    by_key = {item.get('key'): item for item in scan.get('items') or []}
    deleted = set()
    for patch in items:
        if not isinstance(patch, dict):
            continue
        item = by_key.get(patch.get('key'))
        if item is None:
            continue
        if patch.get('deleted'):
            deleted.add(item.get('key'))
            continue
        if 'selected' in patch:
            item['selected'] = bool(patch.get('selected'))
        name = patch.get('name')
        if isinstance(name, str) and name.strip():
            item['name'] = _WS_RE.sub(' ', name).strip()[:NAME_LIMIT]

    if deleted:
        scan['items'] = [item for item in scan.get('items') or []
                         if item.get('key') not in deleted]
    scan['total'] = len(scan.get('items') or [])
    return save_scan(scan)


def _unique_name(project_id, base_name) -> str:
    """项目内名称唯一化：同名追加 -2/-3…（与录制自动建库同口径，最多 50 次后随机后缀）。"""
    if not Element.objects.filter(project_id=project_id, name=base_name).exists():
        return base_name
    for suffix in range(2, NAME_SUFFIX_LIMIT + 2):
        candidate = f'{base_name}-{suffix}'[:NAME_LIMIT]
        if not Element.objects.filter(project_id=project_id, name=candidate).exists():
            return candidate
    return f'{base_name}-{uuid.uuid4().hex[:8]}'[:NAME_LIMIT]


def _create_scan_element(project_id, user, page, item):
    """逐条建库（独立 savepoint）：撞定位=转 skipped，撞名/其它=换名重试后 failed。"""
    base_name = str(item.get('name') or '').strip()[:NAME_LIMIT] or f'元素-{item.get("key")}'
    method = str(item.get('method') or '')
    value = str(item.get('value') or '')
    for attempt in range(1, CREATE_RETRIES + 1):
        name = _unique_name(project_id, base_name)
        try:
            with transaction.atomic():
                element = Element.objects.create(
                    project_id=project_id,
                    name=name,
                    page=page,
                    method=method,
                    value=value,
                    elem_index=int(item.get('elem_index') or 0),
                    locators=item.get('locators') or [],
                    tag_html=str(item.get('tag_html') or '')[:TAG_HTML_LIMIT],
                    source='scan',
                    auto_created=True,
                    created_by=user,
                )
            return 'created', element
        except IntegrityError as e:
            # 并发竞态：另一请求已建同定位元素 → 按已存在跳过；仅撞名 → 换后缀重试
            existing = ElementMatcher.exact_match(project_id, method, value)
            if existing is not None:
                return 'skipped', existing
            logger.warning(f'扫描入库创建失败（第 {attempt} 次）: {e.__class__.__name__}')
    return 'failed', None


def confirm_scan(scan, user):
    """确认入库：严格撞库跳过、逐条独立事务、名称唯一化；已 confirmed 返回首次结果（幂等）。"""
    if scan.get('status') == 'confirmed' and isinstance(scan.get('result'), dict):
        return dict(scan['result'], idempotent=True)
    if scan.get('status') != 'ready':
        raise ValueError('扫描未完成，无法入库')

    project_id = scan['project_id']
    page = str(scan.get('page_title') or '')[:PAGE_TITLE_LIMIT]
    created, skipped, failed = [], [], []
    for item in scan.get('items') or []:
        if not item.get('selected', True):
            continue
        method = str(item.get('method') or '')
        value = str(item.get('value') or '')
        entry = {'key': item.get('key'), 'name': item.get('name') or ''}
        if not method or not value:
            failed.append(dict(entry, reason='定位为空，无法入库'))
            continue

        existing = ElementMatcher.exact_match(project_id, method, value)
        if existing is not None:
            skipped.append(dict(entry, existing_id=existing.id, existing_name=existing.name))
            continue

        try:
            state, element = _create_scan_element(project_id, user, page, item)
        except Exception as e:  # noqa: BLE001 单条异常不得中断整批入库（N-7）
            logger.warning(f'扫描入库单条异常（继续其余）: key={item.get("key")}, '
                           f'err={e.__class__.__name__}')
            failed.append(dict(entry, reason=f'写入异常: {e.__class__.__name__}'))
            continue
        if state == 'created':
            created.append(dict(entry, element_id=element.id, name=element.name))
        elif state == 'skipped':
            skipped.append(dict(entry, existing_id=element.id, existing_name=element.name))
        else:
            failed.append(dict(entry, reason='创建失败（名称或定位冲突）'))

    result = {
        'created': created,
        'skipped': skipped,
        'failed': failed,
        'idempotent': False,
    }
    scan['status'] = 'confirmed'
    scan['result'] = result
    save_scan(scan)
    logger.info(f'元素扫描入库: project={project_id}, scan={scan.get("scan_id")}, '
                f'新建={len(created)}, 已存在={len(skipped)}, 失败={len(failed)}')
    return result


def cancel_scan(project_id, scan_id):
    """取消/丢弃暂存：scanning 置标志由线程写回时丢弃；已就绪直接删除（重复取消幂等）。"""
    scan = get_scan(project_id, scan_id)
    if scan is None:
        return None
    if scan.get('status') == 'scanning':
        scan['cancelled'] = True
        save_scan(scan)
        # 审核 P2：立即放锁，用户取消后可马上重扫；在途采集线程由 cancelled 标志丢弃结果
        _release_project_lock(project_id, scan_id)
        logger.info(f'元素扫描取消（等待线程丢弃）: project={project_id}, scan={scan_id}')
        return scan
    delete_scan(project_id, scan_id)
    logger.info(f'元素扫描暂存已丢弃: project={project_id}, scan={scan_id}')
    return scan
