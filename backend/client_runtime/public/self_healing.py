"""元素自愈模块：当元素定位失败时，通过 HTML 快照相似度匹配找到替代元素。"""
import logging
import re
from typing import Any, Dict, List, Optional

try:
    import Levenshtein
    HAS_LEVENSHTEIN = True
except ImportError:
    HAS_LEVENSHTEIN = False
    import difflib  # 降级方案：纯 Python，较慢

from playwright.sync_api import Page  # noqa: F401

logger = logging.getLogger(__name__)

# 动态 id 识别（BUG-026）：每次页面加载/组件挂载都重新生成的 id，
# 自愈回写这类定位会反复发作（每次运行先超时再自愈，元素值反复横跳）
_DYNAMIC_ID_PATTERNS = (
    re.compile(r'^el-id-\d+-\d+$'),          # Element Plus（el-id-7507-3）
    re.compile(r'^:r[0-9a-z]+:$', re.I),     # React 18 useId / Arco（:r1:）
    re.compile(r'^headlessui-', re.I),       # HeadlessUI
    re.compile(r'^ember\d+$', re.I),         # Ember
    re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-', re.I),  # UUID 段
)


def _is_dynamic_id(id_value: str) -> bool:
    """动态 id 判定：命中已知动态模式则不可作为稳定定位。"""
    if not id_value:
        return False
    return any(p.search(id_value) for p in _DYNAMIC_ID_PATTERNS)

# 置信度阈值（默认 0.7 不变；调用方可用 heal_element(threshold=...) 覆盖，
# 断言自愈等后续批次按同一入口收口，见 #112 评论 #3）
DEFAULT_CONFIDENCE_THRESHOLD = 0.7
CONFIDENCE_THRESHOLD = DEFAULT_CONFIDENCE_THRESHOLD
# #112 评论 #2/#3：断言自愈阈值更高（防假绿），且必须 ≥ 动作阈值——
# 运行期取 max() 收口不变式，动作阈值被调高时断言阈值自动跟随。
DEFAULT_ASSERT_CONFIDENCE_THRESHOLD = 0.85


def assert_confidence_threshold() -> float:
    """断言自愈阈值（#112）：max(0.85, 动作阈值)，保证「断言阈值 ≥ 动作阈值」不变式。"""
    return max(DEFAULT_ASSERT_CONFIDENCE_THRESHOLD, CONFIDENCE_THRESHOLD)

# #107：动态文本归一化（仅用于 text 字段的双轨比对；百分号/千分位保持原样）
_DATE_TIME_RE = re.compile(
    r'\d{4}[-/年]\d{1,2}([-/月]\d{1,2})?(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?')
_TIME_RE = re.compile(r'\b\d{1,2}:\d{2}(?::\d{2})?\b')
_NUMBER_RE = re.compile(r'\d+')


def _normalize_dynamic_text(text: str) -> str:
    """动态文本归一化：日期时间→@t、连续数字→#（计数/百分比/分页等），其余原样。"""
    normalized = _DATE_TIME_RE.sub('@t', text or '')
    normalized = _TIME_RE.sub('@t', normalized)
    return _NUMBER_RE.sub('#', normalized)


def _text_similarity(old_text: str, new_text: str) -> float:
    """text 字段双轨打分：原文比对 vs 归一化后比对取 max（#107）。"""
    if old_text == new_text == '':
        return 1.0
    raw = compute_similarity(old_text, new_text)
    normalized = compute_similarity(
        _normalize_dynamic_text(old_text), _normalize_dynamic_text(new_text))
    return max(raw, normalized)


def _xpath_literal(text: str) -> str:
    """XPath 字符串字面量（单/双引号自适应；都有时 concat）。"""
    if "'" not in text:
        return f"'{text}'"
    if '"' not in text:
        return f'"{text}"'
    parts = text.split("'")
    return 'concat(' + ', "\'", '.join(f"'{p}'" for p in parts) + ')'


def compute_similarity(html1: str, html2: str) -> float:
    """计算两个 HTML 字符串的相似度（0.0~1.0）。Levenshtein 优先，difflib 降级。"""
    if not html1 or not html2:
        return 0.0
    if HAS_LEVENSHTEIN:
        dist = Levenshtein.distance(html1, html2)
        max_len = max(len(html1), len(html2))
        return 1.0 - (dist / max_len)
    return difflib.SequenceMatcher(None, html1, html2).ratio()


