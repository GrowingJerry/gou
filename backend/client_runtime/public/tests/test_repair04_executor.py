"""US-REPAIR-04 客户端：定位候选按历史成功率权重排序。

覆盖：fallback 成功标注带候选 value（超 80 字符截断追加 …）、find_element 候选按
weight 降序稳定重排（缺 weight 字段顺序不变零回归）、heal_element weights 加权重排
（高 weight 低相似反超；weights=None 行为不变）、execute_case_with_healing 复用同一次
get_element 返回提取 locator_stats 透传 weights（不新增请求，取不到 → None）。
"""
from unittest.mock import MagicMock, patch

import pytest

from ..tools import (
    PlatformClient, _FallbackLocator, _LoggingLocator, _set_active_reporter,
    _set_active_shotter, execute_case_with_healing, find_element,
)
from ..self_healing import heal_element


@pytest.fixture(autouse=True)
def reset_reporter():
    _set_active_reporter(None)
    _set_active_shotter(None)
    yield
    _set_active_reporter(None)
    _set_active_shotter(None)


def _probe(count=0):
    probe = MagicMock(name='probe')
    probe.count.return_value = count
    return probe


def _mock_page(locator_map):
    page = MagicMock(name='page')
    default = MagicMock(name='default_probe')
    page.locator.side_effect = lambda selector, *a, **kw: locator_map.get(selector, default)
    return page


def _failing(err):
    def _run(*args, **kwargs):
        raise err
    return _run


def _fallback_hit_page(candidate_value, candidate_method='css selector'):
    """主定位失败 + 单候选唯一命中的 page/loc 组装，返回 (loc, reporter)。"""
    page_map = {}
    primary_probe = _probe(1)
    page_map['#primary'] = primary_probe
    primary = primary_probe.nth.return_value
    primary.click.side_effect = _failing(TimeoutError('primary boom'))
    primary.evaluate.return_value = False  # 非提交控件，走普通动作路径
    page_map[candidate_value] = _probe(1)
    page = _mock_page(page_map)
    reporter = MagicMock()
    _set_active_reporter(reporter)
    loc = find_element(page, {
        'method': 'css selector', 'value': '#primary',
        'locators': [{'method': candidate_method, 'value': candidate_value}],
    })
    return loc, reporter


class TestFallbackAnnotationValue:
    """fallback 成功标注带候选 value（服务端按 method=value 精确键聚合统计）。"""

    def test_annotation_includes_value(self):
        loc, reporter = _fallback_hit_page('#cand1')
        assert isinstance(loc, _LoggingLocator)
        loc.click()
        text = reporter.add_step.call_args[0][2]
        assert text == '成功（fallback 生效：候选#1 css selector=#cand1）'
        assert loc._locator.last_fallback == {
            'index': 1, 'method': 'css selector', 'value': '#cand1'}

    def test_long_value_truncated_with_ellipsis(self):
        """value 超 80 字符 → 截断为前 80 字符 + …（服务端跳过带 … 键防错配）。"""
        long_value = '#' + 'x' * 100
        loc, reporter = _fallback_hit_page(long_value)
        loc.click()
        text = reporter.add_step.call_args[0][2]
        expected = f'成功（fallback 生效：候选#1 css selector={long_value[:80]}…）'
        assert text == expected
        assert 'x' * 81 not in text  # 第 81 个起被截断

    def test_exactly_80_chars_not_truncated(self):
        """恰好 80 字符不截断（边界值，无 … 后缀）。"""
        value = '#' + 'y' * 79
        loc, reporter = _fallback_hit_page(value)
        loc.click()
        text = reporter.add_step.call_args[0][2]
        assert text == f'成功（fallback 生效：候选#1 css selector={value}）'
        assert '…' not in text


