"""US-REPAIR-01 切片C：执行端备用定位链（_FallbackLocator）测试。

覆盖：主失败候选唯一命中+last_fallback 记录、reporter 激活时成功行「fallback 生效」标注、
歧义候选（count>1 无 elem_index）跳过、elem_index 消解/越界跳过、全败抛主定位原异常、
fallback 耗尽后自愈照常接管（双层纵深顺序）、无候选行为零回归、reporter=None 生效无标注、
候选动作超时 5s 透传、frame_chain 并入候选、非白名单属性透传不触发兜底。
"""
from unittest.mock import MagicMock, patch

import pytest

from .. import tools as tools_mod
from ..tools import (
    _FallbackLocator, _LoggingLocator, _set_active_reporter, _set_active_shotter,
    execute_case_with_healing, find_element,
)


@pytest.fixture(autouse=True)
def reset_reporter():
    _set_active_reporter(None)
    _set_active_shotter(None)
    yield
    _set_active_reporter(None)
    _set_active_shotter(None)


def _probe(count=0):
    """原始命中 probe：count() 返回值可配；first/nth 由 MagicMock 自链出动作位。"""
    probe = MagicMock(name='probe')
    probe.count.return_value = count
    return probe


def _mock_page(locator_map):
    """page.locator(选择器) 按值分发 probe；未登记选择器给默认 mock（遮罩等待等旁路）。"""
    page = MagicMock(name='page')
    default = MagicMock(name='default_probe')
    page.locator.side_effect = lambda selector, *a, **kw: locator_map.get(selector, default)
    return page


def _failing(err):
    def _run(*args, **kwargs):
        raise err
    return _run


def _build_primary(page_map, primary_sel='#primary'):
    """主定位 probe：find_element 恒 nth(elem_index) 后得动作位，默认点击失败。"""
    primary_probe = _probe(1)
    page_map[primary_sel] = primary_probe
    return primary_probe, primary_probe.nth.return_value


