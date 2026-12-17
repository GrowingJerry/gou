"""US-RECORD-02/04 补族：healed_contextmenu / healed_dblclick / healed_hover（#110）测试。

覆盖：动作透传（contextmenu→right click / dblclick→dblclick / hover→hover）+ 失败收口。
"""
from unittest.mock import MagicMock, patch

import pytest

from ..tools import healed_contextmenu, healed_dblclick, healed_hover


def _mk_client():
    client = MagicMock()
    client.get_element.return_value = {
        'method': 'css selector', 'value': '#btn', 'elem_index': 0, 'frame_chain': [],
    }
    return client


def test_healed_contextmenu_right_clicks():
    with patch('public.tools.execute_case_with_healing') as mock_exec:
        mock_exec.return_value = {'success': True}
        healed_contextmenu(MagicMock(), _mk_client(), 5)
    assert mock_exec.call_args.kwargs['action'] == 'contextmenu'


def test_healed_dblclick_dblclicks():
    with patch('public.tools.execute_case_with_healing') as mock_exec:
        mock_exec.return_value = {'success': True}
        healed_dblclick(MagicMock(), _mk_client(), 5)
    assert mock_exec.call_args.kwargs['action'] == 'dblclick'


def test_healed_new_actions_fail_raises():
    """自愈未成功 → RuntimeError（与 healed_click 同口径收口）"""
    with patch('public.tools.execute_case_with_healing') as mock_exec:
        mock_exec.return_value = {'success': False, 'error': '自愈失败'}
        with pytest.raises(RuntimeError, match='右键失败'):
            healed_contextmenu(MagicMock(), _mk_client(), 5)
        with pytest.raises(RuntimeError, match='双击失败'):
            healed_dblclick(MagicMock(), _mk_client(), 5)


def test_healed_hover_hovers():
    """#110：元素库悬停走 healed_hover（动作 hover 透传）"""
    with patch('public.tools.execute_case_with_healing') as mock_exec:
        mock_exec.return_value = {'success': True}
        healed_hover(MagicMock(), _mk_client(), 5)
    assert mock_exec.call_args.kwargs['action'] == 'hover'
    with patch('public.tools.execute_case_with_healing') as mock_exec:
        mock_exec.return_value = {'success': False, 'error': '自愈失败'}
        with pytest.raises(RuntimeError, match='悬停失败'):
            healed_hover(MagicMock(), _mk_client(), 5)
