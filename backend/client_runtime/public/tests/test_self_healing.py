from unittest.mock import MagicMock, patch

from ..self_healing import (
    CONFIDENCE_THRESHOLD,
    compute_similarity,
    element_similarity,
    find_candidates,
    heal_element,
)


class TestComputeSimilarity:
    def test_exact_match(self):
        html = '<button id="login">Login</button>'
        assert compute_similarity(html, html) == 1.0

    def test_high_similarity(self):
        html1 = '<button id="login">Login</button>'
        html2 = '<button id="login-btn">Login</button>'
        sim = compute_similarity(html1, html2)
        assert sim > 0.8
        assert sim < 1.0

    def test_low_similarity(self):
        html1 = '<button id="login">Login</button>'
        html2 = '<div class="header">Header</div>'
        sim = compute_similarity(html1, html2)
        assert sim < 0.4

    def test_empty_html(self):
        assert compute_similarity('', '<button>test</button>') == 0.0
        assert compute_similarity('<button>test</button>', '') == 0.0


class TestFindCandidates:
    def test_find_by_locator(self):
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_page.locator.return_value = mock_locator

        mock_element = MagicMock()
        mock_element.evaluate.side_effect = [
            '<button id="login">Login</button>',
            'button',
            {'id': 'login'},
        ]
        mock_locator.all.return_value = [mock_element]

        result = find_candidates(mock_page, 'css selector', '#login')
        assert len(result) == 1
        assert result[0]['outer_html'] == '<button id="login">Login</button>'
        assert result[0]['tag'] == 'button'
        assert result[0]['attributes']['id'] == 'login'

    def test_no_candidates(self):
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_page.locator.return_value = mock_locator
        mock_locator.all.return_value = []

        result = find_candidates(mock_page, 'xpath', '//nonexistent')
        assert result == []

    def test_fallback_to_tag_name(self):
        """原始定位无命中时，按 tag_html 提取的标签名宽松回退"""
        mock_page = MagicMock()
        empty_locator = MagicMock()
        empty_locator.all.return_value = []
        tag_locator = MagicMock()
        el = MagicMock()
        el.evaluate.side_effect = ['<button id="new">New</button>', 'button', {'id': 'new'}]
        tag_locator.all.return_value = [el]
        # 第一次（原始 xpath）空；第二次（tag 名）命中
        mock_page.locator.side_effect = [empty_locator, tag_locator]

        result = find_candidates(mock_page, 'xpath', '//button[@id="old"]',
                                 '<button id="old">Old</button>')
        assert len(result) == 1
        assert result[0]['tag'] == 'button'
        # 确认第二次调用用的是标签名
        assert mock_page.locator.call_args_list[1].args[0] == 'button'


class TestCandidateVisibility:
    """预验收缺陷：不可见节点不得进入自愈候选（隐藏抽屉关闭按钮曾被误采回写）。"""

    @staticmethod
    def _element(html, tag, attrs, visible):
        el = MagicMock()
        el.evaluate.side_effect = [html, tag, attrs]
        el.is_visible.return_value = visible
        return el

    def test_invisible_elements_are_skipped(self):
        mock_page = MagicMock()
        locator = MagicMock()
        hidden = self._element(
            '<button class="el-drawer__close-btn" aria-label="Close this dialog"></button>',
            'button', {'class': 'el-drawer__close-btn'}, False)
        shown = self._element('<button class="btn">刷新</button>', 'button', {'class': 'btn'}, True)
        locator.all.return_value = [hidden, shown]
        mock_page.locator.return_value = locator

        result = find_candidates(mock_page, 'xpath', "//button[normalize-space(.)='刷新']")

        assert [c['outer_html'] for c in result] == ['<button class="btn">刷新</button>']

    def test_all_invisible_returns_empty(self):
        mock_page = MagicMock()
        locator = MagicMock()
        locator.all.return_value = [
            self._element('<button class="el-drawer__close-btn"></button>', 'button',
                          {'class': 'el-drawer__close-btn'}, False),
        ]
        mock_page.locator.return_value = locator

        assert find_candidates(mock_page, 'xpath', "//button[normalize-space(.)='刷新']") == []


class TestRoleCandidates:
    """role 复合值（'button:刷新'）不能当 CSS 查询——旧实现会抛非法选择器后误走宽松回退。"""

    def test_role_value_is_not_used_as_css(self):
        mock_page = MagicMock()
        role_locator = MagicMock()
        el = MagicMock()
        el.is_visible.return_value = True
        el.evaluate.side_effect = ['<button>刷新</button>', 'button', {}]
        role_locator.all.return_value = [el]
        mock_page.get_by_role.return_value = role_locator

        result = find_candidates(mock_page, 'role', 'button:刷新', '<button>刷新</button>')

        assert len(result) == 1
        mock_page.get_by_role.assert_called_once_with('button', name='刷新', exact=True)
        assert all(call.args[0] != 'button:刷新'
                   for call in mock_page.locator.call_args_list)