class TestFindElementWeightOrdering:
    """find_element：过滤后候选按 weight 降序稳定排序进 _FallbackLocator。"""

    def test_candidates_sorted_by_weight_desc(self):
        page_map = {}
        page_map['#primary'] = _probe(1)
        page = _mock_page(page_map)
        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [
                {'method': 'css selector', 'value': '#low', 'weight': 0.2},
                {'method': 'css selector', 'value': '#high', 'weight': 2.5},
                {'method': 'css selector', 'value': '#mid'},  # 缺省 1.0
            ],
        })
        assert isinstance(loc, _FallbackLocator)
        assert [c['value'] for c in loc._candidates] == ['#high', '#mid', '#low']

    def test_equal_weights_keep_original_order(self):
        """sorted 稳定：weight 并列保持原相对顺序。"""
        page_map = {}
        page_map['#primary'] = _probe(1)
        page = _mock_page(page_map)
        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [
                {'method': 'css selector', 'value': '#a', 'weight': 1.0},
                {'method': 'css selector', 'value': '#b', 'weight': 2.0},
                {'method': 'css selector', 'value': '#c', 'weight': 2.0},
                {'method': 'css selector', 'value': '#d', 'weight': 0.5},
            ],
        })
        assert [c['value'] for c in loc._candidates] == ['#b', '#c', '#a', '#d']

    def test_missing_weight_field_order_unchanged(self):
        """旧响应全缺 weight 字段 → 全 1.0，候选顺序与下发一致（零回归）。"""
        page_map = {}
        page_map['#primary'] = _probe(1)
        page = _mock_page(page_map)
        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [
                {'method': 'css selector', 'value': '#a'},
                {'method': 'css selector', 'value': '#b'},
                {'method': 'css selector', 'value': '#c'},
            ],
        })
        assert [c['value'] for c in loc._candidates] == ['#a', '#b', '#c']

    def test_high_weight_candidate_tried_first(self):
        """行为级验证：主失败后高权重候选先于低权重候选探活命中。"""
        events = []
        page_map = {}
        primary_probe = _probe(1)
        page_map['#primary'] = primary_probe
        primary_probe.nth.return_value.click.side_effect = _failing(TimeoutError('boom'))
        for value in ('#low', '#high'):
            probe = _probe(1)
            probe.first.click.side_effect = (
                lambda *a, _v=value, **k: events.append(_v))
            page_map[value] = probe
        page = _mock_page(page_map)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [
                {'method': 'css selector', 'value': '#low', 'weight': 0.1},
                {'method': 'css selector', 'value': '#high', 'weight': 3.0},
            ],
        })
        loc.click()
        assert events == ['#high']  # 高权重候选第一个试且命中，低权重未触碰
        assert loc.last_fallback == {'index': 1, 'method': 'css selector', 'value': '#high'}


class TestHealElementWeights:
    """heal_element：weights 加权排序（similarity * weight），缺省零回归。"""

    @staticmethod
    def _two_candidates():
        """cand_hi_sim 高相似低权重（#hiya）；cand_lo_sim 低相似（#bye），供权重反超。"""
        return [
            {'element': MagicMock(),
             'outer_html': '<button id="hiya">Login</button>',
             'tag': 'button', 'attributes': {'id': 'hiya'}},
            {'element': MagicMock(),
             'outer_html': '<button id="bye">Bye</button>',
             'tag': 'button', 'attributes': {'id': 'bye'}},
        ]

    def test_high_weight_overturns_similarity_order(self):
        """高 weight 低相似候选反超（排序键 similarity * weight），自愈采用反超者。"""
        with patch('public.self_healing.find_candidates') as mock_find:
            mock_find.return_value = self._two_candidates()
            result = heal_element(
                MagicMock(), 1, MagicMock(), 'xpath', '//button',
                '<button id="login">Login</button>', threshold=0.3,
                weights={'css selector|#bye': 10.0},
            )
        assert result['healed'] is True
        assert result['new_value'] == '#bye'  # 相似度更低但权重反超

    def test_weights_none_behavior_unchanged(self):
        """weights=None → 纯相似度排序（零回归）：高相似候选胜出。"""
        with patch('public.self_healing.find_candidates') as mock_find:
            mock_find.return_value = self._two_candidates()
            result = heal_element(
                MagicMock(), 1, MagicMock(), 'xpath', '//button',
                '<button id="login">Login</button>', threshold=0.3,
            )
        assert result['healed'] is True
        assert result['new_value'] == '#hiya'

    def test_weights_miss_key_defaults_to_one(self):
        """weights 查不到候选键 → 该候选按 1.0（排序结果与无权重一致）。"""
        with patch('public.self_healing.find_candidates') as mock_find:
            mock_find.return_value = self._two_candidates()
            result = heal_element(
                MagicMock(), 1, MagicMock(), 'xpath', '//button',
                '<button id="login">Login</button>', threshold=0.3,
                weights={'css selector|#nonexistent': 99.0},
            )
        assert result['healed'] is True
        assert result['new_value'] == '#hiya'

    def test_weight_key_whitespace_collapsed(self):
        """键 value 段空白坍缩归一化：候选定位值含连续空白仍命中服务端坍缩键并加权反超。"""
        # cand_ws 的 _build_locator 产出 xpath //button[@class="a   b"]（保留原空白），
        # 查表键坍缩为 xpath|//button[@class="a b"]；不坍缩则查不到键 → 权重 1.0 → #hiya 胜
        candidates = [
            {'element': MagicMock(),
             'outer_html': '<button id="hiya">Login</button>',
             'tag': 'button', 'attributes': {'id': 'hiya'}},
            {'element': MagicMock(),
             'outer_html': '<button class="a   b">Bye</button>',
             'tag': 'button', 'attributes': {'class': 'a   b'}},
        ]
        with patch('public.self_healing.find_candidates', return_value=candidates):
            result = heal_element(
                MagicMock(), 1, MagicMock(), 'xpath', '//old',
                '<button id="login">Login</button>', threshold=0.3,
                weights={'xpath|//button[@class="a b"]': 10.0},
            )
        assert result['healed'] is True
        assert result['new_value'] == '//button[@class="a   b"]'  # 低相似候选经坍缩键加权反超


