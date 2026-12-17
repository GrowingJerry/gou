from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from openpyxl import Workbook

from ..make_scripts import KeywordDriver


@pytest.fixture
def sample_xlsx(tmp_path):
    """创建测试用 .xlsx 文件"""
    wb = Workbook()
    ws = wb.active
    ws.append(['keyword', 'target', 'value'])
    ws.append(['open', 'https://example.com', ''])
    ws.append(['click', '#login', ''])
    ws.append(['input', '#username', 'testuser'])
    ws.append(['wait', '1', ''])
    ws.append(['assert_text', '#msg', 'Success'])
    ws.append(['sleep', '0.5', ''])
    file_path = tmp_path / 'test.xlsx'
    wb.save(str(file_path))
    return file_path


@pytest.fixture
def mock_page():
    return MagicMock()


@pytest.fixture
def mock_client():
    return MagicMock()


class TestParseExcel:
    def test_parse_excel(self, sample_xlsx):
        driver = KeywordDriver(None)
        steps = driver.parse_excel(sample_xlsx)
        assert len(steps) == 6
        assert steps[0]['keyword'] == 'open'
        assert steps[0]['target'] == 'https://example.com'
        assert steps[2]['keyword'] == 'input'
        assert steps[2]['value'] == 'testuser'
        # 行号上下文（失败定位用）
        assert steps[0]['row'] == 2
        assert steps[-1]['row'] == 7

    def test_parse_missing_column(self, tmp_path):
        wb = Workbook()
        ws = wb.active
        ws.append(['keyword', 'target'])  # 缺 value 列
        ws.append(['open', 'https://example.com'])
        f = tmp_path / 'bad.xlsx'
        wb.save(str(f))
        driver = KeywordDriver(None)
        with pytest.raises(ValueError, match='缺少必需列'):
            driver.parse_excel(f)


class TestExecuteStep:
    def test_open(self, mock_page):
        driver = KeywordDriver(mock_page)
        result = driver.execute_step({'keyword': 'open', 'target': 'https://test.com', 'value': ''})
        mock_page.goto.assert_called_with('https://test.com', timeout=30000)
        assert result['success'] is True

    def test_click_raw_locator(self, mock_page):
        """原始定位符（非元素 ID）直接定位点击"""
        driver = KeywordDriver(mock_page)
        with patch('public.make_scripts.find_element') as mock_find:
            mock_find.return_value = MagicMock()
            result = driver.execute_step({'keyword': 'click', 'target': '#btn', 'value': ''})
            assert result['success'] is True
            mock_find.assert_called_once()

    def test_click_with_element_id(self, mock_page, mock_client):
        """target 为纯数字时走元素库自愈写法（BUG-028）"""
        driver = KeywordDriver(mock_page, mock_client)
        with patch('public.make_scripts.healed_click') as mock_healed:
            result = driver.execute_step({'keyword': 'click', 'target': '123', 'value': ''})
            mock_healed.assert_called_once_with(mock_page, mock_client, 123, run_id=None)
            assert result['success'] is True
            assert '元素库 #123' in result['message']

    def test_input_with_element_id(self, mock_page, mock_client):
        """input 的 target 为纯数字时同样走自愈写法（BUG-028）"""
        driver = KeywordDriver(mock_page, mock_client)
        with patch('public.make_scripts.healed_fill') as mock_healed:
            result = driver.execute_step({'keyword': 'input', 'target': '45', 'value': 'testuser'})
            mock_healed.assert_called_once_with(mock_page, mock_client, 45, 'testuser', run_id=None)
            assert result['success'] is True

    def test_input_raw_locator(self, mock_page):
        driver = KeywordDriver(mock_page)
        with patch('public.make_scripts.find_element') as mock_find:
            el = MagicMock()
            mock_find.return_value = el
            result = driver.execute_step({'keyword': 'input', 'target': '#name', 'value': 'testuser'})
            el.fill.assert_called_once_with('testuser')
            assert result['success'] is True

    def test_unknown_keyword(self, mock_page):
        driver = KeywordDriver(mock_page)
        result = driver.execute_step({'keyword': 'fly', 'target': '', 'value': ''})
        assert result['success'] is False
        assert '未知关键字' in result['message']

    def test_open_http_url_unchanged(self, mock_page):
        """http(s) 绝对 URL 原样传递"""
        driver = KeywordDriver(mock_page)
        result = driver.execute_step({'keyword': 'open', 'target': 'https://example.com', 'value': ''})
        mock_page.goto.assert_called_with('https://example.com', timeout=30000)
        assert result['success'] is True

    def test_open_relative_html_resolves_file_uri(self, mock_page):
        """相对路径的包内页面（tests/pages/keyword_page.html）解析为 file:// URI"""
        driver = KeywordDriver(mock_page)
        result = driver.execute_step(
            {'keyword': 'open', 'target': 'tests/pages/keyword_page.html', 'value': ''})
        goto_url = mock_page.goto.call_args[0][0]
        assert goto_url.startswith('file:///')
        assert goto_url.endswith('tests/pages/keyword_page.html')
        assert result['success'] is True

    def test_open_missing_relative_passthrough(self, mock_page):
        """不存在的相对路径原样传递（Playwright 报错后进入失败分支）"""
        driver = KeywordDriver(mock_page)
        mock_page.goto.side_effect = Exception('net::ERR_FILE_NOT_FOUND')
        result = driver.execute_step({'keyword': 'open', 'target': 'tests/pages/nope.html', 'value': ''})
        # 原样传递（未解析为 file://），goto 抛错被捕获为失败
        mock_page.goto.assert_called_with('tests/pages/nope.html', timeout=30000)
        assert result['success'] is False

    def test_assert_text_mismatch(self, mock_page):
        """断言失败返回 success=False 且不抛异常"""
        driver = KeywordDriver(mock_page)
        with patch('public.make_scripts.find_element') as mock_find:
            el = MagicMock()
            el.inner_text.return_value = 'Actual'
            mock_find.return_value = el
            result = driver.execute_step({'keyword': 'assert_text', 'target': '#msg', 'value': 'Expected'})
            assert result['success'] is False


