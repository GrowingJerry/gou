"""#42：自愈回写随行上报命中节点 outerHTML（Element.tag_html 基准快照代际延续）。

PlatformClient.self_heal 带 tag_html → 请求体含 tag_html（空串/缺省不带，向后兼容）；
execute_case_with_healing 自愈成功分支 → self_heal 调用透传 heal_element 命中节点的
candidate_html 快照。
"""
from unittest.mock import MagicMock, patch

from ..tools import PlatformClient, execute_case_with_healing


class TestSelfHealTagHtmlPayload:
    """PlatformClient.self_heal：tag_html 进请求体。"""

    def test_posts_tag_html_when_given(self):
        client = PlatformClient('http://test.com', 'fake-token')
        with patch('requests.post') as mock_post:
            client.self_heal(1, 'css selector', '#new', 0.9, run_id=9,
                             tag_html='<button id="new">登录</button>')
            assert mock_post.call_args.args[0] == \
                'http://test.com/api/v1/ui/client/elements/1/self-heal/'
            payload = mock_post.call_args.kwargs['json']
            assert payload['tag_html'] == '<button id="new">登录</button>'
            assert payload['method'] == 'css selector'
            assert payload['value'] == '#new'
            assert payload['confidence'] == 0.9
            assert payload['run_id'] == 9

    def test_omits_tag_html_when_empty(self):
        """空串/缺省 → payload 不带 tag_html 键（后端按不更新处理，旧客户端兼容）"""
        client = PlatformClient('http://test.com', 'fake-token')
        with patch('requests.post') as mock_post:
            client.self_heal(1, 'css selector', '#new', 0.9)
            assert 'tag_html' not in mock_post.call_args.kwargs['json']


class TestExecuteCaseHealingTagHtml:
    """execute_case_with_healing 自愈成功分支：命中节点快照随回写上报。"""

    @staticmethod
    def _healing_page():
        """首次定位失败、自愈重试成功的页面 mock（nth 自链对齐 find_element 行为）"""
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator
        mock_page.locator.return_value = mock_locator
        mock_locator.click.side_effect = [Exception('Element not found'), None]
        return mock_page

    def test_self_heal_called_with_candidate_html(self):
        mock_page = self._healing_page()
        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'tag_html': '<button id="login">Login</button>'}

        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': True, 'confidence': 0.85,
                'new_method': 'css selector', 'new_value': '#login-btn',
                'element_id': 1,
                'candidate_html': '<button id="login-btn" class="primary">Login</button>',
            }
            result = execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'xpath', '//button[@id="login"]', run_id=9)

        assert result['success'] is True
        kwargs = mock_client.self_heal.call_args.kwargs
        assert kwargs['tag_html'] == '<button id="login-btn" class="primary">Login</button>'

    def test_missing_candidate_html_sends_empty_tag(self):
        """heal_element 旧返回结构（无 candidate_html 键）→ 空串兜底，回写流程不受影响"""
        mock_page = self._healing_page()
        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'tag_html': '<button id="login">Login</button>'}

        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': True, 'confidence': 0.85,
                'new_method': 'css selector', 'new_value': '#login-btn',
                'element_id': 1,
            }
            result = execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'xpath', '//button[@id="login"]', run_id=9)

        assert result['success'] is True
        assert mock_client.self_heal.call_args.kwargs['tag_html'] == ''
