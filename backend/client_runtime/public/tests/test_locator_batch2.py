"""批二定位三件套：#104 行双锚 / #107 动态文本 / #106 iframe 自愈。"""
from unittest.mock import MagicMock, patch

from .. import self_healing as sh
from ..tools import execute_case_with_healing


def _candidate(**overrides):
    candidate = {
        'element': MagicMock(),
        'outer_html': '<button class="btn">编辑</button>',
        'tag': 'button',
        'attributes': {'class': 'btn'},
        'frame': None,
    }
    candidate.update(overrides)
    return candidate


class TestDynamicTextSimilarity:
    def test_count_change_still_similar(self):
        old = '<span>共 10 条</span>'
        new = '<span>共 12 条</span>'
        assert sh.element_similarity(old, new) >= 0.7

    def test_datetime_change_still_similar(self):
        old = '<div>2026-10-21 15:30 更新</div>'
        new = '<div>2026-10-22 09:05 更新</div>'
        assert sh.element_similarity(old, new) >= 0.7

    def test_static_text_unchanged(self):
        html = '<div class="title">用户列表</div>'
        assert sh.element_similarity(html, html) == 1.0

    def test_normalization_only_replaces_digits(self):
        assert sh._normalize_dynamic_text('共 10 条，85%') == '共 # 条，#%'


class TestRowScopeLocator:
    def test_row_candidate_builds_double_anchor(self):
        element = MagicMock()
        element.evaluate.return_value = {
            'text': '用户A', 'row_tag': 'tr', 'row_role': '',
            'el_tag': 'button', 'el_text': '编辑',
        }
        method, value = sh._build_locator(_candidate(element=element))
        assert method == 'xpath'
        assert value == (
            "//tr[contains(., '用户A')]//button[normalize-space(.)='编辑']")

    def test_role_row_uses_role_predicate(self):
        element = MagicMock()
        element.evaluate.return_value = {
            'text': '用户A', 'row_tag': 'div', 'row_role': 'row',
            'el_tag': 'button', 'el_text': '删除',
        }
        _, value = sh._build_locator(_candidate(element=element))
        assert value == (
            "//*[@role='row'][contains(., '用户A')]"
            "//button[normalize-space(.)='删除']")

    def test_no_unique_row_text_falls_back(self):
        element = MagicMock()
        element.evaluate.return_value = None
        method, value = sh._build_locator(_candidate(element=element))
        assert (method, value) == ('css selector', '.btn')

    def test_aria_label_uses_attribute_predicate(self):
        """#104 修正：元素自身无文本时用 aria-label 谓语，不能拼 normalize-space 死锚"""
        element = MagicMock()
        element.evaluate.return_value = {
            'text': '订单A', 'row_tag': 'tr', 'row_role': '',
            'el_tag': 'button', 'el_text': '', 'el_aria': '删除', 'el_title': '',
        }
        _, value = sh._build_locator(_candidate(element=element, tag='button'))
        assert value == "//tr[contains(., '订单A')]//button[@aria-label='删除']"
        assert 'normalize-space' not in value

    def test_title_fallback_when_no_text_no_aria(self):
        element = MagicMock()
        element.evaluate.return_value = {
            'text': '订单A', 'row_tag': 'tr', 'row_role': '',
            'el_tag': 'button', 'el_text': '', 'el_aria': '', 'el_title': '删除订单',
        }
        _, value = sh._build_locator(_candidate(element=element, tag='button'))
        assert value == "//tr[contains(., '订单A')]//button[@title='删除订单']"


class TestFrameCandidates:
    def test_search_frames_when_main_empty(self):
        page = MagicMock()
        main = MagicMock(name='main-frame')
        frame = MagicMock(name='child-frame')
        page.main_frame = main
        page.frames = [main, frame]
        page.locator.return_value.all.return_value = []

        element = MagicMock()
        element.evaluate.side_effect = [
            '<button id="new">New</button>', 'button', {'id': 'new'},
        ]
        frame.locator.return_value.all.return_value = [element]

        result = sh.find_candidates(
            page, 'xpath', '//button[@id="old"]', '<button id="old">Old</button>')

        assert len(result) == 1
        assert result[0]['frame'] is frame

    def test_main_hit_skips_frames(self):
        page = MagicMock()
        main = MagicMock(name='main-frame')
        page.main_frame = main
        page.frames = [main]
        element = MagicMock()
        element.evaluate.side_effect = [
            '<button id="hit">Hit</button>', 'button', {'id': 'hit'},
        ]
        page.locator.return_value.all.return_value = [element]

        result = sh.find_candidates(page, 'css selector', '#hit')

        assert len(result) == 1
        assert result[0]['frame'] is None

    def test_frame_chain_built_from_frame_element(self):
        main = MagicMock(name='main-frame')
        frame = MagicMock(name='child-frame')
        frame.page.main_frame = main
        frame.parent_frame = main
        frame.frame_element.return_value.evaluate.return_value = '#editor'

        assert sh._frame_chain_for(frame) == ['#editor']


class TestHealedFrameRetry:
    def test_retry_uses_healed_frame_chain(self):
        page = MagicMock()
        loc = MagicMock()
        client = MagicMock()
        client.get_element.return_value = {
            'method': 'css selector', 'value': '#old', 'elem_index': 0,
            'frame_chain': [], 'tag_html': '<button id="old">Old</button>',
        }
        healed = {
            'healed': True, 'confidence': 0.9,
            'new_method': 'css selector', 'new_value': '#new',
            'frame_chain': ['#editor'],
        }
        with patch('public.tools.find_element', side_effect=[Exception('miss'), loc]) as mock_find, \
                patch('public.tools.heal_element', return_value=healed):
            result = execute_case_with_healing(
                page, None, client, 7, 'css selector', '#old')

        assert result['success'] is True and result['healed'] is True
        # 第二次定位（自愈重试）必须带候选 frame 链
        assert mock_find.call_args_list[1].args[1]['frame_chain'] == ['#editor']
        loc.click.assert_called_once()