class TestFallbackActions:
    def test_primary_fails_candidate_unique_hit(self):
        """主失败 + 候选 count==1 → 候选 first 重试成功，last_fallback 记 1 基序号/method。"""
        page_map = {}
        _, primary = _build_primary(page_map)
        primary_err = TimeoutError('primary boom')
        primary.click.side_effect = _failing(primary_err)
        cand_probe = _probe(1)
        page_map['#cand1'] = cand_probe
        page = _mock_page(page_map)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [{'method': 'css selector', 'value': '#cand1'}],
        })
        assert isinstance(loc, _FallbackLocator)  # reporter=None：直接返回备用链代理
        loc.click()

        primary.click.assert_called_once_with()
        cand_probe.first.click.assert_called_once_with(timeout=5000)
        assert loc.last_fallback == {'index': 1, 'method': 'css selector', 'value': '#cand1'}
        assert loc.page is page

    def test_fallback_hit_annotated_in_reporter(self):
        """reporter 激活：外层 _LoggingLocator 内层 _FallbackLocator，成功行追加标注。"""
        page_map = {}
        _, primary = _build_primary(page_map)
        primary.click.side_effect = _failing(TimeoutError('primary boom'))
        primary.evaluate.return_value = False  # 非提交控件，走普通动作路径
        cand_probe = _probe(1)
        page_map['#cand1'] = cand_probe
        page = _mock_page(page_map)
        reporter = MagicMock()
        _set_active_reporter(reporter)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [{'method': 'css selector', 'value': '#cand1'}],
        })
        assert isinstance(loc, _LoggingLocator)
        assert isinstance(loc._locator, _FallbackLocator)
        loc.click()

        text = reporter.add_step.call_args[0][2]
        assert text == '成功（fallback 生效：候选#1 css selector=#cand1）'

    def test_no_fallback_hit_no_annotation(self):
        """主定位一次成功：last_fallback 保持 None，成功行无标注（行为零变化）。"""
        page_map = {}
        _, primary = _build_primary(page_map)
        primary.evaluate.return_value = False
        page_map['#cand1'] = _probe(1)
        page = _mock_page(page_map)
        reporter = MagicMock()
        _set_active_reporter(reporter)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [{'method': 'css selector', 'value': '#cand1'}],
        })
        loc.click()

        reporter.add_step.assert_called_once_with(
            'click', 'css selector=#primary', '成功', screenshot=None, element_name='')
        assert loc._locator.last_fallback is None
        page_map['#cand1'].count.assert_not_called()  # 主成功不触碰候选

    def test_ambiguous_candidate_skipped(self):
        """候选 count>1 且无 elem_index → 歧义跳过，顺位下一候选命中。"""
        page_map = {}
        _, primary = _build_primary(page_map)
        primary.click.side_effect = _failing(TimeoutError('primary boom'))
        cand1_probe = _probe(3)  # 歧义：多命中且无 elem_index
        cand2_probe = _probe(1)
        page_map['#cand1'] = cand1_probe
        page_map['#cand2'] = cand2_probe
        page = _mock_page(page_map)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [{'method': 'css selector', 'value': '#cand1'},
                         {'method': 'css selector', 'value': '#cand2'}],
        })
        loc.click()

        cand1_probe.first.click.assert_not_called()  # 歧义候选未执行动作
        cand1_probe.nth.assert_not_called()
        cand2_probe.first.click.assert_called_once_with(timeout=5000)
        assert loc.last_fallback == {'index': 2, 'method': 'css selector', 'value': '#cand2'}

    def test_candidate_elem_index_disambiguation(self):
        """候选 count>1 且 elem_index 在界内（count>elem_index）→ nth(elem_index) 消解。"""
        page_map = {}
        _, primary = _build_primary(page_map)
        primary.click.side_effect = _failing(TimeoutError('primary boom'))
        cand_probe = _probe(3)
        page_map['#cand'] = cand_probe
        page = _mock_page(page_map)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [{'method': 'css selector', 'value': '#cand', 'elem_index': 1}],
        })
        loc.click()

        cand_probe.nth.assert_called_once_with(1)
        cand_probe.nth.return_value.click.assert_called_once_with(timeout=5000)
        assert loc.last_fallback == {'index': 1, 'method': 'css selector', 'value': '#cand'}

    def test_candidate_elem_index_out_of_range_skipped(self):
        """count>1 但 count==elem_index（越界，不满足 count>elem_index）→ 跳过该候选。"""
        page_map = {}
        _, primary = _build_primary(page_map)
        primary.click.side_effect = _failing(TimeoutError('primary boom'))
        cand1_probe = _probe(2)  # elem_index=2：count>elem_index 不成立
        cand2_probe = _probe(1)
        page_map['#cand1'] = cand1_probe
        page_map['#cand2'] = cand2_probe
        page = _mock_page(page_map)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [{'method': 'css selector', 'value': '#cand1', 'elem_index': 2},
                         {'method': 'css selector', 'value': '#cand2'}],
        })
        loc.click()

        cand1_probe.nth.assert_not_called()
        assert loc.last_fallback == {'index': 2, 'method': 'css selector', 'value': '#cand2'}

    def test_candidate_xpath_mapping(self):
        """候选过真实 _locate_raw 映射：xpath 裸标签经 SVG 命名空间改写后定位。"""
        page_map = {}
        _, primary = _build_primary(page_map)
        primary.click.side_effect = _failing(TimeoutError('primary boom'))
        cand_probe = _probe(1)
        page_map['xpath=//*[local-name()="button"][1]'] = cand_probe
        page = _mock_page(page_map)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [{'method': 'xpath', 'value': '//button[1]'}],
        })
        loc.click()

        cand_probe.first.click.assert_called_once_with(timeout=5000)
        assert loc.last_fallback == {'index': 1, 'method': 'xpath', 'value': '//button[1]'}

    def test_fill_fallback_passes_args_and_timeout(self):
        """fill：位置参数原样透传候选，timeout 强制 5s（即使调用方自带 timeout）。"""
        page_map = {}
        _, primary = _build_primary(page_map)
        primary.fill.side_effect = _failing(TimeoutError('primary boom'))
        cand_probe = _probe(1)
        page_map['#cand'] = cand_probe
        page = _mock_page(page_map)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [{'method': 'css selector', 'value': '#cand'}],
        })
        loc.fill('你好', timeout=100)

        primary.fill.assert_called_once_with('你好', timeout=100)
        cand_probe.first.fill.assert_called_once_with('你好', timeout=5000)

    def test_candidate_inherits_frame_chain(self):
        """候选并入父 elem 的 frame_chain 再过 _locate_raw（与主定位同 frame 上下文）。"""
        page = MagicMock(name='page')
        frame = page.frame_locator.return_value
        primary_probe = _probe(1)
        primary = primary_probe.nth.return_value
        primary.click.side_effect = _failing(TimeoutError('primary boom'))
        cand_probe = _probe(1)
        frame.locator.side_effect = lambda sel, *a, **kw: {
            '#primary': primary_probe, '#cand': cand_probe}[sel]

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'frame_chain': ['iframe#main'],
            'locators': [{'method': 'css selector', 'value': '#cand'}],
        })
        loc.click()

        assert page.frame_locator.call_count == 2  # 主定位与候选各进一次 frame
        frame.locator.assert_any_call('#cand')
        cand_probe.first.click.assert_called_once_with(timeout=5000)
        assert loc.last_fallback == {'index': 1, 'method': 'css selector', 'value': '#cand'}

    def test_all_fail_raises_primary_error(self):
        """主+全部候选失败 → 抛主定位原异常（同一异常对象），last_fallback 保持 None。"""
        page_map = {}
        _, primary = _build_primary(page_map)
        primary_err = TimeoutError('primary boom')
        primary.click.side_effect = _failing(primary_err)
        cand_probe = _probe(1)
        cand_probe.first.click.side_effect = _failing(TimeoutError('cand boom'))
        page_map['#cand'] = cand_probe
        page = _mock_page(page_map)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [{'method': 'css selector', 'value': '#cand'}],
        })
        with pytest.raises(TimeoutError) as excinfo:
            loc.click()
        assert excinfo.value is primary_err
        assert loc.last_fallback is None

    def test_last_fallback_reset_each_action(self):
        """命中记录每次动作开头重置：上次命中不影响下次主成功的动作。"""
        page_map = {}
        _, primary = _build_primary(page_map)
        primary.click.side_effect = _failing(TimeoutError('primary boom'))
        page_map['#cand'] = _probe(1)
        page = _mock_page(page_map)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [{'method': 'css selector', 'value': '#cand'}],
        })
        loc.click()
        assert loc.last_fallback is not None

        primary.click.side_effect = None  # 主定位恢复可用
        loc.click()
        assert loc.last_fallback is None

    def test_non_whitelist_attr_passthrough(self):
        """非白名单属性透传主 locator，其失败不触发候选兜底。"""
        page_map = {}
        _, primary = _build_primary(page_map)
        primary.inner_text.return_value = 'txt'
        cand_probe = _probe(1)
        page_map['#cand'] = cand_probe
        page = _mock_page(page_map)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [{'method': 'css selector', 'value': '#cand'}],
        })
        assert loc.inner_text() == 'txt'

        primary.inner_text.side_effect = _failing(TimeoutError('attr boom'))
        with pytest.raises(TimeoutError):
            loc.inner_text()
        cand_probe.count.assert_not_called()  # 非白名单动作不触碰候选


