"""US-RECORD-01 回放端 tab 切换测试（switch_tab 助手）。"""
from unittest.mock import MagicMock

import pytest

from .. import tools
from ..tools import switch_tab


def _mock_page(pages):
    page = MagicMock(name='page')
    page.context.pages = pages
    return page


def teardown_function():
    tools._CURRENT_PAGE = None  # 模块态复位


def test_switch_tab_normal():
    """tab_2 → context.pages[1] + bring_to_front + _CURRENT_PAGE 更新"""
    p1, p2 = MagicMock(name='tab_1'), MagicMock(name='tab_2')
    page = _mock_page([p1, p2])
    target = switch_tab(page, 'tab_2')
    assert target is p2
    p2.bring_to_front.assert_called_once()
    assert tools._CURRENT_PAGE is p2


def test_switch_tab_invalid_id():
    """非法标识 → RuntimeError（BR-8 定位失败口径）"""
    page = _mock_page([MagicMock()])
    with pytest.raises(RuntimeError, match='非法 tab 标识'):
        switch_tab(page, 'banana')


def test_switch_tab_missing_tab_created_on_demand():
    """目标 tab 不存在 → 等待窗口后按需新建（录制时手动 Ctrl+T 的 tab 回放无创建动作）"""
    p1 = MagicMock(name='tab_1')
    new_page = MagicMock(name='created')
    page = _mock_page([p1])

    def _grow():
        page.context.pages = [p1, new_page]

    page.context.new_page.side_effect = _grow  # 模拟：创建后 pages 增至 2
    target = switch_tab(page, 'tab_2', timeout_ms=100)
    assert target is new_page
    page.context.new_page.assert_called_once()


def test_switch_tab_tab1_is_first_page():
    p1 = MagicMock(name='tab_1')
    page = _mock_page([p1, MagicMock(name='tab_2')])
    assert switch_tab(page, 'tab_1') is p1
