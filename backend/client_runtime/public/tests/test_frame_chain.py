"""US-SELECTOR-03 执行器 frame 链测试。

覆盖：find_element frame 链逐层进入、空链原路径行为不变、healed 路径 frame_chain 透传。
"""
from unittest.mock import MagicMock, patch

from ..tools import find_element, healed_click


def _mock_page():
    """page → frame_locator 链 → locator 的 mock 树。"""
    page = MagicMock(name='page')
    frame1 = MagicMock(name='frame1')
    frame2 = MagicMock(name='frame2')
    page.frame_locator.return_value = frame1
    frame1.frame_locator.return_value = frame2
    return page, frame1, frame2


def test_find_element_enters_frame_chain():
    page, frame1, frame2 = _mock_page()
    find_element(page, {'method': 'css selector', 'value': '#btn',
                        'frame_chain': ['iframe#main', 'iframe[name=inner]']})
    page.frame_locator.assert_called_once_with('iframe#main')
    frame1.frame_locator.assert_called_once_with('iframe[name=inner]')
    frame2.locator.assert_called_once_with('#btn')


def test_find_element_empty_chain_uses_page():
    page, _, _ = _mock_page()
    find_element(page, {'method': 'css selector', 'value': '#btn'})
    page.frame_locator.assert_not_called()
    page.locator.assert_called_once_with('#btn')


def test_find_element_role_in_frame():
    page, frame1, _ = _mock_page()
    find_element(page, {'method': 'role', 'value': 'button:登 录',
                        'frame_chain': ['iframe#main']})
    frame1.get_by_role.assert_called_once_with('button', name='登 录', exact=True)


def test_healed_click_passes_frame_chain():
    elem = {'method': 'css selector', 'value': '#btn', 'elem_index': 0,
            'frame_chain': ['iframe#main']}
    client = MagicMock()
    client.get_element.return_value = elem
    with patch('public.tools.execute_case_with_healing') as mock_exec:
        mock_exec.return_value = {'success': True}
        healed_click(MagicMock(), client, 5)
    assert mock_exec.call_args.kwargs['frame_chain'] == ['iframe#main']


def test_healed_click_default_empty_chain():
    client = MagicMock()
    client.get_element.return_value = {'method': 'css selector', 'value': '#btn'}
    with patch('public.tools.execute_case_with_healing') as mock_exec:
        mock_exec.return_value = {'success': True}
        healed_click(MagicMock(), client, 5)
    assert mock_exec.call_args.kwargs['frame_chain'] == []
