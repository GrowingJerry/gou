"""US-ENV-01 执行端 HTTPS 放行测试（create_page 透传 / CLI 解析）。"""
from unittest.mock import MagicMock, patch

from ..tools import create_page, get_config


def test_create_page_passes_ignore_https_errors():
    browser = MagicMock(name='browser')
    create_page(browser, ignore_https_errors=True)
    kwargs = browser.new_context.call_args.kwargs
    assert kwargs['ignore_https_errors'] is True
    assert kwargs['viewport'] == {'width': 1920, 'height': 1080}


def test_create_page_default_false():
    browser = MagicMock(name='browser')
    create_page(browser)
    assert browser.new_context.call_args.kwargs['ignore_https_errors'] is False


def test_cli_flag_parsed():
    with patch('sys.argv', ['tools.py', '--server', 'http://x.com', '--token', 't',
                            '--ignore-https-errors']):
        cfg = get_config()
        assert cfg['ignore_https_errors'] is True


def test_cli_flag_default_false():
    with patch('sys.argv', ['tools.py', '--server', 'http://x.com', '--token', 't']):
        cfg = get_config()
        assert cfg['ignore_https_errors'] is False