def _parse_tag_features(html: str) -> Dict[str, str]:
    """从 HTML 快照提取比对特征：tag、id、class、文本。"""
    import re
    tag_m = re.findall(r'<(\w+)', html or '')
    text_m = re.findall(r'>([^<]*)<', html or '')
    return {
        'tag': tag_m[0].lower() if tag_m else '',
        'id': (re.findall(r'id="([^"]*)"', html or '') or [''])[0],
        'class': (re.findall(r'class="([^"]*)"', html or '') or [''])[0],
        'text': text_m[0].strip() if text_m else '',
    }


def element_similarity(old_html: str, new_html: str) -> float:
    """元素级加权相似度（替代整串比对）。

    整串 outerHTML 比对对"加了个 class"这类无害改版惩罚过重（E2E 实测 id 微调
    +class 后相似度仅 0.58，低于阈值被误拒）。按字段加权：tag/文本权重高（语义锚点），
    id/class 权重低（最易变的部分）。对齐旧 wameinium 的分属性比对思路。
    """
    if not old_html or not new_html:
        return 0.0
    old, new = _parse_tag_features(old_html), _parse_tag_features(new_html)
    score = sum(
        (1.0 if old[k] == new[k] == '' else compute_similarity(old[k], new[k])) * w
        for k, w in (('tag', 2.0), ('id', 1.0), ('class', 1.0))
    )
    # #107：text 双轨（原文 vs 归一化）取 max，计数/日期变化不再拉低总分
    score += _text_similarity(old['text'], new['text']) * 2.0
    return score / 6.0


def _collect_elements(locator, frame=None) -> List[Dict[str, Any]]:
    """把一个 locator 命中的元素逐个采集为候选字典（frame 记录来源 frame，#106）。

    不可见元素不采集：候选最终要执行 click/fill，隐藏节点（如未打开抽屉里的
    关闭按钮）即使相似度高也无法操作，采入后会污染元素库（预验收缺陷）。
    """
    candidates = []
    for el in locator.all():
        try:
            if not el.is_visible():
                logger.debug('跳过不可见候选元素')
                continue
            outer_html = el.evaluate('el => el.outerHTML')
            tag = el.evaluate('el => el.tagName.toLowerCase()')
            attributes = el.evaluate('''el => {
                const attrs = {};
                for (const attr of el.attributes) { attrs[attr.name] = attr.value; }
                return attrs;
            }''')
            candidates.append({
                'element': el,
                'outer_html': outer_html,
                'tag': tag,
                'attributes': attributes,
                'frame': frame,
            })
        except Exception as e:
            logger.debug(f'获取候选元素信息失败: {e}')
            continue
    return candidates


def _primary_locator(scope, method: str, value: str):
    """按原始定位方式构造 locator；role 的复合值不能当 CSS 用（'button:刷新' 非法选择器）。"""
    if method == 'role':
        role_name, _, acc_name = str(value or '').partition(':')
        role_name = role_name.strip()
        if not role_name:
            return None
        return scope.get_by_role(role_name, name=acc_name.strip(), exact=True)
    return scope.locator(value)


