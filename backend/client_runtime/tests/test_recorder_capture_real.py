"""recorder.js 真实浏览器采集验收（US-ELEM-01 page_title + US-SELECTOR-03 frame_chain）。

用本地静态服务 + 真实 Chromium 注入 recorder.js，验证：
- 首个 open 步骤携带 extra.page_title（外层标题）；
- 主文档 click 步骤携带 page_title；
- 同源 iframe 内 click 步骤携带 frame_chain + 外层 page_title；
- 主文档拖到同源 iframe 内：起点在顶层不带 frame_chain，终点带 extra.target_frame_chain；
- iframe 内起点拖到同 iframe 内终点：frame_chain 与 target_frame_chain 相同。

默认跳过（真实 Chromium），仅显式开启：

    cd backend/client_runtime
    RUN_RECORDER_CAPTURE_INTEGRATION=1 ../.venv/Scripts/python.exe -m pytest \
        tests/test_recorder_capture_real.py -v
"""
import contextlib
import http.server
import os
import sys
import threading
import time
from functools import partial
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.sync_api import sync_playwright  # noqa: E402

pytestmark = pytest.mark.skipif(
    os.environ.get('RUN_RECORDER_CAPTURE_INTEGRATION') != '1',
    reason='真实浏览器验收默认跳过（设置 RUN_RECORDER_CAPTURE_INTEGRATION=1 执行）',
)

PUBLIC_DIR = Path(__file__).resolve().parents[3] / 'frontend' / 'public'
RECORDER_JS = Path(__file__).resolve().parents[1] / 'public' / 'recorder.js'
PAGE_TITLE = 'iframe 录制演示页（外层）'

STUB = """
window.__captured = window.__captured || [];
window.saveStep = function (json) {
  try {
    var step = JSON.parse(json);
    (window.top.__captured = window.top.__captured || []).push(step);
  } catch (e) { /* 跨域 top 不可访问：忽略 */ }
};
window.logInfo = function () {};
"""

# 拖拽验收页由测试自己在系统临时目录生成（不进仓库），主页面仅 draggable 源 + iframe，
# 内层页含放置区与内层源；放置区在 dragover 中 preventDefault 才会触发 drop（HTML5 DnD 语义）
DRAG_MAIN_HTML = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>跨 frame 拖拽演示页（外层）</title>
<style>
  body { margin: 0; }
  #drag-source { width: 80px; height: 40px; margin: 40px; background: #4a90e2; }
  #drop-frame { position: absolute; left: 300px; top: 40px; width: 300px; height: 200px; border: 1px solid #999; }
</style></head>
<body>
<div id="drag-source" draggable="true">拖拽源</div>
<iframe id="drop-frame" src="drag-frame.html"></iframe>
</body></html>
"""

DRAG_FRAME_HTML = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>跨 frame 拖拽终点</title>
<style>
  body { margin: 0; }
  #drop-zone { width: 220px; height: 120px; margin: 20px; border: 2px dashed #88a; background: #eef; }
  #inner-source { width: 80px; height: 30px; margin: 12px; background: #e67e22; }
</style></head>
<body>
<div id="drop-zone">放置区</div>
<div id="inner-source" draggable="true">内层拖拽源</div>
<script>
  document.addEventListener('dragover', function (e) { e.preventDefault(); });
  document.addEventListener('drop', function (e) { e.preventDefault(); });
</script>
</body></html>
"""


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D401 - 测试静默
        pass


@pytest.fixture
def drag_site(tmp_path):
    """临时目录生成两张同源 HTML（主页面 + iframe 内容），静态服务指向该目录。"""
    (tmp_path / 'drag-main.html').write_text(DRAG_MAIN_HTML, encoding='utf-8')
    (tmp_path / 'drag-frame.html').write_text(DRAG_FRAME_HTML, encoding='utf-8')
    httpd = http.server.ThreadingHTTPServer(
        ('127.0.0.1', 0), partial(_QuietHandler, directory=str(tmp_path)))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{httpd.server_address[1]}/drag-main.html'
    finally:
        httpd.shutdown()
        httpd.server_close()


@contextlib.contextmanager
def _recording_page(url):
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            context = browser.new_context()
            context.add_init_script(script=STUB)
            page = context.new_page()
            page.add_init_script(path=str(RECORDER_JS))
            page.goto(url, wait_until='domcontentloaded')
            yield page
        finally:
            browser.close()


