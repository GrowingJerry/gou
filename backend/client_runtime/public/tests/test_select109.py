"""#109 原生 select 全链路：选择语义 / 存量兼容 / healed 通路。"""
from unittest.mock import MagicMock, patch

import pytest

from ..tools import (
    SELECT_LABEL_PROBE_TIMEOUT_MS, execute_case_with_healing, fill_or_select,
    healed_select_option, select_option_smart,
)


def _locator(duplicate=False, tag='SELECT'):
    loc = MagicMock()

    def evaluate(script, *args):
        if 'tagName' in script:
            return tag
        return duplicate

    loc.evaluate.side_effect = evaluate
    return loc


def test_select_option_label_unique_prefers_label():
    loc = _locator(duplicate=False)

    select_option_smart(loc, '北京', 'bj')

    loc.select_option.assert_called_once_with(
        label='北京', timeout=SELECT_LABEL_PROBE_TIMEOUT_MS)


def test_select_option_duplicate_label_uses_option_value():
    """label 重名时 value 消解（label 相同 value 不同 → 选对目标）"""
    loc = _locator(duplicate=True)

    select_option_smart(loc, '同名', 'b')

    loc.select_option.assert_called_once_with(value='b')


def test_select_option_label_miss_falls_back_to_value():
    """存量 input 步骤：label 失配后以原值（option value）兜底"""
    loc = _locator(duplicate=False)

    def select_option(**kwargs):
        if 'label' in kwargs:
            raise Exception('no option with this label')

    loc.select_option.side_effect = select_option

    select_option_smart(loc, '旧值', 'old-value')

    assert loc.select_option.call_args_list[-1].kwargs == {'value': 'old-value'}


def test_select_option_label_miss_without_value_uses_label_as_value():
    """#109 存量 input：无 option_value 时 label 失配 → 以原值按 value 选"""
    loc = _locator(duplicate=False)

    def select_option(**kwargs):
        if 'label' in kwargs:
            raise Exception('no option with this label')

    loc.select_option.side_effect = select_option

    select_option_smart(loc, 'sh', None)

    assert loc.select_option.call_args_list[-1].kwargs == {'value': 'sh'}


def test_select_option_without_label_or_value_raises():
    loc = _locator(duplicate=False)

    with pytest.raises(ValueError):
        select_option_smart(loc, '', None)


def test_fill_or_select_switches_on_select():
    loc = _locator(tag='SELECT', duplicate=False)

    fill_or_select(loc, '北京')

    loc.fill.assert_not_called()
    loc.select_option.assert_called_once_with(
        label='北京', timeout=SELECT_LABEL_PROBE_TIMEOUT_MS)


def test_fill_or_select_keeps_fill_for_input():
    loc = _locator(tag='INPUT')

    fill_or_select(loc, 'alice', timeout_ms=5000)

    loc.fill.assert_called_once_with('alice', timeout=5000)
    loc.select_option.assert_not_called()


def test_healing_fill_on_select_uses_select_semantics():
    """#109 本地 healed 通路：fill 动作遇 SELECT 不落 fill()"""
    loc = _locator(tag='SELECT', duplicate=False)
    with patch('public.tools.find_element', return_value=loc):
        result = execute_case_with_healing(
            MagicMock(), None, MagicMock(), 1, 'css selector', '#city',
            action='fill', input_text='北京')

    assert result == {'success': True}
    loc.fill.assert_not_called()
    loc.select_option.assert_called_once_with(
        label='北京', timeout=SELECT_LABEL_PROBE_TIMEOUT_MS)


def test_healed_retry_selects_after_self_heal():
    """#109 红线：定位失败→自愈写回→重试仍是 select 语义，不落 click"""
    page = MagicMock()
    client = MagicMock()
    client.get_element.return_value = {
        'method': 'css selector', 'value': '#city', 'elem_index': 0,
        'frame_chain': [], 'tag_html': '<select id="city">',
    }
    loc = _locator(tag='SELECT', duplicate=False)
    healed = {
        'healed': True, 'new_method': 'css selector', 'new_value': '#city2',
        'confidence': 0.9, 'candidate_html': '<select id="city2">',
    }
    with patch('public.tools.find_element', side_effect=[Exception('not found'), loc]), \
            patch('public.tools.heal_element', return_value=healed):
        result = execute_case_with_healing(
            page, None, client, 3, 'css selector', '#city',
            action='select_option', input_text='北京', option_value='bj')

    assert result.get('success') is True and result.get('healed') is True
    client.self_heal.assert_called_once()
    loc.click.assert_not_called()
    loc.select_option.assert_called_once_with(
        label='北京', timeout=SELECT_LABEL_PROBE_TIMEOUT_MS)


def test_healed_select_option_forwards_action_and_values():
    client = MagicMock()
    client.get_element.return_value = {
        'method': 'css selector', 'value': '#city', 'elem_index': 0, 'frame_chain': [],
    }
    with patch('public.tools.execute_case_with_healing') as mock_exec:
        mock_exec.return_value = {'success': True}
        healed_select_option(MagicMock(), client, 7, '北京', option_value='bj')

    kwargs = mock_exec.call_args.kwargs
    assert kwargs['action'] == 'select_option'
    assert kwargs['input_text'] == '北京'
    assert kwargs['option_value'] == 'bj'
