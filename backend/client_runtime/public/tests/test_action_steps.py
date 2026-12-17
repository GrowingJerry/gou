"""A5：动作级步骤记录（_LoggingLocator）与 xlsx results 步骤映射测试。"""
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from .. import tools as tools_mod
from ..tools import (
    _LoggingLocator, _set_active_reporter, _set_active_run_id,
    capture_and_register_screenshot, find_element,
)


@pytest.fixture(autouse=True)
def reset_reporter():
    _set_active_reporter(None)
    _set_active_run_id(None)
    yield
    _set_active_reporter(None)
    _set_active_run_id(None)


class TestLoggingLocator:
    def test_click_logs_success(self):
        reporter = MagicMock()
        loc = MagicMock()
        proxy = _LoggingLocator(loc, label='css selector=#su', reporter=reporter)
        proxy.click()
        reporter.add_step.assert_called_once_with('click', 'css selector=#su', '成功',
                                                  screenshot=None, element_name='')

    def test_fill_logs_value(self):
        reporter = MagicMock()
        loc = MagicMock()
        proxy = _LoggingLocator(loc, label='css selector=#kw', reporter=reporter)
        proxy.fill('123')
        reporter.add_step.assert_called_once_with('fill', 'css selector=#kw', '成功「123」',
                                                  screenshot=None, element_name='')

    def test_select_option_logs_label_and_value(self):
        """#109：select_option 用关键字调用，报告行仍带选中项与 value 位"""
        reporter = MagicMock()
        loc = MagicMock()
        proxy = _LoggingLocator(loc, label='css selector=#city', reporter=reporter)
        proxy.select_option(label='北京')
        reporter.add_step.assert_called_once_with(
            'select_option', 'css selector=#city', '成功「北京」',
            screenshot=None, element_name='', value='北京')

    def test_failure_logged_and_reraised(self):
        reporter = MagicMock()
        loc = MagicMock()
        loc.click.side_effect = TimeoutError('not visible')
        proxy = _LoggingLocator(loc, label='css selector=#x', reporter=reporter)
        with pytest.raises(TimeoutError):
            proxy.click()
        args = reporter.add_step.call_args[0]
        assert args[0] == 'click'
        assert '失败' in args[2]

    def test_passthrough_other_attrs(self):
        reporter = MagicMock()
        loc = MagicMock()
        loc.inner_text.return_value = 'txt'
        proxy = _LoggingLocator(loc, label='x', reporter=reporter)
        assert proxy.inner_text() == 'txt'
        reporter.add_step.assert_not_called()

    def test_shotter_attaches_screenshot(self):
        """挂 shotter（--screenshot-mode all）时动作行带截图路径"""
        reporter = MagicMock()
        loc = MagicMock()
        shotter = MagicMock(return_value='reports/screenshots/step_x.png')
        proxy = _LoggingLocator(loc, label='css selector=#su', reporter=reporter,
                                shotter=shotter)
        proxy.click()
        reporter.add_step.assert_called_once_with(
            'click', 'css selector=#su', '成功', screenshot='reports/screenshots/step_x.png',
            element_name='')
        shotter.assert_called_once_with('css selector=#su')

    def test_no_shotter_no_screenshot(self):
        """不挂 shotter（默认 failure）时动作行无截图"""
        reporter = MagicMock()
        loc = MagicMock()
        proxy = _LoggingLocator(loc, label='css selector=#su', reporter=reporter)
        proxy.click()
        assert reporter.add_step.call_args.kwargs.get('screenshot') is None


class TestCaptureAndRegister:
    """capture_and_register_screenshot 公开助手（用户脚本手动截图入报告）。"""

    @staticmethod
    def _write_fake_png(mock_page):
        def _write(path, **kwargs):
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_bytes(b'\x89PNG\r\n\x1a\n fake')
        mock_page.screenshot.side_effect = _write

    def test_registered_when_reporter_active(self, tmp_path):
        """平台执行中：截图落 run 目录 + 注册进报告（inline）"""
        reporter = MagicMock()
        reporter.report_dir = tmp_path
        _set_active_reporter(reporter)
        _set_active_run_id(99)
        page = MagicMock()
        self._write_fake_png(page)

        result = capture_and_register_screenshot(page, '结果页')
        assert result is not None and Path(result).exists()
        assert f'run_99' in str(result)
        reporter.add_screenshot.assert_called_once()
        args, kwargs = reporter.add_screenshot.call_args
        assert args[0] == '结果页'
        assert kwargs.get('inline') is True

    def test_standalone_writes_default_dir(self, tmp_path, monkeypatch):
        """独立直跑（无 reporter）：落 DEFAULT_REPORT_DIR 下 screenshots/ 且不注册"""
        page = MagicMock()
        self._write_fake_png(page)
        real_screenshots = (
            Path(tools_mod.__file__).resolve().parent.parent / 'reports' / 'screenshots')
        existing = {p.name for p in real_screenshots.glob('*.png')}
        monkeypatch.setattr(tools_mod, 'DEFAULT_REPORT_DIR', tmp_path)
        result = capture_and_register_screenshot(page, '手动点')
        assert result is not None and Path(result).exists()
        assert Path(result).parent == tmp_path / 'screenshots'
        # 真实默认目录不被写入（测试隔离；此前累计 50 张后触发上限导致永久失败）
        assert {p.name for p in real_screenshots.glob('*.png')} == existing

    def test_failure_not_blocking(self):
        """截图异常返回 None 且不抛异常"""
        page = MagicMock()
        page.screenshot.side_effect = RuntimeError('boom')
        result = capture_and_register_screenshot(page, 'x')
        assert result is None


class TestFindElementWrap:
    def test_wraps_when_reporter_active(self):
        _set_active_reporter(MagicMock())
        result = find_element(MagicMock(), {'method': 'css selector', 'value': '#a', 'elem_index': 0})
        assert isinstance(result, _LoggingLocator)

    def test_plain_when_inactive(self):
        result = find_element(MagicMock(), {'method': 'css selector', 'value': '#a', 'elem_index': 0})
        assert not isinstance(result, _LoggingLocator)


class TestXlsxResultsMapping:
    """execute_platform_case 的 xlsx 分支：results（非 steps）映射进步骤表（A5 空表修复）。"""

    def test_results_mapped_to_steps(self, tmp_path):
        fake_result = {
            'total': 2, 'passed': 2, 'failed': 0,
            'results': [
                {'step': {'keyword': 'open', 'target': 'https://example.com'},
                 'success': True, 'message': '打开 https://example.com'},
                {'step': {'keyword': 'click', 'target': '#su'},
                 'success': True, 'message': '点击 #su'},
            ],
        }
        report_file = tmp_path / 'r.html'
        report_file.write_text('<html></html>', encoding='utf-8')
        fake_reporter = MagicMock()
        fake_reporter.report_dir = tmp_path
        fake_reporter.generate.return_value = str(report_file)

        with patch.object(tools_mod, 'run_keyword_case', return_value=fake_result), \
                patch.object(tools_mod, 'sync_playwright') as mock_pw, \
                patch('public.html_runner.HTMLReportGenerator', return_value=fake_reporter):
            mock_pw.return_value.__enter__.return_value.chromium.launch.return_value = MagicMock()
            tools_mod.execute_platform_case({'script': 'demo.xlsx', 'case_id': 1}, MagicMock())

        calls = fake_reporter.add_step.call_args_list
        assert calls[0][0] == ('open', 'https://example.com', '打开 https://example.com')
        assert calls[1][0] == ('click', '#su', '点击 #su')