def find_candidates(page, original_method: str, original_value: str,
                    original_tag_html: str = '') -> List[Dict[str, Any]]:
    """在页面中查找候选元素（Playwright locator 自动识别 css/xpath）。

    原始定位无命中时，从 original_tag_html 提取标签名做宽松回退（对齐旧 wameinium
    的 find_elements_by_tag_name 逻辑）——否则定位符损坏时永远找不到候选，自愈不会触发。
    #106：主文档完全无命中后才遍历 page.frames（含嵌套；Playwright frames 含全部），
    逐 frame 先原定位值、后 tag 宽松回退；候选携带来源 frame。先主后 frame 保证零回归。
    性能边界：tag 宽松回退会按标签扫全页/全 frame，元素量大时仅自愈失败路径承担。

    返回：[{'element', 'outer_html', 'tag', 'attributes', 'frame'}]
    """
    try:
        primary = _primary_locator(page, original_method, original_value)
        candidates = _collect_elements(primary) if primary is not None else []
    except Exception as e:
        logger.warning(f'原始定位查找失败: {e}')
        candidates = []

    if candidates:
        return candidates

    # 宽松回退：按原始快照的标签名搜索
    import re
    tag_match = re.findall(r'<(\w+)', original_tag_html or '')
    fallback_tag = tag_match[0].lower() if tag_match else ''
    if fallback_tag:
        logger.info(f'原始定位无命中，按 tag={fallback_tag} 宽松搜索候选')
        try:
            candidates = _collect_elements(page.locator(fallback_tag))
        except Exception as e:
            logger.warning(f'宽松回退查找失败: {e}')
            candidates = []
    if candidates:
        return candidates

    # #106：主文档无命中 → 遍历子 frame（含嵌套）
    for frame in getattr(page, 'frames', []) or []:
        try:
            if frame == page.main_frame:
                continue
            frame_candidates = []
            try:
                primary = _primary_locator(frame, original_method, original_value)
                if primary is not None:
                    frame_candidates = _collect_elements(primary, frame)
            except Exception:
                if str(original_value or '').lstrip().startswith(('//', '(')):
                    frame_candidates = _collect_elements(
                        frame.locator(f'xpath={original_value}'), frame)
            if not frame_candidates and fallback_tag:
                frame_candidates = _collect_elements(frame.locator(fallback_tag), frame)
            candidates.extend(frame_candidates)
        except Exception as e:
            logger.debug(f'frame 候选搜索失败（跳过）: {e}')
    return candidates


# #106：frame 元素的 CSS 选择器（用于执行端 frame_locator 链重试；失败则跳过该候选）
_FRAME_SELECTOR_JS = r"""
(el) => {
  if (el.id) return '#' + el.id;
  if (el.name) return el.tagName.toLowerCase() + '[name="' + el.name.replace(/"/g, '\\"') + '"]';
  const parts = [];
  let cur = el;
  while (cur && cur.nodeType === 1 && cur.tagName.toLowerCase() !== 'html') {
    let idx = 1;
    let sib = cur.previousElementSibling;
    while (sib) {
      if (sib.tagName === cur.tagName) idx++;
      sib = sib.previousElementSibling;
    }
    parts.unshift(cur.tagName.toLowerCase() + ':nth-of-type(' + idx + ')');
    cur = cur.parentElement;
  }
  return parts.join(' > ');
}
"""

# #104：候选元素的行身份（行容器 + 唯一业务文本 + 行内元素文本）；无唯一文本返回 null
_ROW_SCOPE_JS = r"""
(el) => {
  const skip = /^(active|hover|focus|selected|disabled|show|hide|ng-.*)$/i;
  const dynamic = (t) => {
    if (/^\d+([.,]\d+)?%?$/.test(t)) return true;
    if (/^\d{4}[-/年]\d{1,2}([-/月]\d{1,2})?([ T]\d{1,2}:\d{2}(:\d{2})?)?/.test(t)) return true;
    if (/^\d{1,2}:\d{2}(:\d{2})?$/.test(t)) return true;
    if (/(共|总计|合计|当前|第)\s*\d+\s*(条|个|项|页|条记录)?/.test(t)) return true;
    if (/^\d+\s*\/\s*\d+$/.test(t)) return true;
    return false;
  };
  let row = el.parentElement;
  let depth = 0;
  while (row && row !== document.body && row !== document.documentElement && depth < 6) {
    const tag = row.tagName.toLowerCase();
    const role = row.getAttribute && row.getAttribute('role');
    if (tag === 'tr' || role === 'row') break;
    // #104 收口：li 仅在组合行（≥2 个子元素）时视为行容器
    if (tag === 'li' && row.children && row.children.length >= 2) break;
    if (row.className && row.parentElement) {
      const classes = String(row.className).split(/\s+/).filter((c) => c && !skip.test(c));
      if (classes.length) {
        let same = 0;
        for (const peer of row.parentElement.children) {
          if (peer === row || peer.tagName !== row.tagName) continue;
          const pc = String(peer.className || '').split(/\s+/);
          if (classes.every((c) => pc.includes(c))) same++;
        }
        if (same >= 1) break;
      }
    }
    row = row.parentElement;
    depth++;
  }
  if (!row || row === document.body || row === document.documentElement) return null;
  const elName = (el.getAttribute('aria-label') || el.innerText || el.textContent || '')
    .replace(/\s+/g, ' ').trim();
  // #104 修正：谓语只认自身可见文本；aria-label/title 用来生成属性谓语（防死锚）
  const elText = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
  const elAria = (el.getAttribute && el.getAttribute('aria-label')) || '';
  const elTitle = (el.getAttribute && el.getAttribute('title')) || '';
  const cells = row.querySelectorAll('td, th, [role="gridcell"], [role="cell"]');
  const nodes = cells.length ? Array.from(cells) : Array.from(row.children);
  const texts = [];
  for (const node of nodes) {
    if (node.contains(el) && node.querySelector('button, a, [role="button"], input, select, textarea')) continue;
    const text = (node.innerText || node.textContent || '').replace(/\s+/g, ' ').trim();
    if (!text || text.length > 30 || text === elName || text === elText || dynamic(text)) continue;
    if (!texts.includes(text)) texts.push(text);
  }
  if (!texts.length) return null;
  const tag = row.tagName.toLowerCase();
  const role = row.getAttribute && row.getAttribute('role');
  let peerSel = tag;
  if (tag !== 'tr' && tag !== 'li') {
    if (role === 'row') peerSel = '[role="row"]';
    else {
      const classes = String(row.className || '').split(/\s+/).filter((c) => c && !skip.test(c));
      if (classes.length) peerSel = tag + '.' + classes[0];
    }
  }
  const peers = Array.from(document.querySelectorAll(peerSel));
  for (const text of texts) {
    const hit = peers.filter((p) => ((p.innerText || p.textContent || '').indexOf(text) >= 0)).length;
    if (hit === 1) {
      return {
        text: text, row_tag: tag, row_role: role || '',
        el_tag: el.tagName.toLowerCase(),
        el_text: (elText.length <= 30 && !dynamic(elText)) ? elText : '',
        el_aria: elAria,
        el_title: elTitle,
      };
    }
  }
  return null;
}
"""


