"""US-ASSERT-01：断言函数族（assert_text/assert_visible/assert_count）执行端测试。

覆盖：成功动作记录（action='assert'、摘要含期望/实际）、失败 AssertionError 摘要、
失败必截（shotter=None 也调 capture_step_screenshot）、成功截图跟随 shotter、
assert_count 数量不符摘要含两个数、reporter=None 独立直跑静默不记录。
"""
import time
from unittest.mock import MagicMock, patch

import pytest

from .. import tools as tools_mod
from ..tools import (
    _set_active_reporter, _set_active_run_id, _set_active_shotter,
    assert_count, assert_text, assert_visible,
)

_ELEM = {'method': 'css selector', 'value': '#msg', 'elem_index': 0}
_LABEL = 'css selector=#msg'


@pytest.fixture(autouse=True)
def reset_active():
    _set_active_reporter(None)
    _set_active_shotter(None)
    _set_active_run_id(None)
    yield
    _set_active_reporter(None)
    _set_active_shotter(None)
    _set_active_run_id(None)


def _mock_page(inner_text='你好世界', visible=True, count=3):
    """page → 原始 locator（未取 nth）→ nth locator 的 mock 树。"""
    page = MagicMock(name='page')
    raw = page.locator.return_value
    nth = raw.nth.return_value
    nth.inner_text.return_value = inner_text
    nth.is_visible.return_value = visible
    raw.count.return_value = count
    return page, raw, nth


def _make_reporter(report_dir='reports'):
    reporter = MagicMock(name='reporter')
    reporter.report_dir = report_dir
    return reporter


class TestAssertText:
    def test_success_records_assert_step(self):
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, _, _ = _mock_page(inner_text='你好世界')
        assert assert_text(page, _ELEM, '你好') is True
        reporter.add_step.assert_called_once()
        args, kwargs = reporter.add_step.call_args
        assert args[0] == 'assert_text'
        assert args[1] == _LABEL
        assert '你好' in args[2] and '你好世界' in args[2]
        assert kwargs.get('value') == '你好'  # US-METRICS-03：期望值随行供中文句式
        assert kwargs.get('screenshot') is None

    def test_input_value_assertion_uses_value_not_inner_text(self):
        """#113：input/textarea 取 input_value（inner_text 对控件恒为空）"""
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, _, nth = _mock_page(inner_text='')
        nth.evaluate.side_effect = lambda script, *args: 'INPUT'
        nth.input_value.return_value = '张三'
        assert assert_text(page, _ELEM, '张三') is True
        summary = reporter.add_step.call_args[0][2]
        assert '输入框值' in summary and '张三' in summary
        nth.inner_text.assert_not_called()

    def test_textarea_empty_value_is_valid_expectation(self):
        """#113：清空后的输入框断言空值通过"""
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, _, nth = _mock_page(inner_text='')
        nth.evaluate.side_effect = lambda script, *args: 'TEXTAREA'
        nth.input_value.return_value = ''
        assert assert_text(page, _ELEM, '') is True
        assert '输入框值' in reporter.add_step.call_args[0][2]

    def test_select_matches_label_or_value(self):
        """#113：SELECT 先 label、后 value 双轨匹配"""
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, _, nth = _mock_page(inner_text='')

        def evaluate(script, *args):
            if 'tagName' in script:
                return 'SELECT'
            return '北京'

        nth.evaluate.side_effect = evaluate
        nth.input_value.return_value = 'bj'
        assert assert_text(page, _ELEM, '北京') is True
        assert assert_text(page, _ELEM, 'bj') is True
        summary = reporter.add_step.call_args[0][2]
        assert '下拉选中值' in summary and '北京' in summary

    def test_actual_snippet_truncated_80(self):
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, _, _ = _mock_page(inner_text='  ' + '长' * 100 + '  ')
        assert_text(page, _ELEM, '长')
        summary = reporter.add_step.call_args[0][2]
        assert '长' * 80 in summary and '长' * 81 not in summary

    def test_mismatch_raises_with_summary(self):
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, _, _ = _mock_page(inner_text='hello')
        with patch.object(tools_mod, 'capture_step_screenshot', return_value=None):
            with pytest.raises(AssertionError) as exc:
                assert_text(page, _ELEM, '你好')
        assert '期望包含「你好」' in str(exc.value) and 'hello' in str(exc.value)

    def test_locate_error_wrapped_as_assertion(self):
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, _, nth = _mock_page()
        nth.inner_text.side_effect = TimeoutError('waiting for locator timeout')
        with patch.object(tools_mod, 'capture_step_screenshot', return_value=None) as cap:
            with pytest.raises(AssertionError) as exc:
                assert_text(page, _ELEM, '你好')
        assert '定位异常' in str(exc.value) and 'waiting for locator timeout' in str(exc.value)
        cap.assert_called_once()
        args, _ = reporter.add_step.call_args
        assert args[0] == 'assert_text' and '定位异常' in args[2]