class TestFindElementAssembly:
    """find_element 组装：无候选/候选全无效时行为零回归。"""

    def test_no_locators_returns_plain_locator(self):
        page_map = {}
        primary_probe, _ = _build_primary(page_map, '#a')
        page = _mock_page(page_map)
        loc = find_element(page, {'method': 'css selector', 'value': '#a'})
        assert loc is primary_probe.nth.return_value  # 原样返回裸 locator
        assert not isinstance(loc, (_FallbackLocator, _LoggingLocator))

    def test_locators_all_invalid_or_duplicated_no_wrapper(self):
        """候选缺 method/value 或与主定位重复 → 过滤后无候选，不包代理。"""
        page_map = {}
        _build_primary(page_map, '#a')
        page = _mock_page(page_map)
        loc = find_element(page, {
            'method': 'css selector', 'value': '#a',
            'locators': [{'method': 'css selector', 'value': '#a'},  # 与主定位重复
                         {'method': '', 'value': '#x'},
                         {'method': 'xpath'}],
        })
        assert not isinstance(loc, _FallbackLocator)

    def test_reporter_active_no_candidates_wraps_plain(self):
        """reporter 激活但无候选：仍是 _LoggingLocator 直包裸 locator（零回归）。"""
        page_map = {}
        _build_primary(page_map, '#a')
        page = _mock_page(page_map)
        _set_active_reporter(MagicMock())
        loc = find_element(page, {'method': 'css selector', 'value': '#a'})
        assert isinstance(loc, _LoggingLocator)
        assert not isinstance(loc._locator, _FallbackLocator)