def _row_scope_locator(candidate: Dict[str, Any]):
    """#104：候选元素的行身份 × 行内元素双锚（自愈写回不退化单锚）。"""
    element = candidate.get('element')
    if element is None:
        return None
    try:
        data = element.evaluate(_ROW_SCOPE_JS)
    except Exception:
        return None
    if not isinstance(data, dict) or not data.get('text'):
        return None
    row_text = _xpath_literal(str(data['text']))
    if str(data.get('row_role') or '') == 'row':
        row_expr = f"//*[@role='row'][contains(., {row_text})]"
    else:
        row_tag = re.sub(r'[^a-zA-Z0-9_-]', '', str(data.get('row_tag') or ''))
        if not row_tag:
            return None
        row_expr = f'//{row_tag}[contains(., {row_text})]'
    el_tag = re.sub(r'[^a-zA-Z0-9_-]', '', str(data.get('el_tag') or candidate.get('tag') or ''))
    if not el_tag:
        return None
    el_text = str(data.get('el_text') or '').strip()
    el_aria = str(data.get('el_aria') or '').strip()
    el_title = str(data.get('el_title') or '').strip()
    if el_text and len(el_text) <= 30:
        el_expr = f'//{el_tag}[normalize-space(.)={_xpath_literal(el_text)}]'
    elif el_aria:
        el_expr = f'//{el_tag}[@aria-label={_xpath_literal(el_aria)}]'
    elif el_title:
        el_expr = f'//{el_tag}[@title={_xpath_literal(el_title)}]'
    else:
        el_expr = f'//{el_tag}'
    return 'xpath', row_expr + el_expr


def _frame_selector(frame) -> str:
    try:
        return frame.frame_element().evaluate(_FRAME_SELECTOR_JS) or ''
    except Exception:
        return ''


def _frame_chain_for(frame) -> List[str]:
    """#106：候选所在 frame 的 frame_chain（自顶向下）；主文档/取不到返回 []。"""
    if frame is None:
        return []
    try:
        main_frame = frame.page.main_frame
    except Exception:
        return []
    chain: List[str] = []
    cur = frame
    while cur is not None and cur != main_frame:
        selector = _frame_selector(cur)
        if not selector:
            return []
        chain.insert(0, selector)
        cur = cur.parent_frame
    return chain


