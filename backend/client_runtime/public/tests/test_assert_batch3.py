"""批三 #112：断言词表扩展（operator/属性/页面级/否定）+ 断言自愈 C 形态。"""
from unittest.mock import MagicMock, patch

import pytest

from .. import tools
from ..tools import (
    assert_attribute, assert_count, assert_hidden, assert_text, assert_title, assert_url,
)


def _elem(**overrides):
    elem = {'method': 'css selector', 'value': '#target', 'elem_index': 0}
    elem.update(overrides)
    return elem


def _locator_with(text='hello', count=1, attrs=None, bools=None):
    loc = MagicMock(name='locator')
    loc.count.return_value = count
    target = MagicMock(name='target')
    target.count.return_value = count
    target.inner_text.return_value = text
    target.input_value.return_value = text
    target.get_attribute.side_effect = lambda name: (attrs or {}).get(name)
    target.evaluate.side_effect = lambda js: (bools or {}).get(js, False)
    loc.nth.return_value = target
    return loc, target


def _reporter():
    reporter = MagicMock(name='reporter')
    reporter.report_dir = 'reports'
    return reporter


@pytest.fixture(autouse=True)
def _reset_active():
    yield
    tools._set_active_reporter(None)
    tools._set_active_client(None)
    tools._set_active_run_id(None)


class TestTextOperators:
    def _run(self, actual, expected, operator):
        page = MagicMock()
        loc, _ = _locator_with(text=actual)
        with patch('public.tools._locate_raw', return_value=(loc, 'css selector', '#t')):
            return assert_text(page, _elem(extra={'operator': operator}), expected)

    def test_eq(self):
        assert self._run('admin', 'admin', 'eq') is True
        with pytest.raises(AssertionError, match='等于'):
            self._run('admin ', 'admin2', 'eq')

    def test_not_contains(self):
        assert self._run('abc', 'zzz', 'not_contains') is True
        with pytest.raises(AssertionError, match='不包含'):
            self._run('abc', 'b', 'not_contains')

    def test_regex(self):
        assert self._run('order-2026-01', r'^order-\d{4}', 'regex') is True
        with pytest.raises(AssertionError, match='匹配正则'):
            self._run('abc', r'^\d+$', 'regex')

    def test_invalid_operator_rejected(self):
        with pytest.raises(AssertionError, match='不支持的操作符'):
            self._run('abc', 'a', 'startswith')


class TestAttributeAssertion:
    def test_disabled_true(self):
        loc, target = _locator_with(
            bools={'(el) => !!el.disabled': True})
        with patch('public.tools._locate_raw', return_value=(loc, 'css selector', '#btn')):
            assert assert_attribute(MagicMock(), _elem(extra={'attribute': 'disabled'}),
                                   'true') is True

    def test_checked_false_fails(self):
        loc, target = _locator_with(bools={'(el) => !!el.checked': False})
        with patch('public.tools._locate_raw', return_value=(loc, 'css selector', '#cb')):
            with pytest.raises(AssertionError, match='checked'):
                assert_attribute(MagicMock(), _elem(extra={'attribute': 'checked', 'nowait': True}),
                                 'true')

    def test_value_attribute(self):
        loc, target = _locator_with(text='张三')
        with patch('public.tools._locate_raw', return_value=(loc, 'css selector', '#kw')):
            assert assert_attribute(MagicMock(), _elem(extra={'attribute': 'value'}),
                                    '张三') is True

    def test_missing_attribute_name_rejected(self):
        with pytest.raises(AssertionError, match='缺少属性名'):
            assert_attribute(MagicMock(), _elem(), 'true')


class TestPageAssertions:
    def test_url_contains_and_eq(self):
        page = MagicMock()
        page.url = 'https://e.com/admin/home'
        assert assert_url(page, '/admin') is True
        assert assert_url(page, 'https://e.com/admin/home', operator='eq') is True
        with pytest.raises(AssertionError, match='URL'):
            assert_url(page, '/login', elem={'extra': {'nowait': True}})

    def test_title_regex(self):
        page = MagicMock()
        page.title.return_value = '登录 - 平台'
        assert assert_title(page, '平台') is True
        assert assert_title(page, r'^登录', operator='regex') is True

    def test_url_missing_operator_rejected(self):
        page = MagicMock()
        page.url = 'https://e.com'
        with pytest.raises(AssertionError, match='不支持的操作符'):
            assert_url(page, 'x', operator='startswith')


class TestHiddenAssertion:
    def test_hidden_passes_when_invisible(self):
        page = MagicMock()
        loc, target = _locator_with()
        target.is_visible.return_value = False
        with patch('public.tools._locate_raw', return_value=(loc, 'css selector', '#row')):
            assert assert_hidden(page, _elem()) is True

    def test_hidden_passes_when_gone_without_heal(self):
        """#112：0 命中（元素已消失）即满足，且不得触发自愈重定向到同构替身"""
        page = MagicMock()
        loc, target = _locator_with(count=0)
        target.is_visible.return_value = False
        with patch('public.tools._locate_raw', return_value=(loc, 'xpath', '//tr//button')), \
                patch('public.tools._assert_heal') as heal:
            assert assert_hidden(page, _elem(tag_html='<button aria-label="删除"/>')) is True
        heal.assert_not_called()

    def test_hidden_fails_when_visible(self):
        page = MagicMock()
        loc, target = _locator_with()
        target.is_visible.return_value = True
        page.wait_for_timeout.side_effect = lambda ms: None
        with patch('public.tools._locate_raw', return_value=(loc, 'css selector', '#row')):
            with pytest.raises(AssertionError, match='仍可见'):
                assert_hidden(page, _elem(extra={'timeout_ms': 50}))


