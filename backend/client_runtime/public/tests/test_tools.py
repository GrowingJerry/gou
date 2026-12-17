from pathlib import Path
from unittest.mock import patch

from ..tools import PlatformClient, find_element, get_config, load_config


def test_load_config():
    """加载骨架自带的占位 client_config.json"""
    cfg = load_config()
    assert isinstance(cfg, dict)
    assert 'server' in cfg  # 占位文件含完整键
    assert 'token' in cfg


def test_get_config_cli_priority():
    """CLI 参数覆盖 JSON 配置"""
    with patch('sys.argv', ['tools.py', '--server', 'http://cli.com', '--token', 'cli-token']):
        cfg = get_config()
        assert cfg['server'] == 'http://cli.com'
        assert cfg['token'] == 'cli-token'


def test_platform_client_get_element():
    """PlatformClient.get_element 走 /client/elements/ 接口并解析 data"""
    client = PlatformClient('http://test.com', 'fake-token')
    with patch('requests.get') as mock_get:
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {
            'code': 0, 'data': {'method': 'xpath', 'value': '//button'},
        }
        result = client.get_element(1)
        assert result['method'] == 'xpath'
        # 校验 Token 头被携带
        assert mock_get.call_args.kwargs['headers'] == {'X-Client-Token': 'fake-token'}


def test_find_element():
    """find_element 把定位符字典映射为可操作的 Playwright Locator（真实浏览器页面验证；
    页面内联不依赖外网——example.com 改版去掉 h1 后原外网用例不稳定）"""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto('data:text/html,<html><body><h1>Example Domain</h1></body></html>')
        # css selector 定位 h1
        loc = find_element(page, {'method': 'css selector', 'value': 'h1', 'elem_index': 0})
        assert loc.inner_text() == 'Example Domain'
        # xpath 定位同一元素
        loc2 = find_element(page, {'method': 'xpath', 'value': '//h1', 'elem_index': 0})
        assert loc2.inner_text() == 'Example Domain'
        # 未知定位方式报错
        try:
            find_element(page, {'method': 'unknown', 'value': 'x'})
            assert False, '未知定位方式应抛 ValueError'
        except ValueError:
            pass
        browser.close()


def test_find_element_text():
    """method='text'：容器内文本定位 + 容器内序号（US-SELECTOR-01，真实页面验证）"""
    from playwright.sync_api import sync_playwright

    html = '''<div class="el-select-dropdown"><ul>
      <li class="el-select__item"><span>开发</span></li>
      <li class="el-select__item"><span>全部</span></li>
      <li class="el-select__item second"><span>全部</span></li>
    </ul></div>'''
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)
        # 容器内序号消解：两个「全部」最内层命中 span1(0)/span2(1)，取第二个选项
        loc = find_element(page, {
            'method': 'text', 'value': '全部', 'elem_index': 1,
            'container': '.el-select-dropdown',
        })
        assert 'second' in (loc.evaluate('e => e.parentElement.className') or '')
        # 无 container：全页面搜索
        loc2 = find_element(page, {'method': 'text', 'value': '开发', 'elem_index': 0})
        assert loc2.inner_text() == '开发'
        browser.close()


def test_find_element_role():
    """method='role'：复合值 角色:名称 按首冒号切分 + exact 匹配（US-SELECTOR-02，真实页面验证）"""
    from playwright.sync_api import sync_playwright

    html = '''<div>
      <button>保存草稿</button>
      <button>保存</button>
      <button>保存</button>
    </div>'''
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)
        # exact=True：'保存' 不误命中 '保存草稿'
        loc = find_element(page, {'method': 'role', 'value': 'button:保存草稿', 'elem_index': 0})
        assert loc.inner_text() == '保存草稿'
        # 同名序号：第二个「保存」
        loc2 = find_element(page, {'method': 'role', 'value': 'button:保存', 'elem_index': 1})
        assert loc2.inner_text() == '保存'
        # 名称含冒号：按首冒号切分
        page.set_content('<button>提示:注意</button>')
        loc3 = find_element(page, {'method': 'role', 'value': 'button:提示:注意', 'elem_index': 0})
        assert loc3.inner_text() == '提示:注意'
        browser.close()