class TestFallbackThenHealing:
    """双层纵深：execute_case_with_healing 的 _do 走 find_element 产物——
    备用链按序先试，全败抛主异常后自愈照常接管（顺序：主 → 候选 → heal）。"""

    def test_fallback_exhausted_then_healing_takes_over(self):
        events = []
        primary_err = TimeoutError('primary boom')

        def _record_fail(label, err):
            def _run(*args, **kwargs):
                events.append(label)
                raise err
            return _run

        page_map = {}
        _, primary = _build_primary(page_map)
        primary.click.side_effect = _record_fail('primary', primary_err)
        cand_probe = _probe(1)
        cand_probe.first.click.side_effect = _record_fail('candidate#1', TimeoutError('cand boom'))
        page_map['#cand1'] = cand_probe
        page = _mock_page(page_map)

        real_find_element = tools_mod.find_element

        def _inject_locators(pg, elem):
            # 模拟库引用形态下发 locators（切片B 契约），经未改动的 find_element 组装
            return real_find_element(pg, {**elem, 'locators': [
                {'method': 'css selector', 'value': '#cand1'}]})

        client = MagicMock()
        with patch.object(tools_mod, 'find_element', side_effect=_inject_locators), \
                patch.object(tools_mod, 'heal_element') as mock_heal:
            mock_heal.side_effect = lambda **kw: events.append('heal') or {
                'healed': False, 'message': '自愈未果'}
            result = execute_case_with_healing(
                page, 1, client, 7, 'css selector', '#primary')

        assert result['success'] is False
        assert events == ['primary', 'candidate#1', 'heal']  # fallback 先试、失败进 heal


class TestHealedPathLocators:
    """healed_* 真通路接线（US-REPAIR-01 AC-5 修正）：execute_case_with_healing 的
    locators 形参把库引用形态候选送进 find_element——候选命中即成功、不进自愈。"""

    def test_healed_path_candidate_hit_skips_heal(self):
        events = []
        page_map = {}
        _, primary = _build_primary(page_map)
        primary.click.side_effect = lambda *a, **k: events.append('primary') or (_ for _ in ()).throw(TimeoutError('boom'))
        cand_probe = _probe(1)
        cand_probe.first.click.side_effect = lambda *a, **k: events.append('candidate#1')
        page_map['#cand1'] = cand_probe
        page = _mock_page(page_map)

        client = MagicMock()
        with patch.object(tools_mod, 'heal_element') as mock_heal:
            result = execute_case_with_healing(
                page, 1, client, 7, 'css selector', '#primary',
                locators=[{'method': 'css selector', 'value': '#cand1'}])

        assert result['success'] is True
        assert events == ['primary', 'candidate#1']
        mock_heal.assert_not_called()  # 候选层解决，自愈不启动

    def test_healed_path_all_fail_still_heals(self):
        events = []
        page_map = {}
        _, primary = _build_primary(page_map)
        primary.click.side_effect = lambda *a, **k: events.append('primary') or (_ for _ in ()).throw(TimeoutError('boom'))
        cand_probe = _probe(1)
        cand_probe.first.click.side_effect = lambda *a, **k: events.append('candidate#1') or (_ for _ in ()).throw(TimeoutError('cand boom'))
        page_map['#cand1'] = cand_probe
        page = _mock_page(page_map)

        client = MagicMock()
        client.get_element.return_value = {'tag_html': ''}
        with patch.object(tools_mod, 'heal_element') as mock_heal:
            mock_heal.side_effect = lambda **kw: events.append('heal') or {'healed': False, 'message': '未果'}
            result = execute_case_with_healing(
                page, 1, client, 7, 'css selector', '#primary',
                locators=[{'method': 'css selector', 'value': '#cand1'}])

        assert result['success'] is False
        assert events == ['primary', 'candidate#1', 'heal']  # 双层纵深顺序真通路


