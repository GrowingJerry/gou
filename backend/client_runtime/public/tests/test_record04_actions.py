"""US-RECORD-04 回放端事件面测试。

覆盖：install_dialog_expectations handler（accept 带值/dismiss/文案漂移警告/未预期）、
assert_dialogs_consumed 未消费报错、press_key 记录、create_page webdriver init 断言。
"""
from unittest.mock import MagicMock, patch

import pytest

from .. import tools
from ..tools import (
    assert_dialogs_consumed, create_page, install_dialog_expectations, press_key,
)


def teardown_function():
    tools._ACTIVE_REPORTER = None


def _mk_page_with_handler():
    """装期望队列并捕获注册的 dialog handler 供直接调用。"""
    page = MagicMock(name='page')
    captured = {}
    page.on.side_effect = lambda evt, cb: captured.setdefault(evt, cb)
    return page, captured


def test_install_handler_accepts_with_prompt_text():
    page, captured = _mk_page_with_handler()
    install_dialog_expectations(page, [
        {'type': 'prompt', 'message': '输入代号', 'action': 'accept', 'prompt_text': '007'},
    ])
    dialog = MagicMock()
    dialog.type, dialog.message = 'prompt', '输入代号'
    captured['dialog'](dialog)
    dialog.accept.assert_called_once_with('007')


def test_install_handler_dismiss_choice():
    page, captured = _mk_page_with_handler()
    install_dialog_expectations(page, [
        {'type': 'confirm', 'message': '确定删除吗？', 'action': 'dismiss', 'prompt_text': ''},
    ])
    dialog = MagicMock()
    dialog.type, dialog.message = 'confirm', '确定删除吗？'
    captured['dialog'](dialog)
    dialog.dismiss.assert_called_once()


def test_message_drift_only_warns():
    """文案不一致仍按录制选择处理（边界 3，仅警告不硬失败）"""
    page, captured = _mk_page_with_handler()
    install_dialog_expectations(page, [
        {'type': 'confirm', 'message': '旧文案', 'action': 'accept', 'prompt_text': ''},
    ])
    dialog = MagicMock()
    dialog.type, dialog.message = 'confirm', '新文案'
    captured['dialog'](dialog)  # 不抛异常
    dialog.accept.assert_called_once()


def test_unexpected_dialog_dismissed():
    page, captured = _mk_page_with_handler()
    install_dialog_expectations(page, [])
    dialog = MagicMock()
    dialog.type, dialog.message = 'alert', '意外'
    captured['dialog'](dialog)
    dialog.dismiss.assert_called_once()


def test_assert_consumed_raises_on_leftover():
    """应有对话框未弹出 → 步骤失败（边界 2）"""
    page = MagicMock(name='page')
    page._dialog_expect_queue = [{'type': 'confirm', 'message': 'x'}]
    with pytest.raises(RuntimeError, match='应有对话框未弹出'):
        assert_dialogs_consumed(page)


def test_assert_consumed_passes_when_empty():
    page = MagicMock(name='page')
    page._dialog_expect_queue = []
    assert assert_dialogs_consumed(page) is True


def test_press_key_records():
    page = MagicMock(name='page')
    tools._ACTIVE_REPORTER = MagicMock()
    assert press_key(page, 'Enter', '焦点 css=#fm-pass') is True
    page.keyboard.press.assert_called_once_with('Enter')
    assert tools._ACTIVE_REPORTER.add_step.call_args[0][0] == 'key_press'


def test_press_key_focus_none_blurs_first():
    """focus=None（录制时焦点在 body）：先 blur 再按——复现空按不提交（会话 172）"""
    page = MagicMock(name='page')
    tools._ACTIVE_REPORTER = MagicMock()
    assert press_key(page, 'Enter', 'Enter', focus=None) is True
    page.evaluate.assert_any_call('document.activeElement && document.activeElement.blur()')
    page.keyboard.press.assert_called_once_with('Enter')


def test_press_key_focus_dict_presses_on_element():
    """focus=dict（录制时焦点在表单控件）：原始 locator 焦点+按键一步（不走报告代理）"""
    page = MagicMock(name='page')
    tools._ACTIVE_REPORTER = MagicMock()
    focus = {'method': 'css selector', 'value': '#fm-pass', 'elem_index': 0}
    assert press_key(page, 'Tab', '焦点 css selector=#fm-pass', focus=focus) is True
    page.locator.assert_called_once_with('#fm-pass')
    page.locator.return_value.nth.return_value.press.assert_called_once_with('Tab')
    page.keyboard.press.assert_not_called()


def test_press_key_press_count_loops():
    """#108：连按计数（ArrowDown ×3）按次数循环；报告带次数"""
    page = MagicMock(name='page')
    tools._ACTIVE_REPORTER = MagicMock()
    assert press_key(page, 'ArrowDown', 'ArrowDown', press_count=3) is True
    assert page.keyboard.press.call_count == 3
    page.keyboard.press.assert_called_with('ArrowDown')
    assert '×3' in tools._ACTIVE_REPORTER.add_step.call_args[0][2]


def test_press_key_enter_ignores_press_count():
    """Enter 的提交等待语义不重复执行（连按 Enter 仍单次）"""
    page = MagicMock(name='page')
    tools._ACTIVE_REPORTER = MagicMock()
    assert press_key(page, 'Enter', 'Enter', press_count=3) is True
    page.keyboard.press.assert_called_once_with('Enter')


def test_create_page_injects_webdriver_override():
    browser = MagicMock(name='browser')
    create_page(browser)
    script = browser.new_context.return_value.add_init_script.call_args[0][0]
    assert 'webdriver' in script and 'undefined' in script