class TestAssertVisible:
    def test_success_records_assert_step(self):
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, _, _ = _mock_page(visible=True)
        assert assert_visible(page, _ELEM) is True
        reporter.add_step.assert_called_once()
        args, kwargs = reporter.add_step.call_args
        assert args[0] == 'assert_visible' and args[1] == _LABEL
        assert '期望可见' in args[2] and '实际可见' in args[2]
        assert '等待' not in args[2]  # #111：首探即中不显示「等待 0.0s」
        assert kwargs.get('screenshot') is None

    def test_invisible_raises_with_summary(self):
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, _, _ = _mock_page(visible=False)
        elem = {**_ELEM, 'extra': {'nowait': True}}  # #111：回退立即语义
        with patch.object(tools_mod, 'capture_step_screenshot', return_value=None):
            with pytest.raises(AssertionError) as exc:
                assert_visible(page, elem)
        assert '期望可见' in str(exc.value) and '不可见' in str(exc.value)
        assert '已等待' not in str(exc.value)  # nowait 不显示等待时长

    def test_visible_waits_until_rendered(self):
        """#111：异步渲染 800ms 后可见 → 轮询命中，摘要带等待时长"""
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, _, nth = _mock_page(visible=False)
        page.wait_for_timeout.side_effect = lambda ms: time.sleep(ms / 1000.0)
        nth.is_visible.side_effect = [False, False, True]
        elem = {**_ELEM, 'extra': {'timeout_ms': 2000}}
        assert assert_visible(page, elem) is True
        summary = reporter.add_step.call_args[0][2]
        assert '实际可见' in summary and '等待' in summary

    def test_visible_timeout_reports_wait_duration(self):
        """#111：真不可见等满超时失败，摘要带等待时长"""
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, _, _ = _mock_page(visible=False)
        elem = {**_ELEM, 'extra': {'timeout_ms': 200}}
        with patch.object(tools_mod, 'capture_step_screenshot', return_value=None):
            with pytest.raises(AssertionError) as exc:
                assert_visible(page, elem)
        assert '已等待' in str(exc.value)

    def test_locate_error_wrapped_as_assertion(self):
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, _, nth = _mock_page()
        nth.is_visible.side_effect = RuntimeError('frame detached')
        with patch.object(tools_mod, 'capture_step_screenshot', return_value=None) as cap:
            with pytest.raises(AssertionError) as exc:
                assert_visible(page, _ELEM)
        assert '定位异常' in str(exc.value) and 'frame detached' in str(exc.value)
        cap.assert_called_once()