class TestHealElement:
    def test_heal_success(self):
        mock_page = MagicMock()
        mock_client = MagicMock()

        # patch 路径为包内全路径
        with patch('public.self_healing.find_candidates') as mock_find:
            mock_element = MagicMock()
            mock_find.return_value = [{
                'element': mock_element,
                'outer_html': '<button id="login-btn">Login</button>',
                'tag': 'button',
                'attributes': {'id': 'login-btn', 'class': 'btn-primary'},
            }]

            result = heal_element(
                mock_page,
                1,
                mock_client,
                'xpath',
                '//button',
                '<button id="login">Login</button>',
                threshold=0.6,
            )

            assert result['healed'] is True
            assert result['confidence'] > 0.8
            assert result['new_method'] == 'css selector'
            assert '#login-btn' in result['new_value']
            assert result['element_id'] == 1

    def test_heal_low_confidence(self):
        mock_page = MagicMock()
        mock_client = MagicMock()

        with patch('public.self_healing.find_candidates') as mock_find:
            mock_element = MagicMock()
            mock_find.return_value = [{
                'element': mock_element,
                'outer_html': '<div>completely different</div>',
                'tag': 'div',
                'attributes': {},
            }]

            result = heal_element(
                mock_page,
                1,
                mock_client,
                'xpath',
                '//button',
                '<button id="login">Login</button>',
                threshold=0.8,
            )

            assert result['healed'] is False
            assert result['confidence'] < 0.4
            assert '置信度' in result['message']

    def test_heal_missing_tag_html(self):
        result = heal_element(
            MagicMock(), 1, MagicMock(), 'xpath', '//button', '', threshold=0.7,
        )
        assert result['healed'] is False
        assert '缺少 HTML 快照' in result['message']

    def test_heal_no_candidates(self):
        with patch('public.self_healing.find_candidates', return_value=[]):
            result = heal_element(
                MagicMock(), 1, MagicMock(), 'xpath', '//button',
                '<button id="login">Login</button>',
            )
            assert result['healed'] is False
            assert '未找到候选元素' in result['message']


class TestElementSimilarity:
    """元素级加权相似度（P4-F3 算法升级：tag/文本权重高，id/class 权重低）。"""

    def test_same_element_id_renamed(self):
        """同一元素 id 微调（典型改版）应高相似"""
        old = '<button id="login">Login</button>'
        new = '<button id="login-btn" class="btn-primary">Login</button>'
        sim = element_similarity(old, new)
        assert sim > 0.7  # 应能自愈

    def test_completely_different(self):
        """不同元素应低相似"""
        old = '<button id="login">Login</button>'
        new = '<div class="header">Header</div>'
        sim = element_similarity(old, new)
        assert sim < 0.4

    def test_identical(self):
        html = '<button id="login">Login</button>'
        assert element_similarity(html, html) == 1.0

    def test_empty(self):
        assert element_similarity('', '<button>x</button>') == 0.0


class TestBuildLocator:
    """_build_locator 定位生成（BUG-026：动态 id 不采，语义属性优先于 class）。"""

    def test_non_dynamic_id_used(self):
        from ..self_healing import _build_locator
        method, value = _build_locator({'tag': 'button', 'attributes': {'id': 'login-btn'}})
        assert (method, value) == ('css selector', '#login-btn')

    def test_dynamic_ep_id_falls_to_placeholder(self):
        from ..self_healing import _build_locator
        method, value = _build_locator({'tag': 'input', 'attributes': {
            'id': 'el-id-7507-3', 'placeholder': '请输入用户名', 'class': 'el-input__inner'}})
        assert (method, value) == ('css selector', 'input[placeholder="请输入用户名"]')

    def test_dynamic_id_password_falls_to_type(self):
        from ..self_healing import _build_locator
        method, value = _build_locator({'tag': 'input', 'attributes': {
            'id': 'el-id-7507-4', 'type': 'password'}})
        assert (method, value) == ('css selector', 'input[type="password"]')

    def test_dynamic_id_no_semantics_falls_to_class_xpath(self):
        from ..self_healing import _build_locator
        method, value = _build_locator({'tag': 'button', 'attributes': {
            'id': 'el-id-1-2', 'class': 'el-button el-button--primary'}})
        assert method == 'xpath'
        assert '@class=' in value

    def test_name_attr_with_tag_prefix(self):
        from ..self_healing import _build_locator
        method, value = _build_locator({'tag': 'input', 'attributes': {'name': 'username'}})
        assert (method, value) == ('css selector', 'input[name="username"]')
