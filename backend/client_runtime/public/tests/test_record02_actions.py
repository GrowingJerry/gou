"""US-RECORD-02 回放端富交互动作测试。

覆盖：scroll_region（hover+wheel+等待+记录）、drag_element（drag_to+记录）、
wait_loading_masks（无遮罩秒过/超时收口）。
"""
from unittest.mock import MagicMock, patch

import pytest

from .. import tools
from ..tools import drag_element, scroll_region, wait_loading_masks


def teardown_function():
    tools._ACTIVE_REPORTER = None
    tools._ACTIVE_SHOTTER = None


def test_scroll_region_hovers_wheels_waits_and_logs():
    page = MagicMock(name='page')
    loc = MagicMock(name='loc')
    reporter = MagicMock(name='reporter')
    tools._ACTIVE_REPORTER = reporter
    with patch('public.tools.find_element', return_value=loc):
        out = scroll_region(page, {'method': 'css selector', 'value': '#vlist'}, 720)
    assert out is True
    loc.hover.assert_called_once()
    page.mouse.wheel.assert_called_once_with(0, 720)
    page.wait_for_timeout.assert_called_once_with(800)
    args = reporter.add_step.call_args[0]
    assert args[0] == 'scroll' and '720' in args[2]


def test_drag_element_drag_to_and_logs():
    page = MagicMock(name='page')
    page.evaluate.side_effect = [0, 1]  # dragstart 计数：0 → 1（已发起）
    src, tgt = MagicMock(name='src'), MagicMock(name='tgt')
    reporter = MagicMock(name='reporter')
    tools._ACTIVE_REPORTER = reporter
    with patch('public.tools.find_element', side_effect=[src, tgt]):
        out = drag_element(page,
                           {'method': 'css selector', 'value': '#a'},
                           {'method': 'css selector', 'value': '#b'})
    assert out is True
    src.drag_to.assert_called_once_with(tgt)
    assert reporter.add_step.call_args[0][0] == 'drag'


def test_wait_loading_masks_no_mask_returns_immediately():
    """无遮罩：wait_for(hidden) 立即返回，不阻塞点击"""
    page = MagicMock(name='page')
    wait_loading_masks(page)
    page.locator.assert_called_once_with(tools.LOADING_MASK_SELECTOR)
    page.locator.return_value.first.wait_for.assert_called_once()
    assert page.locator.return_value.first.wait_for.call_args.kwargs['state'] == 'hidden'


def test_wait_loading_masks_timeout_raises():
    """遮罩超时未消失 → RuntimeError 按点击失败收口（边界 6）"""
    page = MagicMock(name='page')
    page.locator.return_value.first.wait_for.side_effect = Exception('Timeout 10000ms exceeded')
    with pytest.raises(RuntimeError, match='遮罩等待超时'):
        wait_loading_masks(page)


def test_click_goes_through_mask_wait():
    """click 经 _LoggingLocator：先遮罩等待再执行（BR-5 单点）"""
    loc = MagicMock(name='loc')
    reporter = MagicMock(name='reporter')
    ll = tools._LoggingLocator(loc, label='css=#btn', reporter=reporter)
    with patch('public.tools.wait_loading_masks') as mock_wait:
        ll.click()
    mock_wait.assert_called_once_with(loc.page)
    loc.click.assert_called_once()
    assert reporter.add_step.call_args[0][0] == 'click'