class TestCandidateProbeWait:
    """issue #46：候选探活从瞬时 count() 改为 wait_for(attached, 1s)——
    异步渲染延迟挂载场景下候选不被误判丢弃；探活超时/异常转下一候选。"""

    def test_probe_waits_attach_then_resolves(self):
        """瞬时快照 0 命中但 1s 窗口内挂载成功：候选仍被采纳（wait_for 先行探活）。"""
        page_map = {}
        _, primary = _build_primary(page_map)
        primary.click.side_effect = _failing(TimeoutError('primary boom'))
        cand_probe = _probe(1)  # 探活后命中数为 1（wait_for 成功返回，MagicMock 不抛）
        page_map['#cand'] = cand_probe
        page = _mock_page(page_map)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [{'method': 'css selector', 'value': '#cand'}],
        })
        loc.click()

        cand_probe.first.wait_for.assert_called_once_with(state='attached', timeout=1000)
        cand_probe.first.click.assert_called_once_with(timeout=5000)
        assert loc.last_fallback == {'index': 1, 'method': 'css selector', 'value': '#cand'}

    def test_probe_timeout_moves_to_next_candidate(self):
        """候选一 1s 探活超时（异步未挂载）→ 不取 count 直接转候选二命中。"""
        page_map = {}
        _, primary = _build_primary(page_map)
        primary.click.side_effect = _failing(TimeoutError('primary boom'))
        cand1_probe = _probe(0)
        cand1_probe.first.wait_for.side_effect = _failing(TimeoutError('not attached'))
        cand2_probe = _probe(1)
        page_map['#cand1'] = cand1_probe
        page_map['#cand2'] = cand2_probe
        page = _mock_page(page_map)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [{'method': 'css selector', 'value': '#cand1'},
                         {'method': 'css selector', 'value': '#cand2'}],
        })
        loc.click()

        cand1_probe.count.assert_not_called()  # 探活失败即跳过，不进入歧义判定
        cand1_probe.first.click.assert_not_called()
        cand2_probe.first.click.assert_called_once_with(timeout=5000)
        assert loc.last_fallback == {'index': 2, 'method': 'css selector', 'value': '#cand2'}

    def test_all_probes_timeout_raises_primary_error(self):
        """全部候选探活超时 → 抛主定位原异常（自愈链照常接管）。"""
        page_map = {}
        _, primary = _build_primary(page_map)
        primary_err = TimeoutError('primary boom')
        primary.click.side_effect = _failing(primary_err)
        cand_probe = _probe(0)
        cand_probe.first.wait_for.side_effect = _failing(TimeoutError('not attached'))
        page_map['#cand'] = cand_probe
        page = _mock_page(page_map)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [{'method': 'css selector', 'value': '#cand'}],
        })
        with pytest.raises(TimeoutError) as excinfo:
            loc.click()
        assert excinfo.value is primary_err
        assert loc.last_fallback is None

    def test_probe_attached_but_zero_hit_skipped(self):
        """探活返回但 count==0（挂载后即刻移除等）→ 仍按零命中跳过该候选。"""
        page_map = {}
        _, primary = _build_primary(page_map)
        primary.click.side_effect = _failing(TimeoutError('primary boom'))
        cand1_probe = _probe(0)  # wait_for 成功但 count==0
        cand2_probe = _probe(1)
        page_map['#cand1'] = cand1_probe
        page_map['#cand2'] = cand2_probe
        page = _mock_page(page_map)

        loc = find_element(page, {
            'method': 'css selector', 'value': '#primary',
            'locators': [{'method': 'css selector', 'value': '#cand1'},
                         {'method': 'css selector', 'value': '#cand2'}],
        })
        loc.click()

        cand1_probe.first.click.assert_not_called()
        assert loc.last_fallback == {'index': 2, 'method': 'css selector', 'value': '#cand2'}


def test_form_semantic_locator_mappings():
    page = MagicMock(name='page')
    tools_mod._locate_raw(page, {'method': 'placeholder', 'value': '请输入用户名'})
    page.get_by_placeholder.assert_called_once_with('请输入用户名', exact=True)
    tools_mod._locate_raw(page, {'method': 'label', 'value': '用户名'})
    page.get_by_label.assert_called_once_with('用户名', exact=True)
    tools_mod._locate_raw(page, {'method': 'name', 'value': '账号'})
    page.locator.assert_called_once_with('[name="账号"]')