def _build_locator(candidate: Dict[str, Any]) -> tuple:
    """根据候选元素属性生成新定位（BUG-026：动态 id 不采；语义属性优先于 class）。

    优先级：非动态 id → name/data-testid/data-cy → placeholder/type=password → class → tag。
    """
    attrs = candidate['attributes']
    tag = candidate['tag']
    if attrs.get('id') and not _is_dynamic_id(attrs['id']):
        return 'css selector', f'#{attrs["id"]}'
    for key in ('name', 'data-testid', 'data-cy'):
        if attrs.get(key):
            return 'css selector', f'{tag}[{key}="{attrs[key]}"]'
    # 表单输入的稳定语义属性（EP 动态 id 被跳过后主要靠它）
    if attrs.get('placeholder'):
        return 'css selector', f'{tag}[placeholder="{attrs["placeholder"]}"]'
    if attrs.get('type') == 'password':
        return 'css selector', f'{tag}[type="password"]'
    # #104 红线：候选在行内且有唯一行文本时产出双锚（防自愈写回退化单锚）
    row_locator = _row_scope_locator(candidate)
    if row_locator:
        return row_locator
    if attrs.get('class'):
        classes = attrs['class'].split()
        if len(classes) == 1:
            return 'css selector', f'.{classes[0]}'
        return 'xpath', f'//{tag}[@class="{attrs["class"]}"]'
    # 兜底：用 tag 名
    return 'xpath', f'//{tag}'


def heal_element(
    page,
    element_id: int,
    platform_client,
    original_method: str,
    original_value: str,
    original_tag_html: str,
    threshold: float = CONFIDENCE_THRESHOLD,
    weights: dict = None,
) -> Dict[str, Any]:
    """元素自愈主流程。返回含 healed/confidence 等字段的结果字典。

    weights（US-REPAIR-04，可选）：{method|value: 历史成功率权重}，候选排序键从纯
    similarity 改为 similarity * weight；weights 缺省或查不到键 = 1.0（零回归）。
    键由候选经 _build_locator 产出的 method/value 拼接，value 段空白坍缩归一化
    （' '.join(str(v).split())）与服务端聚合键同口径。
    """
    if not original_tag_html:
        logger.warning(f'元素 {element_id} 缺少 tag_html，无法自愈')
        return {'healed': False, 'confidence': 0.0, 'message': '缺少 HTML 快照'}

    candidates = find_candidates(page, original_method, original_value, original_tag_html)
    if not candidates:
        logger.warning(f'元素 {element_id} 未找到任何候选元素')
        return {'healed': False, 'confidence': 0.0, 'message': '未找到候选元素'}

    def _candidate_weight(cand) -> float:
        """候选历史成功率权重查表（US-REPAIR-04）：键形态 method|value（value 空白坍缩）。"""
        if not weights:
            return 1.0
        cand_method, cand_value = _build_locator(cand)
        key = f'{cand_method}|{" ".join(str(cand_value).split())}'
        try:
            return float(weights.get(key, 1.0))
        except (TypeError, ValueError):
            return 1.0

    scored = sorted(
        ({'candidate': c, 'similarity': element_similarity(original_tag_html, c['outer_html'])}
         for c in candidates),
        key=lambda x: x['similarity'] * _candidate_weight(x['candidate']),
        reverse=True,
    )
    best = scored[0]
    confidence = best['similarity']
    logger.info(f'元素 {element_id}: 最高相似度 {confidence:.3f}, 阈值 {threshold}')

    if confidence < threshold:
        logger.warning(f'元素 {element_id}: 置信度 {confidence:.3f} 低于阈值 {threshold}，不进行自愈')
        # US-REPAIR-03：失败且候选非空时携带 top5 候选（method/value 由 _build_locator
        # 逐候选生成，按相似度降序），供执行端上报留痕、报告页人工改库
        top_candidates = []
        for item in scored[:5]:
            cand_method, cand_value = _build_locator(item['candidate'])
            top_candidates.append({
                'method': cand_method,
                'value': cand_value,
                'similarity': item['similarity'],
            })
        return {
            'healed': False,
            'confidence': confidence,
            'message': f'置信度 {confidence:.2f} 低于阈值 {threshold}，需人工处理',
            'candidates': top_candidates,
        }

    new_method, new_value = _build_locator(best['candidate'])
    return {
        'healed': True,
        'confidence': confidence,
        'new_method': new_method,
        'new_value': new_value,
        # #106：候选来源 frame 链（仅重试时应用；写回平台仍只改定位值，不动 frame_chain）
        'frame_chain': _frame_chain_for(best['candidate'].get('frame')),
        'old_method': original_method,
        'old_value': original_value,
        'element_id': element_id,
        'candidate_html': best['candidate']['outer_html'],
    }