class TestAssertCount:
    def test_success_records_assert_step(self):
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, raw, _ = _mock_page(count=3)
        assert assert_count(page, _ELEM, 3) is True
        args, kwargs = reporter.add_step.call_args
        assert args[0] == 'assert_count' and args[1] == _LABEL
        assert '3' in args[2]
        assert '等待' not in args[2]  # #111：首探即中不显示「等待 0.0s」
        assert kwargs.get('value') == '3'
        assert kwargs.get('screenshot') is None
        raw.nth.assert_not_called()  # 数量断言用未取 nth 的原始 locator

    def test_mismatch_summary_has_both_counts(self):
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, _, _ = _mock_page(count=1)
        elem = {**_ELEM, 'extra': {'nowait': True}}  # #111：回退立即语义
        with patch.object(tools_mod, 'capture_step_screenshot', return_value=None):
            with pytest.raises(AssertionError) as exc:
                assert_count(page, elem, 3)
        assert '期望命中 3 个' in str(exc.value) and '实际 1 个' in str(exc.value)

    def test_count_waits_for_row_removal(self):
        """#111：删除后行消失（count→0），紧跟断言不插 sleep 即可通过"""
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, raw, _ = _mock_page(count=2)
        page.wait_for_timeout.side_effect = lambda ms: time.sleep(ms / 1000.0)
        raw.count.side_effect = [2, 1, 0]
        elem = {**_ELEM, 'extra': {'timeout_ms': 2000}}
        assert assert_count(page, elem, 0) is True
        summary = reporter.add_step.call_args[0][2]
        assert '期望命中 0 个' in summary and '等待' in summary

    def test_locate_error_wrapped_as_assertion(self):
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, raw, _ = _mock_page()
        raw.count.side_effect = TimeoutError('page closed')
        with patch.object(tools_mod, 'capture_step_screenshot', return_value=None) as cap:
            with pytest.raises(AssertionError) as exc:
                assert_count(page, _ELEM, 1)
        assert '定位异常' in str(exc.value) and 'page closed' in str(exc.value)
        cap.assert_called_once()


class TestFailureScreenshot:
    """失败必截（D13-b）：不依赖 _ACTIVE_SHOTTER，直调 capture_step_screenshot 挂步骤行。"""

    def test_capture_called_even_without_shotter(self):
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        _set_active_run_id(7)
        page, _, _ = _mock_page(inner_text='hello')
        with patch.object(tools_mod, 'capture_step_screenshot', return_value='shot.png') as cap:
            with pytest.raises(AssertionError):
                assert_text(page, _ELEM, '你好')
        cap.assert_called_once()
        args, kwargs = cap.call_args
        assert args[0] is page and args[1] == 'reports'
        assert kwargs.get('run_id') == 7
        _, step_kwargs = reporter.add_step.call_args
        assert step_kwargs.get('screenshot') == 'shot.png'


class TestSuccessScreenshotFollowsShotter:
    def test_shotter_attaches_screenshot(self):
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        shotter = MagicMock(return_value='reports/screenshots/step_assert.png')
        _set_active_shotter(shotter)
        page, _, _ = _mock_page(inner_text='你好')
        assert_text(page, _ELEM, '你好')
        _, kwargs = reporter.add_step.call_args
        assert kwargs.get('screenshot') == 'reports/screenshots/step_assert.png'
        shotter.assert_called_once_with(_LABEL)

    def test_no_shotter_no_screenshot(self):
        reporter = _make_reporter()
        _set_active_reporter(reporter)
        page, _, _ = _mock_page(visible=True)
        assert_visible(page, _ELEM)
        _, kwargs = reporter.add_step.call_args
        assert kwargs.get('screenshot') is None


class TestNoReporter:
    """reporter=None（独立直跑）：静默直跑不记录，失败仅抛错不截图。"""

    def test_success_silent(self):
        page, _, _ = _mock_page(inner_text='你好')
        assert assert_text(page, _ELEM, '你好') is True
        assert assert_visible(page, _ELEM) is True
        assert assert_count(page, _ELEM, 3) is True

    def test_failure_raises_without_capture(self):
        page, _, _ = _mock_page(inner_text='hello')
        with patch.object(tools_mod, 'capture_step_screenshot') as cap:
            with pytest.raises(AssertionError) as exc:
                assert_text(page, _ELEM, '你好')
        assert '期望包含「你好」' in str(exc.value)
        cap.assert_not_called()