class TestExecuteCaseWithHealingWeights:
    """execute_case_with_healing：复用同一次 get_element 返回，locator_stats → weights 透传。"""

    @staticmethod
    def _failing_page():
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator
        mock_page.locator.return_value = mock_locator
        mock_locator.click.side_effect = Exception('Element not found')
        return mock_page

    def test_locator_stats_passed_as_weights(self):
        """locator_stats 提取 {key: weight} 透传 heal_element；get_element 仅调一次。"""
        mock_page = self._failing_page()
        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {
            'tag_html': '<button id="login">Login</button>',
            'locator_stats': {
                'css selector|#a1': {'success': 8, 'fail': 2, 'manual': 0,
                                     'samples': 10, 'rate': 0.8, 'weight': 1.6},
                'xpath|//button': {'success': 0, 'fail': 5, 'manual': 0,
                                   'samples': 5, 'rate': 0.0, 'weight': 0.3},
            },
        }
        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': False, 'confidence': 0.0, 'message': '未找到候选元素'}
            result = execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'xpath', '//button[@id="login"]')

        assert result['success'] is False
        kw = mock_heal.call_args.kwargs
        assert kw['weights'] == {'css selector|#a1': 1.6, 'xpath|//button': 0.3}
        assert kw['original_tag_html'] == '<button id="login">Login</button>'
        mock_client.get_element.assert_called_once_with(1)  # 复用同一次返回，不新增请求

    def test_missing_locator_stats_weights_none(self):
        """旧响应无 locator_stats → weights=None（heal_element 内全 1.0，零回归）。"""
        mock_page = self._failing_page()
        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'tag_html': '<button id="login">Login</button>'}
        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': False, 'confidence': 0.0, 'message': '未找到候选元素'}
            execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'xpath', '//button[@id="login"]')
        assert mock_heal.call_args.kwargs['weights'] is None

    def test_malformed_locator_stats_weights_none(self):
        """locator_stats 结构异常（stat 非 dict）→ weights=None，不阻断自愈主流程。"""
        mock_page = self._failing_page()
        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {
            'tag_html': '<button id="login">Login</button>',
            'locator_stats': {'css selector|#a1': 'oops'},
        }
        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': False, 'confidence': 0.0, 'message': '未找到候选元素'}
            result = execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'xpath', '//button[@id="login"]')
        assert result['success'] is False
        assert mock_heal.call_args.kwargs['weights'] is None