class TestCountOperators:
    def _run(self, actual_count, expected, operator, nowait=False):
        page = MagicMock()
        loc, _ = _locator_with(count=actual_count)
        extra = {'operator': operator}
        if nowait:
            extra['nowait'] = True
        with patch('public.tools._locate_raw', return_value=(loc, 'xpath', '//path')):
            return assert_count(page, _elem(extra=extra), expected)

    def test_ge(self):
        assert self._run(1, 1, 'ge') is True
        with pytest.raises(AssertionError, match='≥'):
            self._run(0, 1, 'ge', nowait=True)

    def test_le(self):
        assert self._run(2, 3, 'le') is True
        with pytest.raises(AssertionError, match='≤'):
            self._run(4, 3, 'le', nowait=True)


class TestAssertSelfHealCForm:
    """#112 评论 #2/#3：0.85 阈值、只重试不回写、成败留痕。"""

    def _setup(self):
        reporter = _reporter()
        client = MagicMock(name='platform_client')
        tools._set_active_reporter(reporter)
        tools._set_active_client(client)
        tools._set_active_run_id(7)
        return reporter, client

    def test_heal_then_success_without_writeback(self):
        reporter, client = self._setup()
        broken, _ = _locator_with(count=0)
        healed, target = _locator_with(text='hello')
        target.count.return_value = 1
        elem = _elem(tag_html='<div id="m">hello</div>', id=42)
        result = {'healed': True, 'confidence': 0.93, 'new_method': 'css selector',
                  'new_value': '.m', 'frame_chain': []}
        with patch('public.tools._locate_raw', side_effect=[
                (broken, 'css selector', '#old'), (healed, 'css selector', '.m')]), \
                patch('public.tools.heal_element', return_value=result) as mock_heal:
            assert assert_text(MagicMock(), elem, 'hello') is True
        assert mock_heal.call_args.kwargs['threshold'] == 0.85
        client.self_heal.assert_not_called()
        client.report_heal_candidates.assert_called_once()
        summary = reporter.add_step.call_args[0][2]
        assert '断言经自愈命中，未改库' in summary

    def test_heal_then_assertion_still_fails(self):
        reporter, client = self._setup()
        broken, _ = _locator_with(count=0)
        healed, target = _locator_with(text='other')
        target.count.return_value = 1
        elem = _elem(tag_html='<div id="m">other</div>', id=42)
        result = {'healed': True, 'confidence': 0.9, 'new_method': 'css selector',
                  'new_value': '.m', 'frame_chain': []}
        with patch('public.tools._locate_raw', side_effect=[
                (broken, 'css selector', '#old'), (healed, 'css selector', '.m')]), \
                patch('public.tools.heal_element', return_value=result):
            with pytest.raises(AssertionError, match='断言经自愈命中'):
                assert_text(MagicMock(), elem, 'hello')
        client.report_heal_candidates.assert_called_once()

    def test_low_confidence_reports_candidates_and_fails(self):
        reporter, client = self._setup()
        broken, target = _locator_with(count=0)
        target.inner_text.side_effect = RuntimeError('locator resolved to 0 elements')
        elem = _elem(tag_html='<div id="m">hello</div>', id=42)
        result = {'healed': False, 'confidence': 0.4,
                  'candidates': [{'method': 'css selector', 'value': '.x', 'similarity': 0.4}]}
        with patch('public.tools._locate_raw', return_value=(broken, 'css selector', '#old')), \
                patch('public.tools.heal_element', return_value=result):
            with pytest.raises(AssertionError, match='定位异常'):
                assert_text(MagicMock(), elem, 'hello')
        client.report_heal_candidates.assert_called_once()
        assert client.report_heal_candidates.call_args.kwargs['candidates'] == result['candidates']

    def test_no_tag_html_keeps_old_semantics(self):
        self._setup()
        broken, target = _locator_with(count=0)
        target.inner_text.side_effect = RuntimeError('locator resolved to 0 elements')
        with patch('public.tools._locate_raw', return_value=(broken, 'css selector', '#old')), \
                patch('public.tools.heal_element') as mock_heal:
            with pytest.raises(AssertionError, match='定位异常'):
                assert_text(MagicMock(), _elem(), 'hello')
        mock_heal.assert_not_called()


def test_assert_threshold_invariant(monkeypatch):
    """#112 评论 #3：断言阈值恒 ≥ 动作阈值（max 收口）。"""
    from .. import self_healing as sh
    assert sh.assert_confidence_threshold() == 0.85
    monkeypatch.setattr(sh, 'CONFIDENCE_THRESHOLD', 0.9)
    assert sh.assert_confidence_threshold() == 0.9
    monkeypatch.setattr(sh, 'CONFIDENCE_THRESHOLD', 0.7)
    assert sh.assert_confidence_threshold() == 0.85
