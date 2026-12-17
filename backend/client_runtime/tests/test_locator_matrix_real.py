"""多 demo 页面定位方式真实浏览器验收（US-SELECTOR-01/02 + 元素库兼容层）。

用仓库既有 demo 页面（frontend/public）临时起本地静态服务，逐一验证 find_element 支持
的定位方式：id / css selector / xpath / tag name / class name / link text /
partial link text / text / role / elem_index。

默认跳过（真实 Chromium），仅显式开启：

    cd backend/client_runtime
    RUN_LOCATOR_MATRIX_INTEGRATION=1 ../.venv/Scripts/python.exe -m pytest \
        tests/test_locator_matrix_real.py -v
"""
import http.server
import os
import sys
import threading
from functools import partial
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from public.tools import find_element  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

pytestmark = pytest.mark.skipif(
    os.environ.get('RUN_LOCATOR_MATRIX_INTEGRATION') != '1',
    reason='真实浏览器验收默认跳过（设置 RUN_LOCATOR_MATRIX_INTEGRATION=1 执行）',
)

PUBLIC_DIR = Path(__file__).resolve().parents[3] / 'frontend' / 'public'


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D401 - 测试静默
        pass


@pytest.fixture(scope='module')
def base_url():
    httpd = http.server.ThreadingHTTPServer(
        ('127.0.0.1', 0), partial(_QuietHandler, directory=str(PUBLIC_DIR)))
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{port}'
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture(scope='module')
def browser():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            yield browser
        finally:
            browser.close()


def _open(browser, base, path):
    page = browser.new_page()
    page.goto(base + path, wait_until='domcontentloaded')
    return page


def _elem(method, value, index=0):
    return {'method': method, 'value': value, 'elem_index': index}


def _id_of(page, elem):
    return find_element(page, elem).get_attribute('id')


def test_iframe_demo_locator_methods(browser, base_url):
    page = _open(browser, base_url, '/iframe-demo.html')
    try:
        assert _id_of(page, _elem('id', 'outer-btn')) == 'outer-btn'
        assert _id_of(page, _elem('css selector', '#outer-btn')) == 'outer-btn'
        assert _id_of(page, _elem('xpath', "//button[@id='outer-btn']")) == 'outer-btn'
        assert _id_of(page, _elem('tag name', 'button')) == 'outer-btn'
        assert _id_of(page, _elem('text', '主文档按钮')) == 'outer-btn'
        assert _id_of(page, _elem('role', 'button:主文档按钮')) == 'outer-btn'
        # frame 内元素不在主文档命中；frame 链用例见 test_frame_chain_real.py
        assert find_element(page, _elem('css selector', '#inner-login')).count() == 0
        find_element(page, _elem('role', 'button:主文档按钮')).click()
    finally:
        page.close()


def test_events_demo_locator_methods(browser, base_url):
    page = _open(browser, base_url, '/events-demo.html')
    try:
        assert _id_of(page, _elem('id', 'fm-submit')) == 'fm-submit'
        assert _id_of(page, _elem('css selector', '#fm-submit')) == 'fm-submit'
        assert _id_of(page, _elem('xpath', "//button[@id='fm-submit']")) == 'fm-submit'
        assert _id_of(page, _elem('role', 'button:登录')) == 'fm-submit'
        assert _id_of(page, _elem('text', '删除记录')) == 'del-btn'
        assert _id_of(page, _elem('role', 'button:删除记录')) == 'del-btn'
        # elem_index：第 2 个 button（删除记录=0 / 输入代号=1）
        assert _id_of(page, _elem('tag name', 'button', 1)) == 'prompt-btn'
        assert _id_of(page, _elem('class name', 'danger')) == 'del-btn'
    finally:
        page.close()


def test_file_demo_locator_methods(browser, base_url):
    page = _open(browser, base_url, '/file-demo.html')
    try:
        assert _id_of(page, _elem('link text', '下载报告文件')) == 'dl-link'
        assert _id_of(page, _elem('partial link text', '下载报告')) == 'dl-link'
        assert _id_of(page, _elem('css selector', '#dl-link')) == 'dl-link'
        assert _id_of(page, _elem('id', 'file-single')) == 'file-single'
        assert find_element(page, _elem('css selector', '#dl-link')).get_attribute(
            'download') == 'sample-report.txt'
    finally:
        page.close()


def test_rich_demo_locator_methods(browser, base_url):
    page = _open(browser, base_url, '/rich-demo.html')
    try:
        assert _id_of(page, _elem('id', 'drag-a')) == 'drag-a'
        assert _id_of(page, _elem('css selector', '#drag-a')) == 'drag-a'
        assert _id_of(page, _elem('xpath', "//*[@id='drag-a']")) == 'drag-a'
        # class name 多命中取第 1 个（mask-zone 至少一个）
        mask = find_element(page, _elem('class name', 'mask-zone'))
        assert 'mask-zone' in (mask.get_attribute('class') or '')
        find_element(page, _elem('id', 'hover-trigger')).hover()
    finally:
        page.close()


def test_tab_demo_locator_methods(browser, base_url):
    page = _open(browser, base_url, '/tab-demo.html')
    try:
        assert _id_of(page, _elem('id', 'main-btn')) == 'main-btn'
        assert _id_of(page, _elem('text', '主 tab 按钮')) == 'main-btn'
        assert _id_of(page, _elem('role', 'button:主 tab 按钮')) == 'main-btn'
        # class name 第 1 个 .btn = target=_blank 链接
        assert _id_of(page, _elem('class name', 'btn')) == 'blank-link'
        assert _id_of(page, _elem('link text', 'target=_blank 打开目标页')) == 'blank-link'
        assert _id_of(page, _elem('partial link text', 'target=_blank')) == 'blank-link'
    finally:
        page.close()


def test_tab_target_page_loads(browser, base_url):
    page = _open(browser, base_url, '/tab-target.html')
    try:
        assert page.locator('body').inner_text().strip()
    finally:
        page.close()