class TestScreenshot:
    """A5：screenshot 关键字 + 每步截图模式。"""

    @staticmethod
    def _write_fake_png(mock_page):
        """MagicMock page.screenshot 不落盘；补一个真写文件的 side_effect"""
        def _write(path, **kwargs):
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_bytes(b'\x89PNG\r\n\x1a\n fake')
        mock_page.screenshot.side_effect = _write

    def test_screenshot_keyword_captures(self, mock_page, tmp_path):
        """screenshot 关键字：立即截图，结果行含截图路径"""
        self._write_fake_png(mock_page)
        driver = KeywordDriver(mock_page, report_dir=tmp_path)
        result = driver.execute_step({'keyword': 'screenshot', 'target': '首页', 'value': '', 'row': 2})
        assert result['success'] is True
        assert result['screenshot'] and result['screenshot'].endswith('.png')
        assert Path(result['screenshot']).exists()

    def test_screenshot_without_context_fails(self, mock_page):
        """无 report_dir 时 screenshot 返回失败（不抛异常）"""
        driver = KeywordDriver(mock_page)
        result = driver.execute_step({'keyword': 'screenshot', 'target': '', 'value': '', 'row': 2})
        assert result['success'] is False

    def test_mode_all_captures_every_step(self, mock_page, tmp_path):
        """--screenshot-mode all：每个非 screenshot 步骤行都挂截图"""
        self._write_fake_png(mock_page)
        wb = Workbook()
        ws = wb.active
        ws.append(['keyword', 'target', 'value'])
        ws.append(['open', 'https://example.com', ''])
        ws.append(['wait', '0.1', ''])
        f = tmp_path / 't.xlsx'
        wb.save(str(f))
        driver = KeywordDriver(mock_page, report_dir=tmp_path, screenshot_mode='all')
        result = driver.run(f)
        assert all(r['screenshot'] for r in result['results'])
        assert all(Path(r['screenshot']).exists() for r in result['results'])

    def test_mode_failure_no_auto_capture(self, mock_page, tmp_path):
        """默认 failure 模式：不自动逐步截图"""
        wb = Workbook()
        ws = wb.active
        ws.append(['keyword', 'target', 'value'])
        ws.append(['open', 'https://example.com', ''])
        f = tmp_path / 't.xlsx'
        wb.save(str(f))
        driver = KeywordDriver(mock_page, report_dir=tmp_path, screenshot_mode='failure')
        result = driver.run(f)
        assert all(r['screenshot'] is None for r in result['results'])


class TestRun:
    def test_run_aggregates(self, sample_xlsx, mock_page):
        """run() 汇总统计；mock 所有步骤成功"""
        driver = KeywordDriver(mock_page)
        with patch.object(KeywordDriver, 'execute_step', return_value={'success': True, 'message': 'ok'}):
            result = driver.run(sample_xlsx)
            assert result['total'] == 6
            assert result['passed'] == 6
            assert result['failed'] == 0
            assert len(result['results']) == 6
