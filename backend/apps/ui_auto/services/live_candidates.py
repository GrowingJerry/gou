"""实时候选定位（US-SUITE-03）：打开失败现场 URL，按同 tag 采集并打分。

口径（R-2）：只允许项目环境配置（core.Project.environments）内的同源地址——
`javascript:`/`file:`/无关内网地址一律 UrlNotAllowed；纯只读（只采集 outerHTML，
不点不填），每次请求新起 headless Chromium，context/browser 在 finally 关闭。
"""
import logging
import re
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from apps.ui_auto.services.element_matcher import element_similarity

logger = logging.getLogger(__name__)

MAX_ELEMENTS = 200      # 单页同 tag 元素采集上限（防超大 DOM 拖垮打分）
TAG_HTML_LIMIT = 2000   # 单候选 outerHTML 截断长度（与元素库快照同量级）
TEXT_LIMIT = 30         # :has-text 文本截断
MAX_CANDIDATES = 5      # Top N 候选
RENDER_WAIT_MS = 1200   # SPA 页面 domcontentloaded 后组件常未渲染，短暂等待再采集
_DEFAULT_PORTS = {'http': 80, 'https': 443}
_TAG_RE = re.compile(r'^[a-zA-Z][\w-]*$')
_TAG_OF_HTML_RE = re.compile(r'<\s*([a-zA-Z][\w-]*)')
_SIMPLE_NAME_RE = re.compile(r'^[A-Za-z_][\w-]*$')

# 采集脚本：同 tag 元素逐个取 outerHTML/id/name/class/text（文本截断防超长）
_COLLECT_JS = """({ tag, limit }) => {
  const rows = [];
  const nodes = document.querySelectorAll(tag);
  for (const el of nodes) {
    if (rows.length >= limit) { break; }
    const cls = typeof el.className === 'string' ? el.className : '';
    rows.push({
      outerHTML: (el.outerHTML || '').slice(0, %d),
      id: el.id || '',
      name: el.getAttribute('name') || '',
      className: cls,
      text: (el.innerText || el.textContent || '').trim(),
    });
  }
  return rows;
}""" % TAG_HTML_LIMIT


class UrlNotAllowed(Exception):
    """目标地址不在项目环境白名单内（服务层降级为 reason='not_allowed'）。"""


def _origin(url):
    """URL → scheme://host:port 归一化（非法/非 http(s) 返回空串）。"""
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


def _allowed_origins(project, extra_allowed=None):
    """可放行的同源集合：项目环境配置 + 调用方补充（如本报告的执行 host）。"""
    origins = {origin for origin in (_origin(item) for item in (project.environments or []))
               if origin}
    origins.update(origin for origin in (_origin(item) for item in (extra_allowed or []))
                   if origin)
    return origins


def ensure_url_allowed(element, url, extra_allowed=None):
    """URL 白名单校验：必须为 http(s) 完整地址且与项目环境/报告 host 同源，否则 UrlNotAllowed。"""
    target = _origin(url)
    if not target:
        raise UrlNotAllowed('目标地址不合法（需 http(s):// 完整地址）')
    if target not in _allowed_origins(element.project, extra_allowed):
        raise UrlNotAllowed('目标地址不在项目环境配置内，无法实时采集候选')
    return url


def _tag_of_html(html):
    match = _TAG_OF_HTML_RE.search(html or '')
    return match.group(1).lower() if match else ''


def _escape_quoted(value):
    """双引号字面量转义（属性值/文本共用）。"""
    return str(value).replace('\\', '\\\\').replace('"', '\\"')


def _id_selector(value):
    return f'#{value}' if _SIMPLE_NAME_RE.match(value) else f'[id="{_escape_quoted(value)}"]'


def _class_selector(tag, value):
    if _SIMPLE_NAME_RE.match(value):
        return f'{tag}.{value}'
    return f'{tag}[class~="{_escape_quoted(value)}"]'


def _build_locator(row):
    """候选元素 → (method, value)：id → name → class → :has-text 逐级回退。"""
    tag = _tag_of_html(row.get('outerHTML') or '') or '*'
    ident = str(row.get('id') or '').strip()
    if ident:
        return 'css selector', _id_selector(ident)
    name = str(row.get('name') or '').strip()
    if name:
        return 'css selector', f'{tag}[name="{_escape_quoted(name)}"]'
    classes = str(row.get('className') or '').split()
    if classes:
        return 'css selector', _class_selector(tag, classes[0])
    text = ' '.join(str(row.get('text') or '').split())[:TEXT_LIMIT]
    if text:
        return 'css selector', f'{tag}:has-text("{_escape_quoted(text)}")'
    return '', ''


def _rank(element, rows, limit):
    """同 tag 采集结果按 tag_html 相似度降序取 Top N（定位重复的候选去重）。"""
    scored = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        html = str(row.get('outerHTML') or '')
        if not html:
            continue
        similarity = round(element_similarity(element.tag_html, html), 3)
        if similarity <= 0:
            continue
        scored.append((similarity, row))
    scored.sort(key=lambda item: item[0], reverse=True)

    candidates, seen = [], set()
    for similarity, row in scored:
        method, value = _build_locator(row)
        if not method or not value or (method, value) in seen:
            continue
        seen.add((method, value))
        candidates.append({'method': method, 'value': value, 'similarity': similarity})
        if len(candidates) >= limit:
            break
    return candidates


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


def compute_candidates(element, url, timeout_ms=8000, limit=5, extra_allowed=None):
    """实时页面候选：同 tag 采集 → tag_html 相似度打分 → Top N。

    返回 {'candidates': [{method, value, similarity}], 'reason': ''}；导航/浏览器/
    脚本任何异常或超时返回 {'candidates': [], 'reason': 'unreachable'}。
    URL 不在项目环境/补充白名单 → UrlNotAllowed（调用方决定降级或 400）。
    """
    ensure_url_allowed(element, url, extra_allowed)
    tag = _tag_of_html(element.tag_html)
    if not tag or not _TAG_RE.match(tag):
        return {'candidates': [], 'reason': ''}  # 无快照标签无法比对，不白起浏览器
    try:
        limit = min(max(int(limit or MAX_CANDIDATES), 1), MAX_CANDIDATES)
    except (TypeError, ValueError):
        limit = MAX_CANDIDATES

    playwright = browser = context = None
    try:
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(
            ignore_https_errors=bool(getattr(element.project, 'ignore_https_errors', False)))
        page = context.new_page()
        page.goto(url, wait_until='domcontentloaded', timeout=timeout_ms)
        # SPA（含本平台自身页面）domcontentloaded 时组件尚未挂载，短暂等待再采集
        page.wait_for_timeout(RENDER_WAIT_MS)
        rows = page.evaluate(_COLLECT_JS, {'tag': tag, 'limit': MAX_ELEMENTS})
    except Exception as e:  # noqa: BLE001 导航/浏览器/脚本异常统一按不可达降级
        logger.warning(f'实时候选采集失败: url={url}, tag={tag}, err={e}')
        return {'candidates': [], 'reason': 'unreachable'}
    finally:
        _close(playwright, browser, context)

    candidates = _rank(element, rows if isinstance(rows, list) else [], limit)
    logger.info(f'实时候选采集完成: element={element.id}, url={url}, '
                f'命中={len(candidates)}')
    return {'candidates': candidates, 'reason': ''}