def _drag(page, source, target):
    """真实鼠标拖拽（HTML5 DnD）：按下后分步移动再抬起；跨 frame 用主 frame 视口坐标。"""
    src = source.bounding_box()
    tgt = target.bounding_box()
    assert src and tgt, '拖拽源/终点不可见'
    page.mouse.move(src['x'] + src['width'] / 2, src['y'] + src['height'] / 2)
    page.mouse.down()
    page.wait_for_timeout(100)  # 原生拖拽需越过启动阈值后再移向终点
    page.mouse.move(tgt['x'] + tgt['width'] / 2, tgt['y'] + tgt['height'] / 2, steps=12)
    page.wait_for_timeout(100)
    page.mouse.up()


def _wait_step(page, predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        steps = page.evaluate('window.__captured || []')
        for step in steps:
            if predicate(step):
                return step
        page.wait_for_timeout(100)
    raise AssertionError(f'未等到目标步骤：{page.evaluate("window.__captured || []")}')


def test_recorder_captures_page_title_and_frame_chain():
    httpd = http.server.ThreadingHTTPServer(
        ('127.0.0.1', 0), partial(_QuietHandler, directory=str(PUBLIC_DIR)))
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                context = browser.new_context()
                context.add_init_script(script=STUB)
                page = context.new_page()
                page.add_init_script(path=str(RECORDER_JS))
                page.goto(f'http://127.0.0.1:{port}/iframe-demo.html',
                          wait_until='domcontentloaded')

                open_step = _wait_step(page, lambda s: s.get('action') == 'open')
                assert open_step['extra'].get('page_title') == PAGE_TITLE

                page.locator('#outer-btn').click()
                outer = _wait_step(
                    page,
                    lambda s: s.get('action') == 'click'
                    and not (s.get('extra') or {}).get('frame_chain'))
                assert outer['extra'].get('page_title') == PAGE_TITLE

                inner = page.frame_locator('iframe#inner-frame')
                inner.locator('#inner-login').click()
                inner_step = _wait_step(
                    page,
                    lambda s: s.get('action') == 'click'
                    and (s.get('extra') or {}).get('frame_chain'))
                assert inner_step['extra']['frame_chain'] == ['iframe#inner-frame']
                assert inner_step['extra'].get('page_title') == PAGE_TITLE
            finally:
                browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_cross_frame_drag_records_target_frame_chain(drag_site):
    """主文档拖到同源 iframe 内：起点在顶层不带 frame_chain，终点带 target_frame_chain。"""
    with _recording_page(drag_site) as page:
        inner = page.frame_locator('iframe#drop-frame')
        inner.locator('#drop-zone').wait_for(timeout=15000)
        _drag(page, page.locator('#drag-source'), inner.locator('#drop-zone'))

        step = _wait_step(page, lambda s: s.get('action') == 'drag')
        extra = step.get('extra') or {}
        assert step['method'] == 'css selector'
        assert step['value'] == '#drag-source'
        assert extra.get('target_method') == 'css selector'
        assert extra.get('target_value') == '#drop-zone'
        assert extra.get('target_frame_chain') == ['iframe#drop-frame']
        assert 'frame_chain' not in extra  # 起点在顶层，不带链

        page.wait_for_timeout(200)
        drags = [s for s in page.evaluate('window.__captured || []')
                 if s.get('action') == 'drag']
        assert len(drags) == 1  # 跨 frame 只成一条步骤（起点/终点不各记一条）


def test_drag_inside_iframe_keeps_same_source_and_target_frame_chain(drag_site):
    """iframe 内起点拖到同 iframe 内终点：frame_chain 与 target_frame_chain 相同。"""
    with _recording_page(drag_site) as page:
        inner = page.frame_locator('iframe#drop-frame')
        inner.locator('#inner-source').wait_for(timeout=15000)
        _drag(page, inner.locator('#inner-source'), inner.locator('#drop-zone'))

        step = _wait_step(page, lambda s: s.get('action') == 'drag')
        extra = step.get('extra') or {}
        assert step['value'] == '#inner-source'
        assert extra.get('target_value') == '#drop-zone'
        assert extra.get('frame_chain') == ['iframe#drop-frame']
        assert extra.get('target_frame_chain') == ['iframe#drop-frame']
