"""同源 iframe 真实浏览器验收（US-SELECTOR-03 / US-ELEM-01 特殊定位）。

用仓库既有测试页 frontend/public/iframe-demo.html + iframe-inner.html（临时本地 HTTP
服务，不依赖外网/平台服务），验证 find_element 的 frame 链真实进入 iframe 并操作内层
元素；同时确认主文档定位不会误命中内层元素。

默认跳过（真实 Chromium），仅显式开启：

    cd backend/client_runtime
    RUN_FRAME_CHAIN_INTEGRATION=1 ../.venv/Scripts/python.exe -m pytest \
        tests/test_frame_chain_real.py -v
"""
import http.server
import os
import socketserver
import sys
import threading
from functools import partial
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from public.tools import find_element  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

pytestmark = pytest.mark.skipif(
    os.environ.get('RUN_FRAME_CHAIN_INTEGRATION') != '1',
    reason='真实浏览器验收默认跳过（设置 RUN_FRAME_CHAIN_INTEGRATION=1 执行）',
)

PUBLIC_DIR = Path(__file__).resolve().parents[3] / 'frontend' / 'public'


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D401 - 测试静默
        pass


def test_frame_chain_clicks_element_inside_same_origin_iframe():
    handler = partial(_QuietHandler, directory=str(PUBLIC_DIR))
    httpd = socketserver.TCPServer(('127.0.0.1', 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.goto(f'http://127.0.0.1:{port}/iframe-demo.html',
                          wait_until='domcontentloaded')
                inner = page.frame_locator('iframe#inner-frame')
                inner.locator('#inner-login').wait_for(timeout=15000)

                # 主文档对照：外层按钮可点；内层按钮不在主文档命中（防误命中）
                find_element(page, {'method': 'css selector', 'value': '#outer-btn'}).click()
                assert page.locator('#inner-login').count() == 0

                # frame 链真实进入同源 iframe 并点击，内层成功提示出现
                find_element(page, {
                    'method': 'css selector', 'value': '#inner-login',
                    'frame_chain': ['iframe#inner-frame'],
                }).click()
                assert inner.locator('#ok').is_visible()
            finally:
                browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
