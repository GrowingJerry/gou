/**
 * repicker.js - 点选式元素重新拾取 picker（US-REPAIR-02 切片A）
 * 拾取会话（repick_service）以 context.add_init_script 注入，须在 selector_chain.js 之后；
 * 拾取载荷经 window.__repickPicked 绑定（expose_binding）回传 Python 端。
 * 干净浏览器专用：不录步骤、不挂录制工具条，仅提供点选拾取。
 * frame 机制（frameSelector/IN_IFRAME/FRAME_CHAIN）平移自 recorder.js，口径保持一致。
 */
(function () {
  'use strict';

  // 防重复注入（同一 window 多次执行直接退出）
  if (window.__repickerInjected) return;
  window.__repickerInjected = true;

  function log(msg) {
    try { console.log('[repicker] ' + msg); } catch (_) { /* 忽略 */ }
  }

  // ============ iframe 支持（平移自 recorder.js：US-SELECTOR-03 frame 链机制） ============

  // frameSelector 的两个小件依赖随机制一并平移（与 selector_chain.js 同族，保持本文件可独立运行）
  function esc(s) {
    if (window.CSS && typeof window.CSS.escape === 'function') return window.CSS.escape(s);
    return String(s).replace(/[^\w-]/g, '\\$&');
  }

  function isDynamicId(id) {
    if (!id) return false;
    return /^el-id-\d+-\d+$/.test(id) ||      // Element Plus（el-id-7507-3）
           /^:r[0-9a-z]+:$/i.test(id) ||       // React 18 useId / Arco（:r1:）
           /^headlessui-/i.test(id) ||         // HeadlessUI
           /^ember\d+$/i.test(id) ||           // Ember
           /[0-9a-f]{8}-[0-9a-f]{4}-/i.test(id);  // UUID 段
  }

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

  // 跨域/超深：明确提示后退出——不挂监听（BR-5 不静默丢；拾取无法回放定位，同录制口径）
  if (FRAME_CHAIN === 'cross-origin') {
    log('[iframe] 跨域 iframe 内容无法拾取（仅支持同源 iframe）');
    return;
  }
  if (FRAME_CHAIN === 'too-deep') {
    log('[iframe] iframe 嵌套超过 2 层，无法拾取');
    return;
  }

  /** 元素 HTML 快照（限制长度 500，recorder.js getTagHtml 同族） */
  function getTagHtml(el) {
    if (!el) return '';
    try {
      var html = el.outerHTML;
      return html.length > 500 ? html.substring(0, 500) + '...' : html;
    } catch (e) {
      return '';
    }
  }

  // ============ 拾取 UI（覆盖层高亮 + 信息气泡 + 顶部提示条；全部 pointer-events:none 零侵入） ============

  var Z_MAX = '2147483647';
  var overlayEl = null;   // 橙色 2px outline 高亮覆盖层（不改被测元素自身样式）
  var bubbleEl = null;    // 信息小气泡（tag/文本摘要）
  var bannerHintEl = null; // 顶部提示条内的提示行（仅主文档）
  var hoveredEl = null;
  var clearedEl = null;   // Esc 清除后悬停抑制（移出再移入才恢复高亮）

  function ensureOverlay() {
    if (overlayEl) return;
    overlayEl = document.createElement('div');
    overlayEl.className = 'repick-overlay';
    overlayEl.style.cssText =
      'position: fixed; display: none; pointer-events: none; z-index: ' + Z_MAX + ';' +
      'outline: 2px solid #ff9800; outline-offset: 1px; background: rgba(255,152,0,0.08);';
    bubbleEl = document.createElement('div');
    bubbleEl.className = 'repick-bubble';
    bubbleEl.style.cssText =
      'position: fixed; display: none; pointer-events: none; z-index: ' + Z_MAX + ';' +
      'background: #1a1a2e; color: #fff; border-radius: 4px; padding: 2px 8px;' +
      'font-family: -apple-system, "Segoe UI", Roboto, sans-serif; font-size: 12px;' +
      'white-space: nowrap; max-width: 360px; overflow: hidden; text-overflow: ellipsis;' +
      'box-shadow: 0 2px 8px rgba(0,0,0,0.4);';
    (document.body || document.documentElement).appendChild(overlayEl);
    (document.body || document.documentElement).appendChild(bubbleEl);
  }

  function positionOverlay(el) {
    var rect = el.getBoundingClientRect();
    overlayEl.style.left = rect.left + 'px';
    overlayEl.style.top = rect.top + 'px';
    overlayEl.style.width = rect.width + 'px';
    overlayEl.style.height = rect.height + 'px';
    overlayEl.style.display = 'block';
    // 气泡贴元素上沿，上方不足则改贴下沿
    var tag = el.tagName ? el.tagName.toLowerCase() : '';
    var text = (el.innerText || el.textContent || '').trim().substring(0, 30);
    bubbleEl.textContent = '<' + tag + '>' + (text ? ' "' + text + '"' : '');
    bubbleEl.style.left = Math.max(0, rect.left) + 'px';
    bubbleEl.style.top = (rect.top >= 28 ? rect.top - 26 : rect.bottom + 4) + 'px';
    bubbleEl.style.display = 'block';
  }

  function clearHover() {
    hoveredEl = null;
    if (overlayEl) overlayEl.style.display = 'none';
    if (bubbleEl) bubbleEl.style.display = 'none';
  }

  // ============ 顶部提示条（仅主文档；iframe 内提示经 window.top 桥接上浮） ============

  function createBanner() {
    if (IN_IFRAME) return;  // iframe 内不重复挂条（recorder 工具条同款口径）
    if (document.querySelector('.repick-banner')) return;  // 幂等
    var banner = document.createElement('div');
    banner.className = 'repick-banner';
    banner.style.cssText =
      'position: fixed; top: 10px; left: 50%; transform: translateX(-50%);' +
      'z-index: ' + Z_MAX + '; background: #1a1a2e; color: #fff; border-radius: 8px;' +
      'padding: 8px 16px; font-family: -apple-system, "Segoe UI", Roboto, sans-serif;' +
      'font-size: 14px; display: flex; flex-direction: column; align-items: center; gap: 2px;' +
      'box-shadow: 0 4px 20px rgba(0,0,0,0.5); user-select: none;' +
      'pointer-events: none;';  // 纯提示条无交互控件：点击穿透给被测页面（不遮挡拾取目标）
    var title = document.createElement('span');
    title.textContent = '🎯 拾取模式：点击目标元素（Esc 取消悬停高亮）';
    title.style.fontWeight = '500';
    banner.appendChild(title);
    bannerHintEl = document.createElement('span');
    bannerHintEl.className = 'repick-banner-hint';
    bannerHintEl.style.cssText = 'color: #8fd3ff; font-size: 12px; white-space: nowrap;' +
      'overflow: hidden; text-overflow: ellipsis; max-width: 480px; display: none;';
    banner.appendChild(bannerHintEl);
    (document.body || document.documentElement).appendChild(banner);
  }

  // 提示上浮：主文档直渲；iframe 内经 window.top 桥接（同源才可拾取，top 可安全访问）
  function showHint(text, isError) {
    if (!IN_IFRAME) {
      renderHint(text, isError);
      return;
    }
    try {
      if (window.top && window.top.__repickShowHint) {
        window.top.__repickShowHint(text, isError);
        return;
      }
    } catch (_) { /* top 不可访问时本地降级 */ }
    log(text);
  }

  function renderHint(text, isError) {
    if (!bannerHintEl) return;
    bannerHintEl.textContent = text;
    bannerHintEl.style.color = isError ? '#e6a23c' : '#8fd3ff';
    bannerHintEl.style.display = text ? '' : 'none';
  }

  // ============ 拾取事件 ============

  // 悬停高亮（捕获阶段；自身 UI 命中则清高亮）
  function onMouseOver(e) {
    var t = e.target;
    if (!t || t.nodeType !== 1) return;
    if (t.closest && t.closest('.repick-banner, .repick-bubble')) { clearHover(); return; }
    if (t.tagName === 'BODY' || t.tagName === 'HTML') { clearHover(); return; }
    if (clearedEl && t === clearedEl) return;  // Esc 抑制：同一元素需移出再移入才恢复
    clearedEl = null;
    hoveredEl = t;
    ensureOverlay();
    positionOverlay(t);
  }
  document.addEventListener('mouseover', onMouseOver, true);

  // 滚动/缩放后高亮随元素重定位（fixed 定位不随文档滚动）
  function onScrollReposition() {
    if (hoveredEl && overlayEl && overlayEl.style.display !== 'none') {
      try { positionOverlay(hoveredEl); } catch (_) { clearHover(); }
    }
  }
  document.addEventListener('scroll', onScrollReposition, { passive: true, capture: true });
  window.addEventListener('resize', onScrollReposition);

  // Esc 取消悬停高亮（不拦截按键本身，仅清 UI 状态）
  function onKeydown(e) {
    if (e.key !== 'Escape') return;
    clearedEl = hoveredEl;
    clearHover();
  }
  document.addEventListener('keydown', onKeydown, true);

  // 点击捕获：拦截默认行为与冒泡（被测页面零副作用），生成定位并回传
  function onClickCapture(e) {
    if (e.target.closest && e.target.closest('.repick-banner, .repick-bubble')) return;
    e.preventDefault();
    e.stopPropagation();
    var t = e.target;
    if (!t || t.nodeType !== 1 || t.tagName === 'BODY' || t.tagName === 'HTML') return;

    var chain = window.__selectorChain;
    if (!chain || typeof chain.generateSelector !== 'function') {
      showHint('定位组件（selector_chain.js）未加载，请关闭后重新发起拾取', true);
      return;
    }

    var sel;
    try {
      sel = chain.generateSelector(t);
    } catch (err) {
      showHint('定位生成异常：' + err.message + '，请点击其他元素重试', true);
      return;
    }
    // 生成失败（空 value）不回传，提示可重拾
    if (!sel || !sel.value) {
      showHint('无法为该元素生成定位，请点击其他元素重试', true);
      return;
    }

    var locators = [];
    try { locators = chain.generateCandidates(t, sel) || []; } catch (_) { /* 候选失败不阻断拾取 */ }

    var payload = {
      method: sel.method,
      value: sel.value,
      elem_index: (sel.elemIndex !== undefined ? sel.elemIndex : 0),
      locators: locators,  // US-REPAIR-01 备用定位候选链（确认回填时沉淀）
      tag_html: getTagHtml(t),
      text: (t.innerText || t.textContent || '').trim().substring(0, 100),
      // iframe 内拾取携带 frame 链（自顶向下选择器数组；主文档为 null）
      frame_chain: (IN_IFRAME && FRAME_CHAIN && FRAME_CHAIN.length) ? FRAME_CHAIN : null,
      page_url: window.location.href
    };

    if (typeof window.__repickPicked !== 'function') {
      log('__repickPicked 绑定缺失，载荷未回传');
      showHint('拾取回传通道未就绪，请关闭后重新发起拾取', true);
      return;
    }
    try {
      window.__repickPicked(JSON.stringify(payload));
      showHint('已拾取：' + payload.method + ' = ' + payload.value + '（可继续点击其他元素重新拾取）');
      log('已拾取 ' + payload.method + ': ' + payload.value);
    } catch (err) {
      showHint('拾取回传失败：' + err.message, true);
    }
  }
  document.addEventListener('click', onClickCapture, true);

  // ============ 卸载（US-SESSION-01：debug 拾取复用本脚本，退出拾取需摘除监听与 UI） ============
  // 独立拾取会话（repick_service）整浏览器关闭从不调用；debug 通道退出 picking 时经
  // page.evaluate 调用——不摘除点击拦截会让后续脚本驱动的 click 被 preventDefault 吞掉。
  window.__repickTeardown = function () {
    document.removeEventListener('mouseover', onMouseOver, true);
    document.removeEventListener('scroll', onScrollReposition, true);
    window.removeEventListener('resize', onScrollReposition);
    document.removeEventListener('keydown', onKeydown, true);
    document.removeEventListener('click', onClickCapture, true);
    clearHover();
    if (overlayEl && overlayEl.parentNode) overlayEl.parentNode.removeChild(overlayEl);
    if (bubbleEl && bubbleEl.parentNode) bubbleEl.parentNode.removeChild(bubbleEl);
    var banner = document.querySelector('.repick-banner');
    if (banner && banner.parentNode) banner.parentNode.removeChild(banner);
    overlayEl = null;
    bubbleEl = null;
    bannerHintEl = null;
    clearedEl = null;
    window.__repickerInjected = false;  // 允许再次进入拾取时重新注入
  };

  // ============ 初始化（DOM 就绪后挂提示条；监听器已挂 document 不受影响） ============

  window.__repickShowHint = renderHint;  // iframe → 主文档提示桥接入口

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', createBanner);
  } else {
    createBanner();
  }

  log('repicker.js 拾取模式已加载' + (IN_IFRAME ? '（iframe 内，frame_chain=' + JSON.stringify(FRAME_CHAIN) + '）' : ''));

})();
