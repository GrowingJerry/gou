/**
 * selector_chain.js - 定位链公共件（US-REPAIR-02）
 * 自 recorder.js 平移 generateSelector/generateCandidates 及其全部依赖闭包，
 * 供点选式重新拾取（repicker.js）与录制器共用。
 * 副本关系：副本以本文件为准；recorder.js 内同族实现本期不动，后续可切换为引用本文件。
 * 通过 context.add_init_script() 注入（须在 repicker.js 之前）；暴露 window.__selectorChain。
 * US-VIEW-03：新增 collectElementDetail（命中详情采集：属性树+祖先链稳定特征标注），
 * probe 体检服务按需 page.evaluate 注入本文件后调用（幂等守卫下重复注入零成本）。
 */
(function () {
  'use strict';

  // 防重复注入（同一 window 多次执行直接退出）
  if (window.__selectorChainInjected) return;
  window.__selectorChainInjected = true;

  // CSS.escape 回退（jsdom / 旧浏览器兼容）
  function esc(s) {
    if (window.CSS && typeof window.CSS.escape === 'function') return window.CSS.escape(s);
    return String(s).replace(/[^\w-]/g, '\\$&');
  }

  /**
   * 动态 id 识别（BUG-026）：每次页面加载/组件挂载都重新生成的 id，
   * 作为选择器回放必失效（Element Plus el-id-* / React useId / HeadlessUI / Ember / UUID 段）。
   */
  function isDynamicId(id) {
    if (!id) return false;
    return /^el-id-\d+-\d+$/.test(id) ||      // Element Plus（el-id-7507-3）
           /^:r[0-9a-z]+:$/i.test(id) ||       // React 18 useId / Arco（:r1:）
           /^headlessui-/i.test(id) ||         // HeadlessUI
           /^ember\d+$/i.test(id) ||           // Ember
           /[0-9a-f]{8}-[0-9a-f]{4}-/i.test(id);  // UUID 段
  }

  /** 是否可输入元素 */
  function isInputElement(el) {
    if (!el || !el.tagName) return false;
    var tag = el.tagName.toLowerCase();
    return tag === 'input' || tag === 'textarea' || tag === 'select' || el.contentEditable === 'true';
  }

  // ============ 组件库容器识别（US-SELECTOR-01，BR-7 冻结清单） ============
  // EP/AntD 弹层类组件：容器选择器 / 选项节点 / 弹层容器；label 关联取 aria-label 或就近 label 文本
  // （findStableAncestorForXPath 依赖稳定容器判定，随定位链一并平移）
  var CONTAINER_RULES = [
    { name: 'el-select',      container: '.el-select',    option: '.el-select-dropdown__item, .el-select__item', popper: '.el-select-dropdown' },
    { name: 'el-cascader',    container: '.el-cascader',  option: '.el-cascader-node',    popper: '.el-cascader__dropdown' },
    { name: 'el-date-picker', container: '.el-date-editor',                                 popper: '.el-picker-panel' },
    { name: 'el-dialog',      container: '.el-dialog' },
    { name: 'ant-select',     container: '.ant-select',   option: '.ant-select-item',     popper: '.ant-select-dropdown' },
    { name: 'ant-cascader',   container: '.ant-cascader', option: '.ant-cascader-menu-item', popper: '.ant-cascader-dropdown' },
    { name: 'ant-picker',     container: '.ant-picker',                                     popper: '.ant-picker-dropdown' },
    { name: 'ant-modal',      container: '.ant-modal' }
  ];
  // 稳定容器判定（BR-9）：规则表 class ∪ 语义 role
  var STABLE_ROLES = ['listbox', 'dialog', 'menu', 'tree', 'grid'];
  var STABLE_CLASSES = (function () {
    var set = [];
    CONTAINER_RULES.forEach(function (r) {
      [r.container, r.popper].forEach(function (sel) {
        if (sel && set.indexOf(sel.replace(/^\./, '')) < 0) set.push(sel.replace(/^\./, ''));
      });
    });
    return set;
  })();

  function isStableContainer(el) {
    if (!el || el.nodeType !== 1) return false;
    var role = el.getAttribute && el.getAttribute('role');
    if (role && STABLE_ROLES.indexOf(role) >= 0) return true;
    if (el.classList) {
      for (var i = 0; i < STABLE_CLASSES.length; i++) {
        if (el.classList.contains(STABLE_CLASSES[i])) return true;
      }
    }
    return false;
  }

  /** 稳定容器的可回放选择器（单形态：规则弹层 class > role > 容器 class） */
  function stableContainerSelector(el) {
    if (!el || typeof el.className !== 'string') return '';
    var classes = el.className.split(/\s+/);
    var i, cls;
    for (i = 0; i < CONTAINER_RULES.length; i++) {
      var p = CONTAINER_RULES[i].popper;
      if (p && classes.indexOf(p.replace(/^\./, '')) >= 0) return p;
    }
    var role = el.getAttribute && el.getAttribute('role');
    if (role && STABLE_ROLES.indexOf(role) >= 0) return '[role="' + role + '"]';
    for (i = 0; i < CONTAINER_RULES.length; i++) {
      cls = CONTAINER_RULES[i].container;
      if (classes.indexOf(cls.replace(/^\./, '')) >= 0) return cls;
    }
    return '';
  }

  // ============ 定位链路 2.0（US-SELECTOR-02） ============
  var ROLE_LIST = ['button', 'link', 'heading', 'checkbox', 'radio', 'tab', 'textbox'];
  var XPATH_STABLE_ROLES = ['main', 'form', 'navigation', 'list', 'table'];

  /** xpath 字符串字面量（单/双引号自适应，都有时 concat） */
  function xpathLiteral(s) {
    if (s.indexOf("'") < 0) return "'" + s + "'";
    if (s.indexOf('"') < 0) return '"' + s + '"';
    return "concat('" + s.replace(/'/g, "\", '\"', \"") + "')";
  }

  /** xpath 候选中目标的 0 基序号（document.evaluate 精确求；jsdom/异常兜底 0） */
  function xpathIndex(el, xpath) {
    try {
      var snap = document.evaluate(xpath, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
      for (var i = 0; i < snap.snapshotLength; i++) {
        if (snap.snapshotItem(i) === el) return i;
      }
    } catch (e) { /* 兜底 0 */ }
    return 0;
  }

  /** label 关联（BR-3 三形态按序取首命中）：label[for] → 包裹式 → aria-labelledby */
  function findAssociatedLabelText(el) {
    if (el.id) {
      var lab = document.querySelector('label[for="' + el.id + '"]');
      if (lab) return { text: (lab.textContent || '').trim(), el: lab };
    }
    var wrap = el.closest && el.closest('label');
    if (wrap) return { text: (wrap.textContent || '').trim(), el: wrap };
    var by = el.getAttribute && el.getAttribute('aria-labelledby');
    if (by) {
      var ref = document.getElementById(by.split(/\s+/)[0]);
      if (ref) return { text: (ref.textContent || '').trim(), el: ref };
    }
    return null;
  }

  /** 隐式 role 映射（BR-4 冻结 7 种；显式 [role] 在清单内优先） */
  function implicitRole(el) {
    var tag = el.tagName.toLowerCase();
    var type = (el.getAttribute('type') || '').toLowerCase();
    var roleAttr = el.getAttribute('role');
    if (roleAttr && ROLE_LIST.indexOf(roleAttr) >= 0) return roleAttr;
    if (tag === 'button') return 'button';
    if (tag === 'a' && el.hasAttribute('href')) return 'link';
    if (/^h[1-6]$/.test(tag)) return 'heading';
    if (tag === 'input' && type === 'checkbox') return 'checkbox';
    if (tag === 'input' && type === 'radio') return 'radio';
    if (roleAttr === 'tab') return 'tab';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'input' && ['checkbox', 'radio', 'button', 'submit', 'reset', 'hidden', 'file', 'image', 'range', 'color'].indexOf(type) < 0) return 'textbox';
    return '';
  }

  /** 近似可访问名文本（对齐 Playwright get_by_role 口径）：剔除 aria-hidden 子树文本、
   *  ASCII 空白归一——innerText 会带 aria-hidden 内容（如卡片序号"01"）与换行，
   *  回放 exact 匹配必失败（门户卡片实证）。注意 ASCII 白名单：不动 U+3000 全角空格
   * （'登 录' 按钮的可访问名依赖它原样保留） */
  function accVisibleText(el) {
    var parts = [];
    try {
      var walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, {
        acceptNode: function (node) {
          var p = node.parentElement;
          if (!p) return NodeFilter.FILTER_REJECT;
          if (p.closest('[aria-hidden="true"]')) return NodeFilter.FILTER_REJECT;
          return NodeFilter.FILTER_ACCEPT;
        }
      });
      var n;
      while ((n = walker.nextNode())) {
        var t = n.nodeValue.replace(/[ \t\n\r\f\v]+/g, ' ').trim();
        if (t) parts.push(t);
      }
    } catch (_) {
      return ((el.innerText || el.textContent || '').trim());
    }
    return parts.join(' ').replace(/[ \t\n\r\f\v]+/g, ' ').trim();
  }

  /** 可访问名：aria-label > aria-labelledby > label 关联 > placeholder(textbox) > 文本 */
  function accessibleName(el, role) {
    var aria = el.getAttribute && el.getAttribute('aria-label');
    if (aria && aria.trim()) return aria.trim();
    var by = el.getAttribute && el.getAttribute('aria-labelledby');
    if (by) {
      var ref = document.getElementById(by.split(/\s+/)[0]);
      if (ref && (ref.textContent || '').trim()) return ref.textContent.trim();
    }
    if (role === 'textbox' || role === 'checkbox' || role === 'radio') {
      var ph = el.getAttribute && el.getAttribute('placeholder');
      if (role === 'textbox' && ph) return ph.trim();
      var lab = findAssociatedLabelText(el);
      if (lab && lab.text) return lab.text;
    }
    return accVisibleText(el).substring(0, 50);
  }

  /** 同 role+同名候选中目标的 0 基序号 */
  function roleNameIndex(el, role, name) {
    var all = document.querySelectorAll('*');
    var idx = 0;
    for (var i = 0; i < all.length; i++) {
      if (implicitRole(all[i]) !== role) continue;
      if (accessibleName(all[i], role) !== name) continue;
      if (all[i] === el) return idx;
      idx++;
    }
    return idx;
  }

  /** xpath 稳定祖先（BR-5 复用扩展 01-BR9）：非动态 id / 01 容器特征 / 语义 role，≤5 层取最近 */
  function findStableAncestorForXPath(el) {
    var cur = el.parentElement;
    for (var depth = 1; cur && depth <= 5; depth++) {
      var tag = cur.tagName ? cur.tagName.toLowerCase() : '';
      if (cur.id && !isDynamicId(cur.id)) {
        return { el: cur, fragment: '//' + tag + '[@id=' + xpathLiteral(cur.id) + ']' };
      }
      if (isStableContainer(cur)) {
        var sel = stableContainerSelector(cur);
        if (sel && sel.charAt(0) === '.') {
          return { el: cur, fragment: '//' + tag + '[contains(@class,"' + sel.replace(/^\./, '') + '")]' };
        }
        var r0 = cur.getAttribute && cur.getAttribute('role');
        if (r0) return { el: cur, fragment: '//' + tag + '[@role=' + xpathLiteral(r0) + ']' };
      }
      var role = cur.getAttribute && cur.getAttribute('role');
      if (role && XPATH_STABLE_ROLES.indexOf(role) >= 0) {
        return { el: cur, fragment: '//' + tag + '[@role=' + xpathLiteral(role) + ']' };
      }
      cur = cur.parentElement;
    }
    return null;
  }

  // ============ #104/#107 行作用域双锚 + 动态文本判定（与 recorder.js 同口径） ============
  var ROW_SKIP_CLASS_RE = /^(active|hover|focus|selected|disabled|show|hide|ng-.*)$/i;

  function isDynamicText(text) {
    var t = String(text || '').trim();
    if (!t) return false;
    if (/^\d+([.,]\d+)?%?$/.test(t)) return true;
    if (/^\d{4}[-/年]\d{1,2}([-/月]\d{1,2})?([ T]\d{1,2}:\d{2}(:\d{2})?)?/.test(t)) return true;
    if (/^\d{1,2}:\d{2}(:\d{2})?$/.test(t)) return true;
    if (/(共|总计|合计|当前|第)\s*\d+\s*(条|个|项|页|条记录)?/.test(t)) return true;
    if (/^\d+\s*\/\s*\d+$/.test(t)) return true;
    return false;
  }

  function findRowContainer(el) {
    var cur = el ? el.parentElement : null;
    for (var depth = 0; cur && cur !== document.body && cur !== document.documentElement && depth < 6; depth++) {
      var tag = cur.tagName ? cur.tagName.toLowerCase() : '';
      var role = cur.getAttribute && cur.getAttribute('role');
      if (tag === 'tr' || role === 'row') return cur;
      // #104 收口：li 仅在「组合行」（≥2 个子元素）时视为行容器，导航 <li><a> 不参与
      if (tag === 'li' && cur.children && cur.children.length >= 2) return cur;
      if (cur.className && typeof cur.className === 'string' && cur.parentElement) {
        var classes = cur.className.split(/\s+/).filter(function (c) {
          return c && !ROW_SKIP_CLASS_RE.test(c);
        });
        if (classes.length) {
          var same = 0;
          var peers = cur.parentElement.children;
          for (var i = 0; i < peers.length; i++) {
            if (peers[i] === cur || peers[i].tagName !== cur.tagName) continue;
            var pc = (peers[i].className || '').split(/\s+/);
            if (classes.every(function (c) { return pc.indexOf(c) >= 0; })) same++;
          }
          if (same >= 1) return cur;
        }
      }
      cur = cur.parentElement;
    }
    return null;
  }

  function rowPeerSelector(row) {
    var tag = row.tagName.toLowerCase();
    if (tag === 'tr' || tag === 'li') return tag;
    var role = row.getAttribute && row.getAttribute('role');
    if (role === 'row') return '[role="row"]';
    var classes = (row.className || '').split(/\s+/).filter(function (c) {
      return c && !ROW_SKIP_CLASS_RE.test(c);
    });
    return classes.length ? tag + '.' + classes[0] : tag;
  }

  function rowScopeAnchor(row, el) {
    var elName = accessibleName(el, null).trim();
    // #104 修正：行内元素谓语只认自身可见文本；aria-label 用属性谓语（防死锚）
    var elText = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
    var elAria = (el.getAttribute && el.getAttribute('aria-label')) || '';
    var elTitle = (el.getAttribute && el.getAttribute('title')) || '';
    var cells = row.querySelectorAll('td, th, [role="gridcell"], [role="cell"]');
    var nodes = [];
    if (cells.length) {
      for (var c = 0; c < cells.length; c++) nodes.push(cells[c]);
    } else if (row.children) {
      for (var d = 0; d < row.children.length; d++) nodes.push(row.children[d]);
    }
    var texts = [];
    for (var i = 0; i < nodes.length; i++) {
      var node = nodes[i];
      if (node.contains && node.contains(el) &&
          node.querySelector && node.querySelector('button, a, [role="button"], input, select, textarea')) {
        continue;
      }
      var t = (node.innerText || node.textContent || '').replace(/\s+/g, ' ').trim();
      if (!t || t.length > 30) continue;
      if ((elName && t === elName) || (elText && t === elText)) continue;
      if (isDynamicText(t)) continue;
      if (texts.indexOf(t) < 0) texts.push(t);
    }
    if (!texts.length) return null;
    var peerSel = rowPeerSelector(row);
    var peers = document.querySelectorAll(peerSel);
    for (var t2 = 0; t2 < texts.length; t2++) {
      var text = texts[t2];
      var hit = 0;
      for (var p = 0; p < peers.length; p++) {
        if ((peers[p].innerText || peers[p].textContent || '').indexOf(text) >= 0) hit++;
      }
      if (hit !== 1) continue;
      var rowTag = row.tagName.toLowerCase();
      var role = row.getAttribute && row.getAttribute('role');
      var rowExpr = role === 'row'
        ? "//*[@role='row'][contains(., " + xpathLiteral(text) + ")]"
        : '//' + rowTag + '[contains(., ' + xpathLiteral(text) + ')]';
      var elTag = el.tagName.toLowerCase();
      var elExpr = '//' + elTag;
      if (elText && elText.length <= 30 && !isDynamicText(elText)) {
        elExpr += '[normalize-space(.)=' + xpathLiteral(elText) + ']';
      } else if (elAria) {
        elExpr += '[@aria-label=' + xpathLiteral(elAria) + ']';
      } else if (elTitle) {
        elExpr += '[@title=' + xpathLiteral(elTitle) + ']';
      }
      var xp = rowExpr + elExpr;
      return { method: 'xpath', value: xp, elemIndex: xpathIndex(el, xp) };
    }
    return null;
  }

  /**
   * #103：SVG 锚点结构上溯（与 recorder.js 同口径）——最近 <g> 业务文本 × 锚点图形。
   * 产出命名空间安全 xpath（local-name 形式），命中打 geomAnchor 标。
   */
  function svgAnchorSelector(el) {
    var SVG_NS = 'http://www.w3.org/2000/svg';
    if (!el || el.namespaceURI !== SVG_NS) return null;
    var tag = (el.tagName || '').toLowerCase();
    if (!tag || tag === 'svg' || tag === 'g' || tag === 'text' || tag === 'foreignobject') return null;
    var cur = el.parentElement;
    for (var depth = 0; cur && cur !== document.documentElement && depth < 6; depth++) {
      if (cur.namespaceURI !== SVG_NS) return null;
      if ((cur.tagName || '').toLowerCase() === 'g') break;
      cur = cur.parentElement;
    }
    if (!cur || (cur.tagName || '').toLowerCase() !== 'g') return null;
    var anchorLike = false;
    try {
      var cs = window.getComputedStyle(el);
      if (cs && cs.cursor === 'crosshair') anchorLike = true;
      if (!anchorLike && el.getAttribute && el.getAttribute('fill')) anchorLike = true;
      if (!anchorLike) {
        var gcs = window.getComputedStyle(cur);
        if (gcs && gcs.cursor === 'crosshair') anchorLike = true;
      }
    } catch (_) { /* 样式不可读时按非锚点处理 */ }
    if (!anchorLike) return null;
    var text = '';
    var texts = cur.querySelectorAll('text');
    for (var i = 0; i < texts.length; i++) {
      var t = (texts[i].textContent || '').replace(/\s+/g, ' ').trim();
      if (t && !isDynamicText(t)) { text = t.length > 30 ? t.slice(0, 30) : t; break; }
    }
    if (!text) return null;
    var xp = '//*[local-name()="g"][contains(., ' + xpathLiteral(text) + ')]' +
      '//*[local-name()="' + tag + '"]';
    return { method: 'xpath', value: xp, elemIndex: svgAnchorIndex(el, text, tag), geomAnchor: true };
  }

  function svgAnchorIndex(el, text, tag) {
    var groups = document.querySelectorAll('g');
    var idx = 0;
    for (var i = 0; i < groups.length; i++) {
      if ((groups[i].textContent || '').indexOf(text) < 0) continue;
      var shapes = groups[i].getElementsByTagName(tag);
      for (var j = 0; j < shapes.length; j++) {
        if (shapes[j] === el) return idx;
        idx++;
      }
    }
    return 0;
  }

  /**
   * 生成平台体系选择器（定位链路 2.0，US-SELECTOR-02）。
   * 优先级：data-testid/data-cy → id(非动态) → name(唯一) → placeholder → type=password
   *        → label 关联(仅输入控件) → role(7 清单) → class(唯一) → xpath(锚定)
   * 返回 { method, value, elemIndex }。
   */
  function generateSelector(el) {
    if (!el || el.nodeType !== 1) return { method: 'xpath', value: '', elemIndex: 0 };

    // 1. data-testid / data-cy（BR-1 提权至链首："作者承诺稳定"优先于可能动态的 id）
    if (el.dataset && el.dataset.testid) {
      return { method: 'css selector', value: '[data-testid="' + el.dataset.testid + '"]', elemIndex: 0 };
    }
    if (el.dataset && el.dataset.cy) {
      return { method: 'css selector', value: '[data-cy="' + el.dataset.cy + '"]', elemIndex: 0 };
    }

    // 2. id（动态 id 不采，BUG-026/BR-2）
    if (el.id && !isDynamicId(el.id)) {
      return { method: 'css selector', value: '#' + esc(el.id), elemIndex: 0 };
    }

    // 3. name（唯一才用）
    if (el.name) {
      if (document.querySelectorAll('[name="' + esc(el.name) + '"]').length === 1) {
        return { method: 'css selector', value: '[name="' + esc(el.name) + '"]', elemIndex: 0 };
      }
    }

    // 4. placeholder（表单输入的稳定语义属性，BUG-026）
    var placeholder = el.getAttribute && el.getAttribute('placeholder');
    if (placeholder) {
      return { method: 'css selector', value: el.tagName.toLowerCase() + '[placeholder="' + esc(placeholder) + '"]', elemIndex: 0 };
    }

    // 5. type=password（天然稳定且通常唯一）
    if (el.type === 'password') {
      return { method: 'css selector', value: el.tagName.toLowerCase() + '[type="password"]', elemIndex: 0 };
    }

    // 6. label 关联（BR-3：仅输入控件；锚点 tag 取关联元素自身 tag——label/span 等引用形态都兼容）
    if (isInputElement(el)) {
      var lab = findAssociatedLabelText(el);
      if (lab && lab.text) {
        var ltag = lab.el.tagName.toLowerCase();
        var lx = '//' + ltag + '[normalize-space(text())=' + xpathLiteral(lab.text) + ']/..//input';
        return { method: 'xpath', value: lx, elemIndex: xpathIndex(el, lx) };
      }
    }

    // #103：SVG 锚点（连线/节点图形）优先于行作用域与通用兜底
    var svgAnchor = svgAnchorSelector(el);
    if (svgAnchor) return svgAnchor;

    // #104：行内元素优先双锚（role 锚之前）；无唯一行文本 → 原链 + 歧义标
    var rowAmbiguous = false;
    var rowEl = findRowContainer(el);
    if (rowEl) {
      var rowAnchor = rowScopeAnchor(rowEl, el);
      if (rowAnchor) return rowAnchor;
      rowAmbiguous = true;
    }
    function withRowFlag(sel) {
      if (rowAmbiguous) sel.rowAmbiguous = true;
      return sel;
    }

    // 7. role（BR-4：冻结 7 种 + 可访问名；名称空不落；#107 动态文本跳过）
    var role = implicitRole(el);
    if (role) {
      var name = accessibleName(el, role);
      if (name && !isDynamicText(name)) {
        return withRowFlag({ method: 'role', value: role + ':' + name, elemIndex: roleNameIndex(el, role, name) });
      }
    }

    // 8. class 组合（过滤动态类；唯一才用，多个命中落 xpath，BUG-026）
    if (el.className && typeof el.className === 'string') {
      var classes = el.className.split(/\s+/).filter(function (c) {
        return c && !/^(active|hover|focus|selected|disabled|show|hide|ng-.*)$/i.test(c);
      });
      if (classes.length > 0) {
        var classSel = classes.map(function (c) { return '.' + esc(c); }).join('');
        if (document.querySelectorAll(classSel).length === 1) {
          return withRowFlag({ method: 'css selector', value: classSel, elemIndex: 0 });
        }
      }
    }

    // 9. xpath 锚定（BR-5 上删下增，不再 Full Path）
    var xp = getXPath(el);
    return withRowFlag({ method: 'xpath', value: xp, elemIndex: xpathIndex(el, xp) });
  }

  /**
   * xpath 兜底（BR-5 上删下增）：放弃 Full Path——
   * 非动态 id 直出 → role 属性锚 → aria-label 锚 → 同 tag 文本锚 → 稳定祖先两级 → 纯 tag+页内序号
   */
  function getXPath(el) {
    if (!el || el.nodeType !== 1) return '';
    if (el.id && !isDynamicId(el.id)) return '//*[@id=' + xpathLiteral(el.id) + ']';  // 动态 id 不采（BUG-026）；xpath 字面量规范（issue #17 同族）
    var tag = el.tagName.toLowerCase();
    var roleAttr = el.getAttribute && el.getAttribute('role');
    if (roleAttr) return '//*[@role=' + xpathLiteral(roleAttr) + ']';
    var aria = el.getAttribute && el.getAttribute('aria-label');
    if (aria) return '//' + tag + '[@aria-label=' + xpathLiteral(aria) + ']';
    var text = (el.textContent || '').trim();
    // issue #30：SVG/Canvas 图形容器的 textContent 是动态聚合内容（节点/图例/tour 状态
    // 漂移），不具备作为精确相等谓语的稳定性——跳过文本锚，直接走稳定祖先/文档级序号
    var isGraphics = tag === 'canvas' || el.namespaceURI === 'http://www.w3.org/2000/svg';
    // #107：动态计数/纯数字/日期时间文本不作精确文本锚
    if (text && text.length <= 50 && !isGraphics && !isDynamicText(text)) {
      return '//' + tag + '[normalize-space(.)=' + xpathLiteral(text) + ']';
    }
    var anc = findStableAncestorForXPath(el);
    if (anc) {
      var peers = anc.el.getElementsByTagName(tag);
      for (var i = 0; i < peers.length; i++) {
        // 祖先内序号需整路括号化：(//div[@id='x']//span)[2]=祖先内第2个span后代；
        // 不带括号的 //div[@id='x']//span[2] 是"父内第2个span子元素"（语义错误）
        if (peers[i] === el) return '(' + anc.fragment + '//' + tag + ')[' + (i + 1) + ']';
      }
    }
    var all = document.getElementsByTagName(tag);
    for (var j = 0; j < all.length; j++) {
      // 文档级序号同理：(//svg)[3]=文档第3个svg；//svg[3] 是"父内第3个svg子元素"
      if (all[j] === el) return '(//' + tag + ')[' + (j + 1) + ']';
    }
    return '(//' + tag + ')[1]';
  }

  /**
   * 备用定位候选（US-REPAIR-01）：复用 generateSelector 链各环节独立评估，
   * 收集与 primary（及彼此）method+value 不同的候选，最多 3 个，按链优先级排序。
   * 返回 [{ method, value, elem_index? }]；多命中形态的 elem_index 用 xpathIndex/
   * roleNameIndex 既有助手计算（算不了的不带该键）。任何环节抛错跳过该形态继续——
   * 候选生成不得打断录制。敏感口径：不读取输入值，只取元素结构与文本
   * （文本锚 ≤50 字符，与 getXPath 同口径）。
   */
  function generateCandidates(el, primary) {
    var candidates = [];
    if (!el || el.nodeType !== 1) return candidates;
    var seen = {};
    function keyOf(c) { return (c && c.method || '') + '|' + (c && c.value || ''); }
    if (primary && primary.value) seen[keyOf(primary)] = true;
    function push(c) {
      if (candidates.length >= 3) return;
      if (!c || !c.method || !c.value) return;
      var k = keyOf(c);
      if (seen[k]) return;
      seen[k] = true;
      candidates.push(c);
    }

    // #103：SVG 锚点双锚候选
    try {
      var svgAnchor = svgAnchorSelector(el);
      if (svgAnchor) {
        push({ method: svgAnchor.method, value: svgAnchor.value, elem_index: svgAnchor.elemIndex });
      }
    } catch (_) { /* 跳过该形态 */ }

    // #104：行作用域双锚候选（与 primary 同口径）
    try {
      var rowEl = findRowContainer(el);
      if (rowEl) {
        var rowAnchor = rowScopeAnchor(rowEl, el);
        if (rowAnchor) {
          push({ method: rowAnchor.method, value: rowAnchor.value, elem_index: rowAnchor.elemIndex });
        }
      }
    } catch (_) { /* 跳过该形态 */ }

    // 1. data-testid / data-cy（链首形态，独立评估）
    try {
      if (el.dataset && el.dataset.testid) {
        push({ method: 'css selector', value: '[data-testid="' + el.dataset.testid + '"]' });
      }
      if (el.dataset && el.dataset.cy) {
        push({ method: 'css selector', value: '[data-cy="' + el.dataset.cy + '"]' });
      }
    } catch (_) { /* 跳过该形态 */ }

    // 2. id（动态 id 不采，同链口径）
    try {
      if (el.id && !isDynamicId(el.id)) {
        push({ method: 'css selector', value: '#' + esc(el.id) });
      }
    } catch (_) { /* 跳过该形态 */ }

    // 3. name（唯一才采）
    try {
      if (el.name && document.querySelectorAll('[name="' + esc(el.name) + '"]').length === 1) {
        push({ method: 'css selector', value: '[name="' + esc(el.name) + '"]' });
      }
    } catch (_) { /* 跳过该形态 */ }

    // 4. placeholder
    try {
      var ph = el.getAttribute && el.getAttribute('placeholder');
      if (ph) {
        push({ method: 'css selector', value: el.tagName.toLowerCase() + '[placeholder="' + esc(ph) + '"]' });
      }
    } catch (_) { /* 跳过该形态 */ }

    // 5. type=password
    try {
      if (el.type === 'password') {
        push({ method: 'css selector', value: el.tagName.toLowerCase() + '[type="password"]' });
      }
    } catch (_) { /* 跳过该形态 */ }

    // 6. label 关联 xpath（仅输入控件；elem_index 用 xpathIndex）
    try {
      if (isInputElement(el)) {
        var lab = findAssociatedLabelText(el);
        if (lab && lab.text) {
          var lx = '//' + lab.el.tagName.toLowerCase() +
            '[normalize-space(text())=' + xpathLiteral(lab.text) + ']/..//input';
          push({ method: 'xpath', value: lx, elem_index: xpathIndex(el, lx) });
        }
      }
    } catch (_) { /* 跳过该形态 */ }

    // 7. role + 可访问名（名称空不落；elem_index 用 roleNameIndex）
    try {
      var cRole = implicitRole(el);
      if (cRole) {
        var cName = accessibleName(el, cRole);
        if (cName && !isDynamicText(cName)) {
          push({ method: 'role', value: cRole + ':' + cName, elem_index: roleNameIndex(el, cRole, cName) });
        }
      }
    } catch (_) { /* 跳过该形态 */ }

    // 8. class 唯一组合（过滤动态类，同链口径）
    try {
      if (el.className && typeof el.className === 'string') {
        var cls = el.className.split(/\s+/).filter(function (c) {
          return c && !/^(active|hover|focus|selected|disabled|show|hide|ng-.*)$/i.test(c);
        });
        if (cls.length > 0) {
          var classSel = cls.map(function (c) { return '.' + esc(c); }).join('');
          if (document.querySelectorAll(classSel).length === 1) {
            push({ method: 'css selector', value: classSel });
          }
        }
      }
    } catch (_) { /* 跳过该形态 */ }

    // 9. text 锚 xpath（≤50 字符，与 getXPath 同口径；elem_index 用 xpathIndex）
    try {
      var cText = (el.textContent || '').trim();
      // issue #30：SVG/Canvas 图形聚合文本不稳定，不出全文谓语候选（与 getXPath 同口径）
      var cGraphics = el.tagName.toLowerCase() === 'canvas'
                      || el.namespaceURI === 'http://www.w3.org/2000/svg';
      if (cText && cText.length <= 50 && !cGraphics && !isDynamicText(cText)) {
        var tx = '//' + el.tagName.toLowerCase() + '[normalize-space(.)=' + xpathLiteral(cText) + ']';
        push({ method: 'xpath', value: tx, elem_index: xpathIndex(el, tx) });
      }
    } catch (_) { /* 跳过该形态 */ }

    // 10. getXPath 兜底（锚定链；elem_index 用 xpathIndex）
    try {
      var xp = getXPath(el);
      if (xp) {
        push({ method: 'xpath', value: xp, elem_index: xpathIndex(el, xp) });
      }
    } catch (_) { /* 跳过该形态 */ }

    return candidates;
  }

  // ============ 命中详情采集（US-VIEW-03 元素查看器） ============
  // 体检命中后由 probe 服务 evaluate 注入调用：命中元素属性树 + 祖先链（稳定特征标注）。
  // 稳定判定复用本文件既有常量（isDynamicId/STABLE_CLASSES/STABLE_ROLES——BR-9 同族零漂移）；
  // 理解层标注，不生成新定位（改定位走 re-pick）。
  var DETAIL_ATTR_WHITELIST = ['name', 'type', 'placeholder', 'href', 'title', 'alt',
                               'aria-label', 'data-testid', 'data-cy', 'for'];  // 不含 value（敏感边界：只读属性不碰值）
  var ANCESTOR_MAX_DEPTH = 5;  // SELECTOR-01 BR-9 上限同族（取最近 5 层）

  /** 祖先节点稳定特征标注：非动态 id > 容器清单 class > 语义 role，皆无 → null */
  function ancestorStableKind(node) {
    if (node.id && !isDynamicId(node.id)) return 'id';
    if (node.classList) {
      for (var i = 0; i < STABLE_CLASSES.length; i++) {
        if (node.classList.contains(STABLE_CLASSES[i])) return 'container_class';
      }
    }
    var role = node.getAttribute && node.getAttribute('role');
    if (role && STABLE_ROLES.indexOf(role) >= 0) return 'role';
    return null;
  }

  /** 命中元素详情：属性树（tag/id/class/role/text≤80/白名单属性）+ 祖先链（≤5 层带稳定标注） */
  function collectElementDetail(el) {
    if (!el || el.nodeType !== 1) return null;
    var attrs = {};
    DETAIL_ATTR_WHITELIST.forEach(function (k) {
      var v = el.getAttribute && el.getAttribute(k);
      if (v !== null && v !== undefined && v !== '') attrs[k] = String(v).slice(0, 120);
    });
    var text = '';
    try {
      text = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 80);
    } catch (e) { /* 文本读取失败不阻断 */ }
    var detail = {
      tag: el.tagName.toLowerCase(),
      id: el.id || '',
      classes: el.classList ? Array.prototype.slice.call(el.classList) : [],
      role: (el.getAttribute && el.getAttribute('role')) || '',
      text: text,
      attrs: attrs,
      ancestors: []
    };
    var node = el.parentElement;
    var depth = 0;
    while (node && depth < ANCESTOR_MAX_DEPTH) {
      detail.ancestors.push({
        tag: node.tagName.toLowerCase(),
        id: node.id || '',
        classes: node.classList ? Array.prototype.slice.call(node.classList).slice(0, 6) : [],
        role: (node.getAttribute && node.getAttribute('role')) || '',
        stable_kind: ancestorStableKind(node)
      });
      node = node.parentElement;
      depth += 1;
    }
    return detail;
  }

  // ============ 暴露 API ============

  window.__selectorChain = {
    generateSelector: generateSelector,
    generateCandidates: generateCandidates,
    collectElementDetail: collectElementDetail
  };

})();
