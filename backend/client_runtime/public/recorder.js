/**
 * recorder.js - Playwright 录制器客户端脚本（核心录制逻辑，1.3.1）
 * 通过 page.add_init_script() 注入；步骤经 window.saveStep 回传 Python 端。
 * 1.3.2 将补充：悬浮工具条 UI、断言模式交互、停止控制。
 * US-REPAIR-02：定位链（generateSelector/generateCandidates 及依赖闭包）已平移副本至
 * selector_chain.js（点选式重新拾取 repicker.js 共用）——副本以 selector_chain.js 为准，
 * 本文件内同族实现本期不动，后续可切换为引用该公共件。
 */
(function () {
  'use strict';

  // 防重复注入（同一 window 多次执行直接退出）
  if (window.__recorderInjected) return;
  window.__recorderInjected = true;

  // webdriver 指纹单行覆盖（US-RECORD-04 BR-7：录制/执行双侧无条件注入，
  // 仅覆盖 navigator.webdriver 属性，不扩展深层指纹对抗）
  try {
    Object.defineProperty(navigator, 'webdriver', { get: function () { return undefined; } });
  } catch (_) { /* 只读环境忽略 */ }

  // ============ 配置 ============
  var CONFIG = {
    dedupWindowMs: 2000,      // 去重窗口（毫秒）
    maxSteps: 500,            // 单会话最大步骤数
    inputDebounceMs: 500,     // 输入防抖（连续输入合并为一个步骤）
    navPollMs: 1000           // 导航检测轮询间隔
  };

  // ============ 状态 ============
  var stepCount = 0;
  var isRecording = true;
  var lastStepKey = null;
  var lastStepTime = 0;
  var lastUrl = window.location.href;
  var inputTimers = [];       // [{el, timer}] 输入防抖（按元素）

  // ============ 工具函数 ============

  function log(msg) {
    if (window.logInfo) window.logInfo(msg);
  }

  // CSS.escape 回退（jsdom / 旧浏览器兼容）
  function esc(s) {
    if (window.CSS && typeof window.CSS.escape === 'function') return window.CSS.escape(s);
    return String(s).replace(/[^\w-]/g, '\\$&');
  }

  /**
   * 生成平台体系选择器（优先级：id → name 唯一 → data-testid/data-cy → class → xpath）
   * 返回 { method, value }，method 对齐平台元素库定位方式。
   */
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

  // 浏览器内部协议页（chrome://newtab、about:blank 等）：录制/回放均无意义，跳过（US-RECORD-01）
  function isInternalUrl(url) {
    return /^(chrome|chrome-extension|about|edge|devtools|brave):/i.test(url || '');
  }

  // ============ iframe 支持（US-SELECTOR-03：同源 iframe 录制 + frame 链） ============

  var IN_IFRAME = (window !== window.top);

  // frame 单层选择器（BR-3 四级优先级：id 非动态 → name → src 特征 → 序号）
  function frameSelector(fe) {
    var id = fe.id || '';
    if (id && !isDynamicId(id)) return 'iframe#' + esc(id);
    var name = fe.name || '';
    if (name) return 'iframe[name="' + String(name).replace(/"/g, '\\"') + '"]';
    var src = '';
    try { src = fe.getAttribute('src') || ''; } catch (_) { /* 忽略 */ }
    if (src) {
      // 取路径最后一段作关键词（去查询串）
      var parts = src.split('?')[0].split('/').filter(Boolean);
      var seg = parts.length ? parts[parts.length - 1] : '';
      if (seg) return 'iframe[src*="' + seg.replace(/"/g, '\\"') + '"]';
    }
    // 序号兜底：父文档中同标签序号
    var idx = 1;
    try {
      var sibs = fe.parentElement ? fe.parentElement.children : [];
      for (var i = 0; i < sibs.length; i++) {
        if (sibs[i] === fe) break;
        if (sibs[i].tagName === 'IFRAME') idx++;
      }
    } catch (_) { /* 忽略 */ }
    return 'iframe:nth-of-type(' + idx + ')';
  }

  // frame 链计算：null=主文档 | 'cross-origin' | 'too-deep' | [sel, ...]（自顶向下，≤2 层）
  function computeFrameChain() {
    if (!IN_IFRAME) return null;
    var chain = [];
    var win = window;
    try {
      while (win !== win.top) {
        var fe = win.frameElement;
        if (!fe) return 'cross-origin';  // 跨域父级 frameElement 不可见（BR-5 降级信号）
        chain.unshift(frameSelector(fe));
        if (chain.length > 2) return 'too-deep';  // 嵌套上限 2 层（BR-3 拍板）
        win = win.parent;
      }
    } catch (_) {
      return 'cross-origin';
    }
    return chain;
  }

  var FRAME_CHAIN = computeFrameChain();

  // 跨域/超深：明确提示后退出——不挂监听不建工具条（BR-5 不静默丢步骤）
  if (FRAME_CHAIN === 'cross-origin') {
    log('[iframe] 跨域 iframe 内容无法录制（仅支持同源 iframe）');
    return;
  }
  if (FRAME_CHAIN === 'too-deep') {
    log('[iframe] iframe 嵌套超过 2 层，无法录制');
    return;
  }

  // 断言宿主（US-SELECTOR-03）：iframe 内共享主文档的断言状态与对话框
  // （断言按钮在主文档工具条；同源才可录，window.top 可安全访问）
  function assertHost() {
    return IN_IFRAME ? window.top : window;
  }

  // ============ 组件库容器识别（US-SELECTOR-01，BR-7 冻结清单） ============
  // EP/AntD 弹层类组件：容器选择器 / 选项节点 / 弹层容器；label 关联取 aria-label 或就近 label 文本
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

  /** 向上 ≤5 层找最近稳定容器（BR-9）；找不到返回 null */
  function findStableAncestor(el) {
    var cur = el;
    for (var depth = 0; cur && depth <= 5; depth++) {
      if (isStableContainer(cur)) return cur;
      cur = cur.parentElement;
    }
    return null;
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

  /** 元素是否有同文本后代（与 Playwright get_by_text(exact) 的最内层命中语义对齐用） */
  function hasMatchingDescendant(el, text) {
    var kids = el.querySelectorAll('*');
    for (var j = 0; j < kids.length; j++) {
      if ((kids[j].textContent || '').trim() === text) return true;
    }
    return false;
  }

  /**
   * 容器内文本序号（BR-2）：scope 内按文档序收集 trim 后等于 text 的元素，返回 0 基序号。
   * 与 Playwright get_by_text(exact=True) 对齐——**只数最内层命中**（后代同文本的祖先不计数）；
   * 目标本身是祖先时映射到其同文本后代（回放点击该后代等价点击目标）。
   */
  function textIndexWithin(scope, text, target) {
    var t = target;
    if (hasMatchingDescendant(t, text)) {
      var desc = t.querySelectorAll('*');
      for (var k = 0; k < desc.length; k++) {
        if ((desc[k].textContent || '').trim() === text && !hasMatchingDescendant(desc[k], text)) {
          t = desc[k];
          break;
        }
      }
    }
    var all = (scope || document).querySelectorAll('*');
    var idx = 0;
    for (var i = 0; i < all.length; i++) {
      if ((all[i].textContent || '').trim() !== text) continue;
      if (hasMatchingDescendant(all[i], text)) continue;
      if (all[i] === t) return idx;
      idx++;
    }
    return 0;
  }

  /** 触发器容器级选择器：aria-label / 就近 label 关联优先，多命中回退容器类+页内序号 */
  function triggerContainerSelector(containerEl, rule) {
    var aria = containerEl.getAttribute && containerEl.getAttribute('aria-label');
    if (aria) return { value: rule.container + '[aria-label="' + esc(aria) + '"]', index: 0 };
    var formItem = containerEl.closest('.el-form-item, .ant-form-item');
    if (formItem) {
      var lab = formItem.querySelector('label');
      var labText = lab && (lab.textContent || '').trim();
      if (labText) {
        var itemCls = formItem.classList.contains('ant-form-item') ? 'ant-form-item' : 'el-form-item';
        // 同名 label 多于一个时放弃 label 关联（防误命中），退回容器类+页内序号
        var dup = 0;
        document.querySelectorAll('.' + itemCls + ' label').forEach(function (l) {
          if (l !== lab && (l.textContent || '').trim() === labText) dup++;
        });
        if (dup === 0) {
          return { value: '.' + itemCls + ':has-text("' + labText.replace(/"/g, '\\"') + '") ' + rule.container, index: 0 };
        }
      }
    }
    var all = document.querySelectorAll(rule.container);
    var idx = Array.prototype.indexOf.call(all, containerEl);
    return { value: rule.container, index: idx > 0 ? idx : 0 };
  }

  /**
   * 容器判定层（US-SELECTOR-01）：点击落点在 EP/AntD 弹层组件内时产出稳定定位。
   * 返回 { selector:{method,value}, elemIndex, extra, el, hint } 或 null（不命中走旧链，BR-6）。
   */
  function resolveContainerClick(el) {
    if (!el || el.nodeType !== 1) return null;

    // ① 选项节点：text 定位 + 容器内序号（BR-4/BR-2）
    for (var i = 0; i < CONTAINER_RULES.length; i++) {
      var rule = CONTAINER_RULES[i];
      if (!rule.option) continue;
      var optionEl = el.closest && el.closest(rule.option);
      if (!optionEl) continue;
      var text = (optionEl.textContent || '').trim();
      if (!text) {
        // 无可见文本（纯图标选项）：回退 xpath 兜底并打标（边界 AC-4，不静默）
        return { selector: { method: 'xpath', value: getXPath(optionEl) }, elemIndex: 0,
                 extra: { fallback: 'xpath', container_name: rule.name }, el: optionEl, hint: null };
      }
      var stable = findStableAncestor(optionEl);
      if (stable) {
        return { selector: { method: 'text', value: text },
                 elemIndex: textIndexWithin(stable, text, optionEl),
                 extra: { container: stableContainerSelector(stable), container_name: rule.name },
                 el: optionEl, hint: '已按文本定位: "' + text.substring(0, 30) + '"' };
      }
      // 找不到稳定容器：全页面 text + 序号 + 兜底打标（BR-9）
      return { selector: { method: 'text', value: text },
               elemIndex: textIndexWithin(document, text, optionEl),
               extra: { fallback: 'page-text', container_name: rule.name },
               el: optionEl, hint: '已按文本定位（全页面）: "' + text.substring(0, 30) + '"' };
    }

    // ② 容器触发器 / 弹窗内按钮（BR-3/BR-7）
    for (var j = 0; j < CONTAINER_RULES.length; j++) {
      var r2 = CONTAINER_RULES[j];
      var containerEl = el.closest && el.closest(r2.container);
      if (!containerEl) continue;
      // 弹窗类（el-dialog/ant-modal）：文本可点元素走 text 定位 + 容器内序号（弹窗内按钮容器化）
      if (!r2.option && !r2.popper) {
        var clickable = el.closest('button, a, [role="button"]');
        var btnText = clickable && (clickable.textContent || '').trim();
        if (clickable && btnText) {
          return { selector: { method: 'text', value: btnText },
                   elemIndex: textIndexWithin(containerEl, btnText, clickable),
                   extra: { container: stableContainerSelector(containerEl), container_name: r2.name },
                   el: clickable, hint: '已按文本定位: "' + btnText.substring(0, 30) + '"' };
        }
        return null;  // 弹窗内非按钮落点：回旧链
      }
      var t = triggerContainerSelector(containerEl, r2);
      return { selector: { method: 'css selector', value: t.value }, elemIndex: t.index,
               extra: { container_name: r2.name }, el: containerEl, hint: null };
    }
    return null;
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

  // ============ #104/#107 行作用域双锚 + 动态文本判定（记录/候选/自愈同口径） ============
  var ROW_SKIP_CLASS_RE = /^(active|hover|focus|selected|disabled|show|hide|ng-.*)$/i;

  /** #107：动态文本（计数/纯数字/日期时间/分页）——不作 role/text 锚与行身份 */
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

  /** #104：最近行容器（tr/[role=row]/li/同父重复 class） */
  function findRowContainer(el) {
    var cur = el ? el.parentElement : null;
    for (var depth = 0; cur && cur !== document.body && cur !== document.documentElement && depth < 6; depth++) {
      var tag = cur.tagName ? cur.tagName.toLowerCase() : '';
      var role = cur.getAttribute && cur.getAttribute('role');
      if (tag === 'tr' || role === 'row') return cur;
      // #104 收口：li 仅在「组合行」（≥2 个子元素，如文本 + 操作按钮）时视为行容器；
      // 普通导航 <li><a> 不参与，避免歧义标注误报成片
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

  /** #104：行容器的同类选择器（唯一性计数用） */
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

  /** #104：行身份 × 行内元素双锚 xpath；无唯一业务文本返回 null（调用方标歧义） */
  function rowScopeAnchor(row, el) {
    var elName = accessibleName(el, null).trim();
    // #104 修正：行内元素谓语只认「自身可见文本」——aria-label 是语义名而非文本，
    // 直接拼 normalize-space(.) 会产出 0 命中的死选择器（图标按钮/带 aria-label 的输入框）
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
        continue;  // 操作列不参与行身份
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
        // 自身无文本（图标/aria-label 控件）：改用属性谓语，避免死锚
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
   * #103：SVG 锚点结构上溯——最近 <g> 业务文本 × 锚点图形（cursor:crosshair / fill 特征）。
   * 产出命名空间安全 xpath（local-name 形式，裸 //g 在 SVG 命名空间下恒 0 命中），
   * 命中打 geomAnchor 标（步骤 extra.geom_anchor，报告提示补画布内容断言）。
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
    // 锚点特征：图形自身/所在分组 cursor:crosshair，或带 fill 的实心锚点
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

  /** #103：锚点 xpath 的命中序号（按 g 文本匹配 × 图形 local-name 的文档序累计） */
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

    // #104：行内元素优先「行身份文本 × 行内元素」双锚（插在 role 锚之前）；
    // 无唯一行文本 → 继续原链并打 rowAmbiguous 标（报告提示先筛选到唯一行）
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

    // 7. role（BR-4：冻结 7 种 + 可访问名；名称空不落；#107 动态文本不作锚）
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
    // #107：计数/纯数字/日期时间等动态文本同样跳过文本锚（否则录进去必失效）
    var isGraphics = tag === 'canvas' || el.namespaceURI === 'http://www.w3.org/2000/svg';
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

    // #103：SVG 锚点双锚（连线图形；与 primary 同口径）
    try {
      var svgAnchor = svgAnchorSelector(el);
      if (svgAnchor) {
        push({ method: svgAnchor.method, value: svgAnchor.value, elem_index: svgAnchor.elemIndex });
      }
    } catch (_) { /* 跳过该形态 */ }

    // #104：行作用域双锚（候选链首选；与 primary 同口径）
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

    // 7. role + 可访问名（名称空不落；elem_index 用 roleNameIndex；#107 动态文本跳过）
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

  /** 元素 HTML 快照（限制长度 500，供自愈比对） */
  function getTagHtml(el) {
    if (!el) return '';
    try {
      var html = el.outerHTML;
      return html.length > 500 ? html.substring(0, 500) + '...' : html;
    } catch (e) {
      return '';
    }
  }

  /** 是否可输入元素 */
  function isInputElement(el) {
    if (!el || !el.tagName) return false;
    var tag = el.tagName.toLowerCase();
    return tag === 'input' || tag === 'textarea' || tag === 'select' || el.contentEditable === 'true';
  }

  /** 敏感输入控件（密码框；BUG-031：眼睛图标切成 text 时用 autocomplete 识别） */
  function isSensitiveInput(el) {
    if (!el || !el.tagName) return false;
    var tag = el.tagName.toLowerCase();
    if (tag !== 'input' && tag !== 'textarea') return false;
    return (el.type || '').toLowerCase() === 'password' ||
      /^(current-password|new-password)$/.test(el.autocomplete || '');
  }

  // ============ 步骤回传 ============

  /**
   * sendStep(action, selector, opts)
   *   selector: { method, value }（open/sleep 等无定位步骤传 { method:'', value:xxx }）
   *   opts: { inputValue, tagHtml, extra, locators, frameChain }（locators=US-REPAIR-01 备用定位候选链；
   *         frameChain=显式起点 frame 链覆盖，空数组表示起点在顶层、不带链）
   */
  // 步骤计数（US-SELECTOR-03 细节）：计数宿主=工具条所在的主文档 window；
  // iframe 内步骤经 window.top 同步累加（此前 iframe 步骤不计数）
  function bumpStepCounter() {
    var host = IN_IFRAME ? window.top : window;
    if (host.__bumpStepCounter) return host.__bumpStepCounter();
    stepCount++;  // 工具条未加载（初始化竞态）本地兜底，建条时读取
    return stepCount;
  }

  // ============ 最近动作回显（US-RECORDUX-01 BR-1/BR-2：JS 本地生成，零接口零延迟） ============
  var ACTION_LABELS = {
    click: '点击', input: '输入', dblclick: '双击', contextmenu: '右键', drag: '拖拽',
    upload: '上传', download: '下载', key_press: '按键', scroll: '滚动', open: '打开页面',
    wait: '等待', sleep: '休眠', switch_tab: '切换标签页', dialog: '对话框',
    select_option: '选择',  // #109：原生 select 变更
    hover: '悬停',  // #110：独立悬停步骤
    assert: '断言', assert_text: '文本断言', assert_visible: '可见断言'
  };

  // 渲染到悬浮条回显区（仅建条文档有 DOM；无条静默跳过）
  function renderEcho(text, hint) {
    var line = document.querySelector('.recorder-echo');
    if (!line) return;
    line.textContent = text;
    var hintEl = document.querySelector('.recorder-echo-hint');
    if (hintEl) {
      if (hint) { hintEl.textContent = hint; hintEl.style.display = ''; }
      else { hintEl.textContent = ''; hintEl.style.display = 'none'; }
    }
  }

  // 回显入口：动作 + 元素可访问名（BR-1 红线：输入值永不入屏，调用方不得传值）
  // iframe → window.top 桥接主文档悬浮条（bumpStepCounter 同款，SELECTOR-03 边界）；
  // 多 tab → localStorage 通道由主 tab storage 监听同步（RECORD-01 去重同款机制）
  function echoLastAction(action, name, hint) {
    var label = ACTION_LABELS[action] || action;
    var text = '刚捕获：' + label + (name ? '[' + name + ']' : '');
    if (IN_IFRAME) {
      try {
        if (window.top && window.top.__recorderEcho) {
          window.top.__recorderEcho(text, hint || '');
          return;
        }
      } catch (_) { /* 跨域 top 不可访问，走 localStorage 兜底 */ }
    }
    try {
      window.localStorage.setItem('__recorderEcho', JSON.stringify({ text: text, hint: hint || '', t: Date.now() }));
    } catch (_) { /* localStorage 不可用时仅本地回显 */ }
    renderEcho(text, hint);
  }

  // open 步骤回显用的 host 提取（URL 非法时空串，不阻断录制）
  function hostOf(url) {
    try { return new URL(url).host; } catch (_) { return ''; }
  }

  function sendStep(action, selector, opts) {
    if (!isRecording) return;
    // #108：任何非 key_press 步骤落盘前，先把累计的连按按键发出去（时间序保真）
    if (action !== 'key_press') flushPendingKey();
    if (stepCount >= CONFIG.maxSteps) {
      log('已达到最大步骤数 ' + CONFIG.maxSteps + '，停止录制');
      isRecording = false;
      return;
    }

    selector = selector || { method: '', value: '' };
    opts = opts || {};
    var inputValue = opts.inputValue || '';

    // 去重：2 秒内 action+value+input_value 完全相同的步骤丢弃（与服务端口径一致）
    var key = action + ':' + (selector.value || '') + ':' + inputValue;
    // #109：select_option 的 label 可能重名，value 参与去重键（双值消解）
    if (action === 'select_option' && opts.extra && opts.extra.option_value !== undefined) {
      key += ':' + opts.extra.option_value;
    }
    // #108：按键名/连按次数参与去重键（否则相邻不同键会被当成重复步骤吞掉）
    if (opts.extra && opts.extra.key !== undefined) {
      key += ':' + opts.extra.key + ':' + (opts.extra.press_count || 1);
    }
    var now = Date.now();
    if (key === lastStepKey && (now - lastStepTime) < CONFIG.dedupWindowMs) {
      log('[去重] ' + action + ' ' + selector.value);
      return;
    }
    lastStepKey = key;
    lastStepTime = now;

    var stepData = {
      action: action,
      method: selector.method || '',
      value: selector.value || '',
      input_value: inputValue,
      tag_html: opts.tagHtml || '',
      elem_index: (opts.elemIndex !== undefined ? opts.elemIndex : (selector.elemIndex || 0)),
      extra: opts.extra || {}
    };
    // #104/#103：行身份歧义 / 几何锚点标记随步骤落库（生成脚本与报告标注消费）
    if (selector.rowAmbiguous) stepData.extra.row_ambiguous = true;
    if (selector.geomAnchor) stepData.extra.geom_anchor = true;
    // US-REPAIR-01：备用定位候选链（顶层字段；候选为空/生成失败时不携带，服务端缺省 []）
    if (opts.locators && opts.locators.length) {
      stepData.locators = opts.locators;
    }
    // US-SELECTOR-03：iframe 内步骤携带 frame 链（走 extra，不进主定位协议）；
    // 跨 frame 拖拽由调用方经 opts.frameChain 显式覆盖起点链（空数组=起点在顶层、不带链）
    if (Array.isArray(opts.frameChain)) {
      if (opts.frameChain.length) stepData.extra.frame_chain = opts.frameChain;
    } else if (IN_IFRAME && FRAME_CHAIN && FRAME_CHAIN.length) {
      stepData.extra.frame_chain = FRAME_CHAIN;
    }
    // US-ELEM-01：自动建库命名需要当前页面标题（iframe 内取顶层 title，跨域回退本文档）；
    // 空标题不携带，服务端按「未命名元素-序号」降级
    var pageTitle = '';
    if (IN_IFRAME) {
      try {
        pageTitle = (window.top && window.top.document && window.top.document.title) || '';
      } catch (_) { pageTitle = ''; }  // 跨域 top 不可访问
    }
    if (!pageTitle) {
      try { pageTitle = document.title || ''; } catch (_) { pageTitle = ''; }
    }
    if (pageTitle) {
      stepData.extra.page_title = pageTitle;
    }
    // US-RECORD-01：tab 标识由服务端经 expose_binding 的 source.page 盖章
    //（弹窗首文档时序竞态下 JS 注入不可靠，服务端注册表为准），JS 侧无需携带

    try {
      window.saveStep(JSON.stringify(stepData));
      var n = bumpStepCounter();
      log('[步骤 ' + n + '] ' + action + ': ' + stepData.value);
      // US-RECORDUX-01：悬浮条回显（去重丢弃的步骤不回显——上面已 return）；
      // echoName=元素可访问名（捕获点提供），hint=容器规则提示上浮；输入值永不入屏（BR-1）
      echoLastAction(action, opts.echoName || '', opts.hint || '');
    } catch (e) {
      log('[错误] 回传失败: ' + e.message);
    }
  }

  // ============ 事件监听 ============

  // Enter 隐式提交抑制（试跑实证）：表单内按 Enter 触发隐式提交时，浏览器会在
  // submit 按钮上合成 click 事件——该 click 是 Enter 的副产物；录下它，回放时
  // Enter 已提交并导航，再点已不存在的按钮必失败。Enter 后 500ms 内同表单
  // submit 控件的 click 视为副产物丢弃（真实点击间隔不可能这么快；Enter 未触发
  // 提交时用户重点同一按钮属同一意图，丢弃同样正确）。
  var lastEnterSubmit = { time: 0, form: null };

  function isImplicitSubmitClick(e) {
    if (!lastEnterSubmit.form || Date.now() - lastEnterSubmit.time > 500) return false;
    var t = e.target;
    if (!t || !lastEnterSubmit.form.contains(t)) return false;
    if (t.tagName === 'BUTTON') return (t.type || 'submit') === 'submit';
    if (t.tagName === 'INPUT') return t.type === 'submit' || t.type === 'image';
    return false;
  }

  // SVG 矢量子元素点击上探（issue #22）：svg/path/rect 等自身不是可靠命中目标
  // （Playwright 命中检测被 svg 容器拦截，EP 眼睛图标点 path 必失败），且图标形态
  // 切换时 tag 会变（eye↔eye-off，两次点击落不同 tag、同键去重失效）——上探最近
  // 可交互祖先（role/onclick/cursor:pointer），其次带类容器（i.el-icon 等），
  // 让 EP 眼睛这类图标点击落到稳定类选择器（.el-input__password）而非裸序号 xpath
  function resolveSvgClickTarget(el) {
    var svgHost = el.closest ? el.closest('svg') : null;
    if (!svgHost) return el;
    var cur = svgHost.parentElement;
    for (var d = 0; cur && d < 5; d++) {
      if (cur.tagName === 'BODY' || cur.tagName === 'HTML') break;
      if (cur.onclick || (cur.getAttribute && cur.getAttribute('role'))) return cur;
      try {
        if (window.getComputedStyle(cur).cursor === 'pointer') return cur;
      } catch (_) { /* getComputedStyle 失败忽略 */ }
      cur = cur.parentElement;
    }
    cur = svgHost.parentElement;
    for (d = 0; cur && d < 3; d++) {
      var cls = cur.getAttribute && cur.getAttribute('class');
      if (cls && typeof cls === 'string' && cls.trim()) return cur;
      cur = cur.parentElement;
    }
    return el;  // 上探无果走既有 svg 兜底链
  }

  // 1. 点击事件（捕获阶段；交互元素优先，onclick/cursor:pointer 回退）
  document.addEventListener('click', function (e) {
    if (!isRecording) return;
    if (e.target.closest && e.target.closest('.recorder-toolbar, .recorder-assert-dialog, .recorder-mini-dialog')) return;
    flushInputTimers();  // issue #22：先落盘挂起的输入步（时间序保真）
    if (isImplicitSubmitClick(e)) {
      log('[抑制] Enter 隐式提交副产物 click 已丢弃');
      lastEnterSubmit.form = null;  // 一次性消费，防误伤后续真实点击
      return;
    }

    // 断言模式（1.3.2）：任意元素可点选（断言对象常是非交互文本/div），
    // 拦截点击 → 弹断言类型选择，不记录 click 步骤
    // US-SELECTOR-03：iframe 内点击经 assertHost 共享主文档断言状态（对话框在主文档弹出）
    var host = assertHost();
    if (host.__assertModeActive) {
      e.preventDefault();
      e.stopPropagation();
      var t = e.target;
      if (!t || t.nodeType !== 1 || t.tagName === 'BODY' || t.tagName === 'HTML') return;
      var assertSel = generateSelector(t);
      var targetText = (t.innerText || t.textContent || '').trim().substring(0, 100);
      // #113：断言目标是输入控件时预填当前值（input/textarea=value；select=选中 option label）
      // 安全红线：密码框绝不把明文放进断言目标（即使经旧路径也不会落库/生成脚本）
      var sensitiveTarget = isSensitiveInput(t);
      var assertText = targetText;
      var targetTag = (t.tagName || '').toUpperCase();
      if (targetTag === 'INPUT' || targetTag === 'TEXTAREA') {
        assertText = sensitiveTarget
          ? ''
          : String(t.value === undefined ? '' : t.value).substring(0, 100);
      } else if (targetTag === 'SELECT') {
        var targetOption = t.options && t.selectedIndex >= 0 ? t.options[t.selectedIndex] : null;
        assertText = targetOption
          ? String(targetOption.label || targetOption.text || '').trim().substring(0, 100)
          : '';
      }
      // #112：属性断言预填——常见布尔态 + 全部静态属性（密码值不持有明文）
      var attrValues = {};
      if (t.attributes) {
        for (var ai = 0; ai < t.attributes.length; ai++) {
          attrValues[t.attributes[ai].name] = t.attributes[ai].value;
        }
      }
      attrValues.disabled = String(!!t.disabled);
      attrValues.checked = String(!!t.checked);
      attrValues.readonly = String(!!t.readOnly);
      attrValues.value = sensitiveTarget ? '' : String(t.value === undefined ? '' : t.value);
      host.__assertTarget = {
        selector: assertSel,
        tagHtml: getTagHtml(t),
        text: targetText,
        assertText: assertText,
        sensitive: sensitiveTarget,
        attrValues: attrValues,
        // US-REPAIR-01：候选在捕获时随主定位同文档上下文算好（确认对话框可能跨 frame 弹出）
        locators: generateCandidates(t, assertSel),
        // frame 内断言目标带 frame 链（确认时随步骤 extra 携带，回放逐层进入）
        frameChain: (IN_IFRAME && FRAME_CHAIN && FRAME_CHAIN.length) ? FRAME_CHAIN : null
      };
      host.__showAssertDialog();
      return;
    }

    // #110 悬停点选：点击目标元素 → 记一条独立 hover 步骤（selector/locators/tagHtml），
    // 不做自动 mouseover 捕获（悬浮菜单/移动端触摸的噪声太大）；iframe 内由 sendStep 带 frame 链
    if (host.__hoverModeActive) {
      e.preventDefault();
      e.stopPropagation();
      var hov = e.target;
      if (!hov || hov.nodeType !== 1 || hov.tagName === 'BODY' || hov.tagName === 'HTML') return;
      var hoverSel = generateSelector(hov);
      sendStep('hover', hoverSel, {
        tagHtml: getTagHtml(hov),
        echoName: accessibleName(hov, null),
        locators: generateCandidates(hov, hoverSel)
      });
      host.__setHoverMode(false);  // 记录后自动退出
      return;
    }

    // 容器判定层（US-SELECTOR-01）：EP/AntD 弹层组件点击优先走容器/文本定位，不命中回旧链
    // US-RECORD-02：hover 菜单项推断（隐式前置链；命中才并入 extra）
    var hoverChain = inferHoverChain(e.target);
    var chit = resolveContainerClick(e.target);
    if (chit) {
      var chitExtra = Object.assign({}, chit.extra || {});
      if (hoverChain) chitExtra.hover_chain = hoverChain;
      sendStep('click', chit.selector, {
        tagHtml: getTagHtml(chit.el || e.target), extra: chitExtra, elemIndex: chit.elemIndex,
        // US-RECORDUX-01：回显元素可访问名 + 文本定位 hint 上浮悬浮条（BR-2）
        echoName: accessibleName(chit.el || e.target, 'button'), hint: chit.hint || '',
        locators: generateCandidates(chit.el || e.target, chit.selector)  // US-REPAIR-01
      });
      if (chit.hint) log(chit.hint);
      return;
    }

    var el = e.target.closest(
      // 交互元素 + data-testid/data-cy（平台语义：testid 元素即被测关键控件）
      'a, button, input, select, textarea, [role="button"], [role="link"], [role="checkbox"], [role="radio"], [onclick], [data-testid], [data-cy]'
    );
    if (!el) {
      var raw = e.target;
      if (raw && raw.nodeType === 1 && raw.tagName !== 'BODY' && raw.tagName !== 'HTML') {
        try {
          if (window.getComputedStyle(raw).cursor === 'pointer') el = raw;
        } catch (_) { /* getComputedStyle 失败忽略 */ }
      }
    }
    if (!el) return;
    el = resolveSvgClickTarget(el);  // issue #22：SVG 矢量子元素上探可交互祖先
    var clickSel = generateSelector(el);
    var clickExtra = hoverChain ? { hover_chain: hoverChain } : {};
    if (clickSel.geomAnchor) clickExtra.geom_anchor = true;  // #103：几何锚点模式标注
    sendStep('click', clickSel, {
      tagHtml: getTagHtml(el),
      extra: clickExtra,
      echoName: accessibleName(el, 'button'),
      locators: generateCandidates(el, clickSel)  // US-REPAIR-01
    });
  }, true);

  // 2. 输入事件（500ms 防抖：同一元素连续输入合并为一个步骤，取最终值）
  // 防抖挂起冲刷（issue #22：时间序保真）——任何非 input 步骤捕获前必须先落盘
  // 挂起的输入步：否则"输一点就点眼睛/按钮"场景，点击步会插队到防抖中的输入步
  // 之前（用户真实顺序颠倒），折叠/回放全乱（会话 163 眼睛图标必挂实证）
  function commitInputStep(el) {
    if (!isRecording) return;
    var value = el.value !== undefined ? el.value : (el.innerText || '');
    if (!value || value.length === 0) return;
    var isPassword = el.type === 'password' ||
      /^(current-password|new-password)$/.test(el.autocomplete || '');  // BUG-031：眼睛图标切成 text 的密码框（autocomplete 是 HTML 标准信号）
    var inputSel = generateSelector(el);
    sendStep('input', inputSel, {
      // 敏感输入 JS 侧即掩码（服务端 _save_step 另有脱敏兜底）
      inputValue: isPassword ? '***' : value,
      tagHtml: getTagHtml(el),
      extra: isPassword ? { sensitive: true } : {},
      echoName: accessibleName(el, 'textbox'),  // 回显只带元素名，值永不入屏（BR-1）
      locators: generateCandidates(el, inputSel)  // US-REPAIR-01（候选只取结构/文本，不带输入值）
    });
  }

  function flushInputTimers() {
    if (!inputTimers.length) return;
    var pending = inputTimers;
    inputTimers = [];
    for (var i = 0; i < pending.length; i++) {
      clearTimeout(pending[i].timer);
      commitInputStep(pending[i].el);
    }
  }

  document.addEventListener('input', function (e) {
    if (!isRecording) return;
    var el = e.target;
    // #112 验收发现：录制工具条/断言对话框内的输入（操作符、属性名、等待秒数）不得录成业务步骤
    if (el && el.closest && el.closest('.recorder-toolbar, .recorder-assert-dialog, .recorder-mini-dialog')) return;
    if (!isInputElement(el)) return;
    if ((el.type || '').toLowerCase() === 'file') return;  // US-RECORD-03：file input 由 change 监听专管（防 fakepath 噪音步）
    // #109：原生 select 的 input 事件由 change 监听统一记 select_option，
    // 此处跳过——否则同一选择会先挂起一个 input 步（值=option value，丢 label）
    if (el.tagName === 'SELECT') return;
    if (el.closest('.recorder-toolbar')) return;

    for (var i = 0; i < inputTimers.length; i++) {
      if (inputTimers[i].el === el) {
        clearTimeout(inputTimers[i].timer);
        inputTimers.splice(i, 1);
        break;
      }
    }
    var timer = setTimeout(function () {
      inputTimers = inputTimers.filter(function (it) { return it.el !== el; });
      commitInputStep(el);
    }, CONFIG.inputDebounceMs);
    inputTimers.push({ el: el, timer: timer });
  }, true);

  // hover 轨迹（US-RECORD-02 BR-4：被动记录最近悬停元素/时间，不落步骤；
  // 菜单容器内的移动不刷新轨迹——否则点击自身的移动会盖住真正的触发器）
  var lastHoverEl = null;
  var lastHoverTime = 0;
  document.addEventListener('mouseover', function (e) {
    if (e.target.closest && e.target.closest(MENU_CONTAINER_SEL)) return;
    lastHoverEl = e.target;
    lastHoverTime = Date.now();
  }, { passive: true, capture: true });

  // hover 菜单项推断（US-RECORD-02 BR-4 隐式前置）：命中菜单容器且触发器在容器外、3s 内才标
  var MENU_CONTAINER_SEL = '[role="menu"], [role="listbox"], .el-dropdown-menu, .el-select-dropdown, .el-menu--popup';
  var lastContextmenuTime = 0;  // 右键触发的菜单不需要 hover 前置（排除误标）
  function inferHoverChain(target) {
    var menu = target.closest && target.closest(MENU_CONTAINER_SEL);
    if (!menu || !lastHoverEl || !lastHoverTime) return null;
    if (Date.now() - lastHoverTime > 3000) return null;
    if (menu.contains(lastHoverEl)) return null;  // 触发器在菜单内（级联/误触）不标
    if (Date.now() - lastContextmenuTime < 3000) return null;  // 菜单是右键打开的，点击不依赖 hover
    return generateSelector(lastHoverEl);
  }

  // 4. 右键菜单触发（US-RECORD-02 BR-1）：录右键触发步骤；不拦默认行为
  // （页面自定义菜单的菜单项点击由既有 click 监听/容器规则捕获；浏览器原生菜单仅留本步骤，边界 4）
  document.addEventListener('contextmenu', function (e) {
    if (!isRecording) return;
    if (e.target.closest && e.target.closest('.recorder-toolbar, .recorder-assert-dialog, .recorder-mini-dialog')) return;
    flushInputTimers();  // issue #22：先落盘挂起的输入步（时间序保真）
    var el = e.target && e.target.nodeType === 1 ? e.target : (e.target && e.target.parentElement);
    if (!el || el.tagName === 'BODY' || el.tagName === 'HTML') return;
    lastContextmenuTime = Date.now();  // BR-4 联动：右键打开的菜单后续点击不标 hover_chain
    var cmSel = generateSelector(el);
    sendStep('contextmenu', cmSel, { tagHtml: getTagHtml(el), echoName: accessibleName(el, null), locators: generateCandidates(el, cmSel) });  // US-REPAIR-01：locators 备用候选链
  }, true);

  // 5. 滚轮/虚拟滚动（US-RECORD-02 BR-2/R-4）：按滚动区域累计 deltaY，静默 800ms 合并一条
  var SCROLL_QUIET_MS = 800;
  var SCROLL_MIN_DELTA = 50;
  var scrollState = { el: null, isWindow: false, deltaY: 0, timer: null };
  var scrollLastTops = new WeakMap();

  function scrollableRegionOf(el) {
    // 最近可滚动祖先（overflowY auto/scroll 且内容溢出）；无则窗口级
    var cur = el && el.nodeType === 1 ? el : null;
    while (cur && cur !== document.body && cur !== document.documentElement) {
      try {
        var st = window.getComputedStyle(cur);
        if (/(auto|scroll)/.test(st.overflowY) && cur.scrollHeight > cur.clientHeight) return cur;
      } catch (_) { /* ignore */ }
      cur = cur.parentElement;
    }
    return null;
  }

  function scrollDeltaOf(el, isWindow) {
    var key = isWindow ? document.documentElement : el;
    var top = isWindow ? (window.scrollY || document.documentElement.scrollTop || 0) : el.scrollTop;
    var prev = scrollLastTops.has(key) ? scrollLastTops.get(key) : top;
    scrollLastTops.set(key, top);
    return top - prev;
  }

  function flushScroll() {
    var st = scrollState;
    scrollState = { el: null, isWindow: false, deltaY: 0, timer: null };
    if (Math.abs(st.deltaY) < SCROLL_MIN_DELTA) return;  // 微小滚动不录（阈值防噪音）
    if (st.isWindow) {
      sendStep('scroll', { method: 'css selector', value: 'html' }, { extra: { delta_y: st.deltaY } });
    } else if (st.el) {
      var scrollSel = generateSelector(st.el);
      sendStep('scroll', scrollSel, { extra: { delta_y: st.deltaY }, locators: generateCandidates(st.el, scrollSel) });  // US-REPAIR-01
    }
  }

  document.addEventListener('scroll', function (e) {
    if (!isRecording) return;
    flushInputTimers();  // issue #22：先落盘挂起的输入步（时间序保真）
    var isWindow = (e.target === document || e.target === window || !e.target);
    var region = isWindow ? null : scrollableRegionOf(e.target);
    if (!isWindow && !region) isWindow = true;  // 元素不可滚动 → 归窗口级
    var curEl = isWindow ? null : region;
    if (scrollState.timer && (scrollState.el !== curEl || scrollState.isWindow !== isWindow)) {
      clearTimeout(scrollState.timer);  // 区域切换：先落前一条
      flushScroll();
    }
    if (!scrollState.timer) {
      scrollState.el = curEl;
      scrollState.isWindow = isWindow;
      scrollState.deltaY = 0;
    }
    scrollState.deltaY += scrollDeltaOf(curEl, isWindow);
    if (scrollState.timer) clearTimeout(scrollState.timer);
    scrollState.timer = setTimeout(flushScroll, SCROLL_QUIET_MS);
  }, { passive: true, capture: true });

  // 6. HTML5 拖拽（US-RECORD-02 BR-3）：dragstart 记起点 → dragover 节流记落点 → drop 成步
  var dragState = null;  // { selector, locators, frameChain, tagHtml, name, lastTarget, lastTime }
  var pendingKey = null;  // #108：连按合并 { key, selector, locators, count, at, timer }

  // 跨 frame 拖拽状态共享：dragstart 只在起点 frame 触发、drop 在终点 frame 触发，两边的
  // dragState 变量互不可见（此前跨 iframe 拖拽完全不产生步骤）——起点状态发布到
  // window.__uitestDragState，同源时同时写 window.top；跨域 try/catch 降级为本 frame 内共享
  // （跨域 iframe 不注入录制逻辑，drop 侧本就无步骤可产，见 computeFrameChain 的 cross-origin 分支）
  var DRAG_STATE_KEY = '__uitestDragState';

  function publishDragState(state) {
    try { window[DRAG_STATE_KEY] = state; } catch (_) { /* 忽略 */ }
    try {
      if (window.top && window.top !== window) window.top[DRAG_STATE_KEY] = state;
    } catch (_) { /* 跨域 top 不可访问：仅本 frame 内共享 */ }
  }

  function readSharedDragState() {
    if (IN_IFRAME) {
      try {
        if (window.top && window.top[DRAG_STATE_KEY]) return window.top[DRAG_STATE_KEY];
      } catch (_) { /* 跨域回退本文档 */ }
    }
    try { return window[DRAG_STATE_KEY] || null; } catch (_) { return null; }
  }

  function clearSharedDragState() {
    try { window[DRAG_STATE_KEY] = null; } catch (_) { /* 忽略 */ }
    try {
      if (window.top && window.top !== window && window.top[DRAG_STATE_KEY]) {
        window.top[DRAG_STATE_KEY] = null;
      }
    } catch (_) { /* 跨域 top 不可访问 */ }
  }

  document.addEventListener('dragstart', function (e) {
    if (!isRecording) return;
    flushInputTimers();  // issue #22：先落盘挂起的输入步（时间序保真）
    var el = e.target && e.target.nodeType === 1
      ? (e.target.closest('[draggable="true"], [draggable]') || e.target) : null;
    if (!el) return;
    var dragSel = generateSelector(el);
    // US-REPAIR-01：源元素候选链在 dragstart 时算好（drop 时源元素可能已移位/重排）
    dragState = {
      selector: dragSel,
      locators: generateCandidates(el, dragSel),
      tagHtml: getTagHtml(el),
      name: accessibleName(el, null),
      // #103：几何锚点（SVG 连线图形）随拖拽步骤携带，报告据此提示补内容断言
      geomAnchor: !!dragSel.geomAnchor,
      // 起点 frame 链：顶层为空数组（sendStep 据空数组不带 frame_chain），跨 frame 时终点 frame 靠它定位起点
      frameChain: (IN_IFRAME && FRAME_CHAIN && FRAME_CHAIN.length) ? FRAME_CHAIN : [],
      lastTarget: null,
      lastTime: 0
    };
    publishDragState(dragState);
  }, true);

  document.addEventListener('dragover', function (e) {
    if (!isRecording) return;
    // 跨 frame：dragover 已在终点 frame 触发，本地无起点状态时回退共享状态
    var state = dragState || readSharedDragState();
    if (!state) return;
    var now = Date.now();
    if (now - state.lastTime < 150) return;  // dragover 高频节流
    state.lastTime = now;
    if (e.target && e.target.nodeType === 1) state.lastTarget = e.target;
  }, true);

  document.addEventListener('drop', function (e) {
    if (!isRecording) return;
    // 跨 frame：drop 在终点 frame 触发，本地无起点状态时回退共享状态（同源 window.top 共享）
    var state = dragState || readSharedDragState();
    if (!state) return;
    var target = (e.target && e.target.nodeType === 1) ? e.target : state.lastTarget;
    // 起点 frame 链随共享状态携带（顶层起点=空数组 → 不带 frame_chain）
    var sourceChain = Array.isArray(state.frameChain) ? state.frameChain : [];
    // 终点元素在当前 iframe 内：extra.target_frame_chain 供回放逐层进入后定位终点（主文档拖拽不带）
    var targetChain = (IN_IFRAME && FRAME_CHAIN && FRAME_CHAIN.length) ? FRAME_CHAIN : null;
    if (target && target !== document.body && target !== document.documentElement) {

      // SVG/Canvas 容器降级（issue #16）：目标在 svg 内时记「容器选择器 + 百分比落点」，
      // 而非几何元素（rect/circle 无语义且 xpath 命名空间不兼容，回放必超时）；
      // 百分比坐标分辨率无关，画布内容增减不影响落点
      var svgRoot = target.closest && target.closest('svg');
      if (svgRoot) {
        var containerSel = null;
        // svg.className 是 SVGAnimatedString（typeof 非 string），用 getAttribute 取原始 class
        var svgCls = svgRoot.getAttribute('class') || '';
        if (svgCls) {
          containerSel = { method: 'css selector', value: 'svg.' + svgCls.split(/\s+/)[0], elemIndex: 0 };
        } else {
          var svgSel = generateSelector(svgRoot);
          containerSel = { method: svgSel.method || '', value: svgSel.value || '', elemIndex: svgSel.elemIndex || 0 };
        }
        var box = svgRoot.getBoundingClientRect();
        var pos = {
          x_percent: box.width ? ((e.clientX - box.left) / box.width * 100).toFixed(2) : '0',
          y_percent: box.height ? ((e.clientY - box.top) / box.height * 100).toFixed(2) : '0'
        };
        var svgExtra = {
          target_method: containerSel.method || '',
          target_value: containerSel.value || '',
          target_elem_index: containerSel.elemIndex || 0,
          drop_position: pos
        };
        if (targetChain) svgExtra.target_frame_chain = targetChain;
        if (state.geomAnchor) svgExtra.geom_anchor = true;  // #103：几何锚点模式标注
        sendStep('drag', state.selector, {
          tagHtml: state.tagHtml,
          extra: svgExtra,
          echoName: state.name,
          locators: state.locators,
          frameChain: sourceChain
        });
      } else {
        // 非 SVG：既有元素定位链路不变
        var tgtSel = generateSelector(target);
        var tgtExtra = {
          target_method: tgtSel.method || '',
          target_value: tgtSel.value || '',
          target_elem_index: tgtSel.elemIndex || 0,
        };
        if (targetChain) tgtExtra.target_frame_chain = targetChain;
        if (state.geomAnchor) tgtExtra.geom_anchor = true;  // #103：几何锚点模式标注
        sendStep('drag', state.selector, {
          tagHtml: state.tagHtml,
          extra: tgtExtra,
          echoName: state.name,
          locators: state.locators,
          frameChain: sourceChain
        });
      }
      if (state.geomAnchor) {
        log('[几何锚点] 已按「分组文本 × 图形」记录；建议连线前后各追加一次断言（assert_count 对 g>path），端点正确性无 DOM 级证据');
      }
    }
    dragState = null;
    clearSharedDragState();
  }, true);

  document.addEventListener('dragend', function () {
    dragState = null;  // 未 drop（ESC/拖出窗口）丢弃（不产生悬空拖拽步骤）
    clearSharedDragState();
  }, true);

  // ============ US-RECORD-04：事件面补全（原生对话框/键盘 Enter·Tab/双击） ============

  // 8. 原生对话框包装器（BR-2/BR-3）：调原生 API 让对话框照常弹出给用户，
  // 按真实返回值记录选择后原样返回应用——同步语义零偏差、用户真实选择如实入库。
  // （Playwright 的 dialog handler 拿不到用户选择，包装器是忠实记录的唯一可靠路径）
  (function installDialogRecorder() {
    var nativeAlert = window.alert;
    var nativeConfirm = window.confirm;
    var nativePrompt = window.prompt;

    window.alert = function (msg) {
      nativeAlert.call(window, msg);
      flushInputTimers();  // issue #22：先落盘挂起的输入步（时间序保真）
      sendStep('dialog', { method: '', value: '' }, {
        extra: { type: 'alert', message: String(msg), action: 'accept', prompt_text: '' },
        echoName: 'alert'
      });
    };

    window.confirm = function (msg) {
      var result = nativeConfirm.call(window, msg);  // 原生对话框，用户真实操作
      flushInputTimers();  // issue #22：先落盘挂起的输入步（时间序保真）
      sendStep('dialog', { method: '', value: '' }, {
        extra: {
          type: 'confirm', message: String(msg),
          action: result ? 'accept' : 'dismiss', prompt_text: ''
        },
        echoName: 'confirm'
      });
      return result;  // 应用拿到真实选择，行为零偏差
    };

    window.prompt = function (msg, defVal) {
      var result = nativePrompt.call(window, msg, defVal);
      flushInputTimers();  // issue #22：先落盘挂起的输入步（时间序保真）
      sendStep('dialog', { method: '', value: '' }, {
        extra: {
          type: 'prompt', message: String(msg),
          action: (result === null) ? 'dismiss' : 'accept',
          prompt_text: (result === null) ? '' : String(result)
        },
        echoName: 'prompt'
      });
      return result;
    };
  })();

  // 9. 键盘按键（#108 白名单扩展）：Enter 提交/Tab 焦点链保持原逻辑；控制键集 +
  // 组合键（Ctrl/Alt/Meta+可打印键 → Playwright 'Control+a' 形态）入 key_press；
  // 纯字符键不入（input 防抖步骤已承载，防双录）。
  var KEY_WHITELIST = {
    Escape: 'Escape', Esc: 'Escape',
    ArrowUp: 'ArrowUp', ArrowDown: 'ArrowDown', ArrowLeft: 'ArrowLeft', ArrowRight: 'ArrowRight',
    Home: 'Home', End: 'End', PageUp: 'PageUp', PageDown: 'PageDown',
    Delete: 'Delete', Backspace: 'Backspace'
  };

  // 连按合并（#108）：同键 1s 内累计 press_count；任何非 key_press 步骤先落盘
  function flushPendingKey() {
    if (!pendingKey) return;
    var p = pendingKey;
    pendingKey = null;
    if (p.timer) clearTimeout(p.timer);
    var extra = { key: p.key, press_count: p.count };
    if (p.selector && p.selector.geomAnchor) extra.geom_anchor = true;
    sendStep('key_press', p.selector, {
      extra: extra,
      echoName: p.count > 1 ? p.key + ' ×' + p.count : p.key,
      locators: p.locators
    });
  }

  function isEditableTarget(el) {
    if (!el || el.nodeType !== 1) return false;
    var tag = (el.tagName || '').toUpperCase();
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
    return !!el.isContentEditable;
  }

  function comboKeySyntax(e) {
    if (e.key === 'Control' || e.key === 'Alt' || e.key === 'Meta' || e.key === 'Shift') return '';
    var parts = [];
    if (e.ctrlKey) parts.push('Control');
    if (e.altKey) parts.push('Alt');
    if (e.metaKey) parts.push('Meta');
    if (e.shiftKey) parts.push('Shift');
    if (!parts.length) return '';  // 无修饰键不是组合键
    parts.push(e.key);
    return parts.join('+');
  }

  document.addEventListener('keydown', function (e) {
    if (!isRecording) return;
    var isSpecial = e.key === 'Enter' || e.key === 'Tab';
    var combo = comboKeySyntax(e);
    var plainKey = KEY_WHITELIST[e.key];
    if (!isSpecial && !combo && !plainKey) return;
    if (e.target.closest && e.target.closest('.recorder-toolbar, .recorder-assert-dialog, .recorder-mini-dialog')) return;
    var el = document.activeElement;
    // 编辑控件里的 Backspace/Delete 已由 input 防抖步骤承载值变化，重复录 key_press 是噪音
    if (plainKey && isEditableTarget(el) && (plainKey === 'Backspace' || plainKey === 'Delete')) return;
    flushInputTimers();  // issue #22：先落盘挂起的输入步（时间序保真）
    var hasEl = el && el.nodeType === 1 && el.tagName !== 'BODY' && el.tagName !== 'HTML';
    var selector = hasEl ? generateSelector(el) : { method: '', value: '' };
    // US-REPAIR-01：有焦点元素时携带候选链；无定位步骤（selector 空）不带
    if (isSpecial) {
      flushPendingKey();  // 按键序列时序：先落盘已累计的连按
      // #108：Enter/Tab 带修饰键时保留组合形态（Shift+Tab 反向焦点、Ctrl+Enter 等），
      // 纯 Enter/Tab 逻辑不变（含隐式提交抑制）
      var specialKey = combo || e.key;
      sendStep('key_press', selector, {
        extra: { key: specialKey },
        echoName: specialKey,
        locators: hasEl ? generateCandidates(el, selector) : []
      });
      // Enter 隐式提交抑制登记：记录触发的表单，随后 500ms 内同表单 submit click 丢弃
      if (e.key === 'Enter' && !combo) {
        var frm = (e.target && e.target.form) || (el && el.form) || null;
        if (frm) lastEnterSubmit = { time: Date.now(), form: frm };
      }
      return;
    }
    if (combo) {
      flushPendingKey();
      sendStep('key_press', selector, {
        extra: { key: combo },
        echoName: combo,
        locators: hasEl ? generateCandidates(el, selector) : []
      });
      return;
    }
    // 控制键：同键 1s 内合并计数，其余键/超时先落盘
    var now = Date.now();
    if (pendingKey && pendingKey.key === plainKey
        && pendingKey.selector.value === selector.value && now - pendingKey.at < 1000) {
      pendingKey.count += 1;
      pendingKey.at = now;
      if (pendingKey.timer) clearTimeout(pendingKey.timer);
      pendingKey.timer = setTimeout(flushPendingKey, 1000);
      return;
    }
    flushPendingKey();
    pendingKey = {
      key: plainKey,
      selector: selector,
      locators: hasEl ? generateCandidates(el, selector) : [],
      count: 1,
      at: now,
      timer: setTimeout(flushPendingKey, 1000)
    };
  }, true);

  // 10. 双击（BR-6：树节点展开/表格行编辑场景；回放 locator.dblclick()）
  document.addEventListener('dblclick', function (e) {
    if (!isRecording) return;
    if (e.target.closest && e.target.closest('.recorder-toolbar, .recorder-assert-dialog, .recorder-mini-dialog')) return;
    flushInputTimers();  // issue #22：先落盘挂起的输入步（时间序保真）
    var el = e.target && e.target.nodeType === 1 ? e.target : null;
    if (!el || el.tagName === 'BODY' || el.tagName === 'HTML') return;
    var dblSel = generateSelector(el);
    sendStep('dblclick', dblSel, { tagHtml: getTagHtml(el), echoName: accessibleName(el, null), locators: generateCandidates(el, dblSel) });  // US-REPAIR-01
  }, true);

  // 7. 文件上传（US-RECORD-03 BR-1/BR-4）：input[type=file] change 捕获
  // （含组件库封装的隐藏 input，BR-7；input_value 带文件名保证去重键正确——同 input
  //  换文件 2s 内不误判，边界 3；回放 set_input_files 从项目 files/ 目录取同名文件）
  document.addEventListener('change', function (e) {
    if (!isRecording) return;
    var el = e.target;
    // #112 验收发现：断言对话框内的操作符下拉等控件变更不得录成业务步骤
    if (el && el.closest && el.closest('.recorder-toolbar, .recorder-assert-dialog, .recorder-mini-dialog')) return;

    // #109：原生 select 选中 → select_option（label 进 input_value 便于阅读，
    // value 进 extra 用于 label 重名/仅 value 无语义时消解；去重键含 value）
    if (el && el.tagName === 'SELECT') {
      var option = el.options && el.selectedIndex >= 0 ? el.options[el.selectedIndex] : null;
      if (!option) return;
      flushInputTimers();  // issue #22：先落盘挂起的输入步（时间序保真）
      var optionLabel = (option.label || option.text || '').trim();
      var optionValue = option.value === undefined ? '' : option.value;
      var selectSel = generateSelector(el);
      sendStep('select_option', selectSel, {
        inputValue: optionLabel,
        tagHtml: getTagHtml(el),
        extra: { option_value: optionValue },
        echoName: accessibleName(el, 'combobox'),
        locators: generateCandidates(el, selectSel)  // US-REPAIR-01
      });
      return;
    }

    if (!el || el.tagName !== 'INPUT' || (el.type || '').toLowerCase() !== 'file') return;
    var names = [];
    if (el.files) {
      for (var i = 0; i < el.files.length; i++) names.push(el.files[i].name);
    }
    if (!names.length) return;
    flushInputTimers();  // issue #22：先落盘挂起的输入步（时间序保真）
    var upSel = generateSelector(el);
    sendStep('upload', upSel, {
      inputValue: names.join(', '),
      extra: { filenames: names },
      echoName: accessibleName(el, 'textbox'),  // 文件名属输入值，回显不上屏（BR-1）
      locators: generateCandidates(el, upSel)  // US-REPAIR-01
    });
  }, true);

  // 3. 页面导航检测（SPA 路由/hash 变化 → open 步骤）
  setInterval(function () {
    if (!isRecording) return;
    if (IN_IFRAME) return;  // iframe 自身导航不记 open（回放由主文档导航驱动，BR-3 链只描述元素归属）
    var currentUrl = window.location.href;
    if (currentUrl !== lastUrl) {
      lastUrl = currentUrl;
      if (isInternalUrl(currentUrl)) return;  // US-RECORD-01：浏览器内部页（chrome://newtab 等）不录
      sendStep('open', { method: '', value: currentUrl }, { echoName: hostOf(currentUrl) });
    }
  }, CONFIG.navPollMs);

  // ============ 暴露 API ============

  window.__getStepCount = function () { return stepCount; };
  window.__isRecording = function () { return isRecording; };

  // 外部停止录制接口
  window.stopRecording = function () {
    flushPendingKey();  // #108：连按计数先落盘，停止后不再补发
    isRecording = false;
    log('录制已停止');
  };

  // 手动添加 sleep 步骤（供 1.3.2 工具条调用）
  window.__addSleep = function (seconds) {
    sendStep('sleep', { method: '', value: String(seconds) }, { echoName: seconds + ' 秒' });
  };

  // 调试/测试钩子
  window.__recorder = {
    generateSelector: generateSelector,
    generateCandidates: generateCandidates,  // US-REPAIR-01
    getTagHtml: getTagHtml,
    getXPath: getXPath,
    createToolbar: createToolbar,
    resolveContainerClick: resolveContainerClick,
    findStableAncestor: findStableAncestor,
    textIndexWithin: textIndexWithin,
    CONTAINER_RULES: CONTAINER_RULES,
    implicitRole: implicitRole,
    accessibleName: accessibleName,
    findAssociatedLabelText: findAssociatedLabelText,
    xpathIndex: xpathIndex
  };
  // 测试专用状态重置（生产无影响）
  window.__resetRecorder = function () {
    stepCount = 0;
    isRecording = true;
    lastStepKey = null;
    lastStepTime = 0;
    lastUrl = window.location.href;
    inputTimers = [];
    if (pendingKey && pendingKey.timer) clearTimeout(pendingKey.timer);  // #108：丢弃跨用例残留
    pendingKey = null;
    window.__assertModeActive = false;
    window.__assertTarget = null;
    window.__hoverModeActive = false;  // #110：点选模式跨用例一致复位
    if (window.__updateStepCounter) window.__updateStepCounter(0);
  };

  // 初始 open 步骤（使生成脚本可独立回放；跳过 about:blank 中间页/内部协议页；iframe 不记 open）
  // US-ELEM-01：延迟到 DOMContentLoaded，确保 document.title 已解析，自动建库命名可复用页面标题
  function sendInitialOpen() {
    if (!IN_IFRAME && !isInternalUrl(window.location.href)) {
      sendStep('open', { method: '', value: window.location.href },
               { echoName: hostOf(window.location.href) });
    }
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', sendInitialOpen, { once: true });
  } else {
    sendInitialOpen();
  }

  log('recorder.js 核心录制逻辑已加载');

  // ============ 悬浮工具条（1.3.2） ============

  function createToolbar() {
    if (document.querySelector('.recorder-toolbar')) return;  // 幂等
    var toolbar = document.createElement('div');
    toolbar.className = 'recorder-toolbar';
    toolbar.style.cssText =
      'position: fixed; top: 10px; left: 50%; transform: translateX(-50%);' +
      'z-index: 2147483647; background: #1a1a2e; color: #fff; border-radius: 8px;' +
      'padding: 8px 16px; font-family: -apple-system, "Segoe UI", Roboto, sans-serif;' +
      'font-size: 14px; display: flex; align-items: center; gap: 12px;' +
      'box-shadow: 0 4px 20px rgba(0,0,0,0.5); user-select: none;';

    // 状态指示灯
    var statusDot = document.createElement('span');
    statusDot.className = 'recorder-status';
    statusDot.style.cssText =
      'display: inline-block; width: 10px; height: 10px; border-radius: 50%;' +
      'background: #4caf50; animation: recorder-blink 1s infinite;';
    toolbar.appendChild(statusDot);

    // 状态文字
    var statusText = document.createElement('span');
    statusText.className = 'recorder-status-text';
    statusText.textContent = '录制中';
    statusText.style.fontWeight = '500';
    toolbar.appendChild(statusText);

    // 步骤计数
    var stepCounter = document.createElement('span');
    stepCounter.id = 'recorder-step-counter';
    stepCounter.textContent = stepCount + ' 步';
    stepCounter.style.cssText = 'color: #aaa; font-size: 12px;';
    toolbar.appendChild(stepCounter);

    // 最近动作回显区（US-RECORDUX-01）：动作行 + hint 行（容器规则提示上浮）；
    // 在 .recorder-toolbar 内，既有点击/输入排除规则覆盖（被测页面零侵入）
    var echoWrap = document.createElement('div');
    echoWrap.style.cssText = 'display: flex; flex-direction: column; line-height: 1.3; max-width: 340px;';
    var echoLine = document.createElement('span');
    echoLine.className = 'recorder-echo';
    echoLine.style.cssText = 'color: #8fd3ff; font-size: 12px; white-space: nowrap;' +
      'overflow: hidden; text-overflow: ellipsis; max-width: 340px;';
    var echoHint = document.createElement('span');
    echoHint.className = 'recorder-echo-hint';
    echoHint.style.cssText = 'color: #e6a23c; font-size: 11px; white-space: nowrap;' +
      'overflow: hidden; text-overflow: ellipsis; max-width: 340px; display: none;';
    echoWrap.appendChild(echoLine);
    echoWrap.appendChild(echoHint);
    toolbar.appendChild(echoWrap);

    // 桥接注册：iframe 内经 window.top.__recorderEcho 上浮（边界 1）；
    // 多 tab 经 localStorage + storage 事件同步到本条（边界 2；storage 仅跨 tab 触发，本 tab 直渲）
    window.__recorderEcho = function (text, hint) { renderEcho(text, hint); };
    window.addEventListener('storage', function (e) {
      if (e.key !== '__recorderEcho' || !e.newValue) return;
      try {
        var d = JSON.parse(e.newValue);
        renderEcho(d.text, d.hint || '');
      } catch (_) { /* 脏数据忽略 */ }
    });

    function makeBtn(text, bg) {
      var btn = document.createElement('button');
      btn.textContent = text;
      btn.style.cssText = 'background: ' + bg + '; border: none; color: #fff;' +
        'padding: 4px 12px; border-radius: 4px; cursor: pointer; font-size: 12px;';
      return btn;
    }

    // 断言按钮
    var assertBtn = makeBtn('🔍 断言', '#333');
    assertBtn.className = 'assert-btn';
    assertBtn.onclick = function () { window.__setAssertMode(!window.__assertModeActive); };
    toolbar.appendChild(assertBtn);

    // #110 悬停点选按钮（独立 hover 步骤；不做自动 mouseover 捕获——噪声太大）
    var hoverBtn = makeBtn('👆 悬停', '#333');
    hoverBtn.className = 'hover-btn';
    hoverBtn.onclick = function () { window.__setHoverMode(!window.__hoverModeActive); };
    toolbar.appendChild(hoverBtn);

    // #112：页面级断言（URL/标题，免点选直填）
    var pageAssertBtn = makeBtn('🛡 页面断言', '#333');
    pageAssertBtn.className = 'page-assert-btn';
    pageAssertBtn.onclick = function () { window.__showPageAssertDialog(); };
    toolbar.appendChild(pageAssertBtn);

    // 等待按钮（自定义输入对话框：Playwright 会自动 dismiss 原生 prompt，不可用原生）
    var waitBtn = makeBtn('⏱ 等待', '#333');
    waitBtn.className = 'wait-btn';
    waitBtn.onclick = function () {
      var input = document.createElement('input');
      input.type = 'number';
      input.min = '0.5';
      input.step = '0.5';
      input.value = '2';
      input.className = 'wait-seconds-input';
      input.style.cssText = 'width: 90px; margin-bottom: 10px; padding: 4px 6px;' +
        'border: 1px solid #ccc; border-radius: 4px; font-size: 13px;';
      window.__showMiniDialog({
        title: '等待秒数：',
        bodyEl: input,
        buttons: [
          {
            text: '确定', bg: '#2196f3', className: 'wait-confirm-btn',
            onClick: function () {
              var seconds = parseFloat(input.value);
              window.__removeMiniDialog();
              if (seconds && seconds > 0) {
                window.__addSleep(seconds);
              }
            }
          },
          { text: '取消', bg: '#999', className: 'mini-cancel-btn', onClick: window.__removeMiniDialog }
        ]
      });
      setTimeout(function () { input.focus(); }, 50);
    };
    toolbar.appendChild(waitBtn);

    // 停止按钮（自定义确认对话框：Playwright 会自动 dismiss 原生 confirm，不可用原生）
    var stopBtn = makeBtn('⏹ 停止录制', '#e74c3c');
    stopBtn.className = 'stop-btn';
    stopBtn.onclick = function () {
      window.__showMiniDialog({
        title: '确定停止录制吗？',
        buttons: [
          {
            text: '确定停止', bg: '#e74c3c', className: 'stop-confirm-btn',
            onClick: function () {
              window.__removeMiniDialog();
              isRecording = false;
              window.__setAssertMode(false);
              toolbar.style.opacity = '0.5';
              statusDot.style.background = '#e74c3c';
              statusDot.style.animation = 'none';
              statusText.textContent = '已停止';
              log('录制已手动停止');
              if (window.__notifyStop) {
                window.__notifyStop();  // 通知 Python 端关闭会话
              } else {
                log('Python 端未注册 __notifyStop，仅前端停止');  // 降级：不报错但留痕
              }
            }
          },
          { text: '取消', bg: '#999', className: 'mini-cancel-btn', onClick: window.__removeMiniDialog }
        ]
      });
    };
    toolbar.appendChild(stopBtn);

    // 闪烁动画样式
    var style = document.createElement('style');
    style.textContent = '@keyframes recorder-blink { 0%,100% { opacity: 1; } 50% { opacity: 0.3; } }';
    document.head.appendChild(style);

    // 计数更新钩子（sendStep 内调用）
    window.__updateStepCounter = function (count) {
      var counter = document.getElementById('recorder-step-counter');
      if (counter) counter.textContent = count + ' 步';
    };

    // 计数累加入口（US-SELECTOR-03：主文档/iframe 共用；iframe 经 window.top 调到此处）
    window.__bumpStepCounter = function () {
      stepCount++;
      window.__updateStepCounter(stepCount);
      return stepCount;
    };

    (document.body || document.documentElement).appendChild(toolbar);
    log('录制工具条已加载');
  }

  // ============ 迷你对话框（自定义 DOM；Playwright 自动 dismiss 原生 confirm/prompt，禁用原生） ============

  /**
   * __showMiniDialog({title, bodyEl, buttons:[{text, bg, className, onClick}]})
   * 通用迷你对话框（停止确认 / 等待输入 共用）。
   */
  window.__showMiniDialog = function (opts) {
    window.__removeMiniDialog();
    var dialog = document.createElement('div');
    dialog.className = 'recorder-mini-dialog';
    dialog.style.cssText =
      'position: fixed; top: 60px; left: 50%; transform: translateX(-50%);' +
      'z-index: 2147483647; background: #fff; color: #333; border-radius: 8px;' +
      'padding: 12px 16px; font-family: -apple-system, "Segoe UI", Roboto, sans-serif;' +
      'font-size: 13px; box-shadow: 0 4px 20px rgba(0,0,0,0.4); max-width: 420px;';

    if (opts.title) {
      var info = document.createElement('div');
      info.style.cssText = 'margin-bottom: 10px; word-break: break-all;';
      info.textContent = opts.title;
      dialog.appendChild(info);
    }

    if (opts.bodyEl) dialog.appendChild(opts.bodyEl);

    (opts.buttons || []).forEach(function (b) {
      var btn = document.createElement('button');
      btn.textContent = b.text;
      btn.className = b.className || '';
      btn.style.cssText = 'background: ' + (b.bg || '#333') + '; border: none; color: #fff;' +
        'padding: 4px 12px; border-radius: 4px; cursor: pointer; font-size: 12px; margin-right: 8px;';
      btn.onclick = b.onClick;
      dialog.appendChild(btn);
    });

    (document.body || document.documentElement).appendChild(dialog);
  };

  window.__removeMiniDialog = function () {
    var old = document.querySelector('.recorder-mini-dialog');
    if (old) old.remove();
  };

  // ============ 断言模式（1.3.2） ============

  window.__assertModeActive = false;
  window.__assertTarget = null;
  // #110：独立悬停点选模式（复用断言点选交互，含 iframe/frame_chain；不做自动 mouseover 捕获）
  window.__hoverModeActive = false;

  window.__setHoverMode = function (enabled) {
    window.__hoverModeActive = enabled;
    if (enabled) window.__setAssertMode(false);  // 两种点选模式互斥
    var btn = document.querySelector('.recorder-toolbar .hover-btn');
    if (btn) {
      btn.style.background = enabled ? '#ff9800' : '#333';
      btn.textContent = enabled ? '👆 悬停 (开启)' : '👆 悬停';
    }
    log('悬停点选: ' + (enabled ? '开启（点击目标元素记录 hover 步骤）' : '关闭'));
  };

  window.__setAssertMode = function (enabled) {
    window.__assertModeActive = enabled;
    if (enabled && window.__hoverModeActive) window.__setHoverMode(false);  // 互斥
    var btn = document.querySelector('.recorder-toolbar .assert-btn');
    if (btn) {
      btn.style.background = enabled ? '#ff9800' : '#333';
      btn.textContent = enabled ? '🔍 断言 (开启)' : '🔍 断言';
    }
    log('断言模式: ' + (enabled ? '开启' : '关闭'));
  };

  // 迷你断言对话框（三键：文本断言 / 可见断言 / 取消；不用 confirm 避免"取消"歧义）
  window.__showAssertDialog = function () {
    window.__removeAssertDialog();
    var target = window.__assertTarget;
    if (!target) return;

    var dialog = document.createElement('div');
    dialog.className = 'recorder-assert-dialog';
    dialog.style.cssText =
      'position: fixed; top: 60px; left: 50%; transform: translateX(-50%);' +
      'z-index: 2147483647; background: #fff; color: #333; border-radius: 8px;' +
      'padding: 12px 16px; font-family: -apple-system, "Segoe UI", Roboto, sans-serif;' +
      'font-size: 13px; box-shadow: 0 4px 20px rgba(0,0,0,0.4); max-width: 420px;';

    var info = document.createElement('div');
    info.style.cssText = 'margin-bottom: 10px; word-break: break-all;';
    info.textContent = '断言目标: ' + (target.selector.value || '(无定位)') +
      (target.text ? ' | 文本: "' + target.text.substring(0, 50) + '"' : '');
    dialog.appendChild(info);

    // #112：操作符选择（文本/属性用；数量断言走 Web 端添加对话框）
    var operatorSel = document.createElement('select');
    operatorSel.className = 'assert-operator-select';
    operatorSel.style.cssText = 'margin-bottom: 8px; padding: 4px 6px; font-size: 12px;';
    [['contains', '包含'], ['eq', '等于'], ['not_contains', '不包含'], ['regex', '正则']]
      .forEach(function (pair) {
        var opt = document.createElement('option');
        opt.value = pair[0];
        opt.textContent = pair[1];
        operatorSel.appendChild(opt);
      });
    dialog.appendChild(operatorSel);

    // #112：属性名输入（属性断言用；默认 disabled，覆盖禁用/勾选/只读/值直通车）
    var attrInput = document.createElement('input');
    attrInput.className = 'assert-attr-input';
    attrInput.placeholder = '属性名（如 disabled/checked/value），属性断言用';
    attrInput.style.cssText = 'width: 100%; box-sizing: border-box; margin-bottom: 8px;' +
      'padding: 4px 6px; font-size: 12px; border: 1px solid #ccc; border-radius: 4px;';
    dialog.appendChild(attrInput);

    function makeChoice(text, bg) {
      var btn = document.createElement('button');
      btn.textContent = text;
      btn.style.cssText = 'background: ' + bg + '; border: none; color: #fff;' +
        'padding: 4px 12px; border-radius: 4px; cursor: pointer; font-size: 12px; margin-right: 8px;';
      return btn;
    }

    var textBtn = makeChoice('文本断言', '#2196f3');
    textBtn.className = 'assert-text-btn';
    textBtn.onclick = function () { window.__confirmAssert('text'); };
    if (target.sensitive) {
      // 安全红线：密码框不做值断言，避免把明文写进步骤/脚本/报告
      textBtn.disabled = true;
      textBtn.style.opacity = '0.5';
      textBtn.style.cursor = 'not-allowed';
      textBtn.title = '密码框不做文本断言（避免保存明文），请改用可见断言';
    }
    dialog.appendChild(textBtn);

    var attrBtn = makeChoice('属性断言', '#9c27b0');
    attrBtn.className = 'assert-attribute-btn';
    attrBtn.onclick = function () { window.__confirmAssert('attribute'); };
    dialog.appendChild(attrBtn);

    var hiddenBtn = makeChoice('不可见断言', '#607d8b');
    hiddenBtn.className = 'assert-hidden-btn';
    hiddenBtn.onclick = function () { window.__confirmAssert('hidden'); };
    dialog.appendChild(hiddenBtn);

    var visibleBtn = makeChoice('可见断言', '#4caf50');
    visibleBtn.className = 'assert-visible-btn';
    visibleBtn.onclick = function () { window.__confirmAssert('visible'); };
    dialog.appendChild(visibleBtn);

    var cancelBtn = makeChoice('取消', '#999');
    cancelBtn.className = 'assert-cancel-btn';
    cancelBtn.onclick = function () {
      window.__assertTarget = null;
      window.__removeAssertDialog();
      window.__setAssertMode(false);
      log('断言已取消');
    };
    dialog.appendChild(cancelBtn);

    (document.body || document.documentElement).appendChild(dialog);
  };

  // #112：页面级断言（URL/标题）——免点选直填，工具条入口
  window.__showPageAssertDialog = function () {
    var typeSel = document.createElement('select');
    typeSel.className = 'page-assert-type';
    typeSel.style.cssText = 'margin-bottom: 8px; padding: 4px 6px; font-size: 13px;';
    [['url', 'URL'], ['title', '页面标题']].forEach(function (pair) {
      var opt = document.createElement('option');
      opt.value = pair[0];
      opt.textContent = pair[1];
      typeSel.appendChild(opt);
    });
    var opSel = document.createElement('select');
    opSel.className = 'page-assert-operator';
    opSel.style.cssText = 'margin-left: 8px; margin-bottom: 8px; padding: 4px 6px; font-size: 13px;';
    [['contains', '包含'], ['eq', '等于'], ['regex', '正则']].forEach(function (pair) {
      var opt = document.createElement('option');
      opt.value = pair[0];
      opt.textContent = pair[1];
      opSel.appendChild(opt);
    });
    var input = document.createElement('input');
    input.className = 'page-assert-value';
    input.value = String(window.location.href || '');
    input.style.cssText = 'width: 100%; box-sizing: border-box; padding: 4px 6px;' +
      'font-size: 13px; border: 1px solid #ccc; border-radius: 4px;';
    typeSel.onchange = function () {
      input.value = typeSel.value === 'title' ? String(document.title || '')
        : String(window.location.href || '');
    };
    var wrap = document.createElement('div');
    wrap.appendChild(typeSel);
    wrap.appendChild(opSel);
    wrap.appendChild(input);
    window.__showMiniDialog({
      title: '页面断言（URL / 标题）',
      bodyEl: wrap,
      buttons: [
        {
          text: '添加', bg: '#2196f3', className: 'page-assert-confirm',
          onClick: function () {
            window.__recordPageAssert(typeSel.value, opSel.value, input.value);
            window.__removeMiniDialog();
          }
        },
        { text: '取消', bg: '#999', className: 'mini-cancel-btn', onClick: window.__removeMiniDialog }
      ]
    });
  };

  window.__recordPageAssert = function (type, operator, expected) {
    var action = type === 'title' ? 'assert_title' : 'assert_url';
    var extra = operator && operator !== 'contains' ? { operator: operator } : {};
    sendStep(action, { method: '', value: '' }, {
      inputValue: String(expected || ''),
      extra: extra,
      echoName: type === 'title' ? '标题' : 'URL'
    });
    log('断言已添加: ' + action);
  };

  window.__removeAssertDialog = function () {
    var old = document.querySelector('.recorder-assert-dialog');
    if (old) old.remove();
  };

  window.__confirmAssert = function (assertType) {
    var target = window.__assertTarget;
    if (!target) return;
    // 安全红线：密码框不做值断言（即使按钮被程序触发也拦），避免明文落库/进脚本/报告
    if (assertType === 'text' && target.sensitive) {
      log('密码框不做文本断言（避免保存明文），请改用可见断言');
      window.__assertTarget = null;
      window.__removeAssertDialog();
      window.__setAssertMode(false);
      return;
    }
    var dialog = document.querySelector('.recorder-assert-dialog');
    var opEl = dialog && dialog.querySelector('.assert-operator-select');
    var operator = opEl ? opEl.value : 'contains';
    var attrEl = dialog && dialog.querySelector('.assert-attr-input');
    var attribute = attrEl ? String(attrEl.value || '').trim() : '';
    var extra = target.frameChain ? { frame_chain: target.frameChain } : {};
    var action = 'assert_text';
    var inputValue = '';
    if (assertType === 'text') {
      action = 'assert_text';
      inputValue = target.assertText !== undefined ? target.assertText : target.text;
      if (operator && operator !== 'contains') extra.operator = operator;
    } else if (assertType === 'visible') {
      action = 'assert_visible';
    } else if (assertType === 'hidden') {
      action = 'assert_hidden';
    } else if (assertType === 'attribute') {
      if (!attribute) {
        log('属性断言需填写属性名（如 disabled/checked/value）');
        return;
      }
      if (target.sensitive && attribute.toLowerCase() === 'value') {
        log('密码框不记录属性值断言（避免保存明文），请改用可见/属性态断言');
        return;
      }
      if (operator !== 'contains' && operator !== 'eq') {
        log('属性断言仅支持包含/等于操作符');
        return;
      }
      action = 'assert_attribute';
      var attrs = target.attrValues || {};
      inputValue = attrs[attribute] !== undefined ? attrs[attribute]
        : (attribute.toLowerCase() === 'disabled' || attribute.toLowerCase() === 'checked'
          || attribute.toLowerCase() === 'readonly' ? 'true' : '');
      extra.attribute = attribute;
      extra.operator = operator;
    }
    sendStep(action, target.selector, {
      inputValue: inputValue,
      tagHtml: target.tagHtml,
      // US-SELECTOR-03：frame 内断言步骤携带 frame 链（目标捕获时随行）
      extra: extra,
      // US-REPAIR-01：候选链在目标捕获时已算好（随 __assertTarget 留存）
      locators: target.locators,
      // 回显带断言对象文本（页面内容，非输入值，BR-1 口径不涉）
      echoName: (target.text || '').substring(0, 20)
    });
    window.__assertTarget = null;
    window.__removeAssertDialog();
    window.__setAssertMode(false);
    log('断言已添加: ' + action);
  };

  // ============ 初始化（DOM 就绪后挂工具条） ============

  function initToolbar() {
    if (IN_IFRAME) return;  // US-SELECTOR-03 BR-2：iframe 内不重复挂悬浮工具条
    // US-RECORD-01：多 tab 去重——同源 tab 共享 localStorage，首个 tab 挂条，
    // 后续 tab 跳过（工具条常驻主 tab）；跨域 tab localStorage 隔离仍各有条（可录可见）
    try {
      if (window.localStorage.getItem('__recorderPrimaryTab')) return;
      window.localStorage.setItem('__recorderPrimaryTab', '1');
    } catch (_) { /* localStorage 不可用时仍建条（不影响录制） */ }
    createToolbar();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initToolbar);
  } else {
    initToolbar();
  }

  log('recorder.js 工具条与断言模块已加载');
})();
