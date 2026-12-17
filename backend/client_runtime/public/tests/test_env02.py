"""US-ENV-02 回放视口执行端测试（create_page 注入 / CLI --viewport 解析）。

契约：viewport None → 默认 1920x1080（现状零回归）；有值按下发注入。
非法格式（无法解析/非正数）→ 警告并回退 None，不阻断执行。
"""
from unittest.mock import MagicMock, patch

from ..tools import _parse_viewport, create_page, get_config


def test_create_page_uses_given_viewport():
    browser = MagicMock(name='browser')
    create_page(browser, viewport={'width': 1280, 'height': 720})
    assert browser.new_context.call_args.kwargs['viewport'] == {'width': 1280, 'height': 720}


def test_create_page_none_viewport_keeps_default():
    """零回归：viewport=None → 1920x1080（执行端现状）"""
    browser = MagicMock(name='browser')
    create_page(browser)
    assert browser.new_context.call_args.kwargs['viewport'] == {'width': 1920, 'height': 1080}


def test_cli_viewport_parsed():
    with patch('sys.argv', ['tools.py', '--server', 'http://x.com', '--token', 't',
                            '--viewport', '1280x720']):
        cfg = get_config()
        assert cfg['viewport'] == {'width': 1280, 'height': 720}


def test_cli_viewport_default_none():
    """零回归：未下发 --viewport → None（create_page 回退默认）"""
    with patch('sys.argv', ['tools.py', '--server', 'http://x.com', '--token', 't']):
        cfg = get_config()
        assert cfg['viewport'] is None


def test_cli_viewport_invalid_falls_back():
    with patch('sys.argv', ['tools.py', '--server', 'http://x.com', '--token', 't',
                            '--viewport', 'abc']):
        cfg = get_config()
        assert cfg['viewport'] is None


def test_parse_viewport_dict_form():
    """client_config.json dict 形态同样接受；宽高强转 int"""
    assert _parse_viewport({'width': '1280', 'height': 720}) == {'width': 1280, 'height': 720}


def test_parse_viewport_rejects_non_positive_and_malformed():
    assert _parse_viewport('0x720') is None
    assert _parse_viewport('1280x-1') is None
    assert _parse_viewport('1280') is None  # 缺高
    assert _parse_viewport({'width': 1280}) is None  # 缺键
    assert _parse_viewport(None) is None
