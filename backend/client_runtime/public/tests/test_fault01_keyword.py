"""US-FAULT-01：xlsx 关键字引擎步骤级容错（可选列 timeout/retry、超时透传、run 重试）。"""
from unittest.mock import MagicMock, patch

import pytest
from openpyxl import Workbook

from ..make_scripts import KeywordDriver


@pytest.fixture
def mock_page():
    return MagicMock()


def _write_xlsx(tmp_path, headers, rows, name='t.xlsx'):
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for row in rows:
        ws.append(row)
    f = tmp_path / name
    wb.save(str(f))
    return f


class TestParseTimeoutRetry:
    def test_no_optional_columns(self, tmp_path):
        """表头无 timeout/retry 列 → 两键为 None"""
        f = _write_xlsx(tmp_path, ['keyword', 'target', 'value'],
                        [['click', '#btn', '']])
        steps = KeywordDriver(None).parse_excel(f)
        assert steps[0]['timeout'] is None
        assert steps[0]['retry'] is None

    def test_optional_columns_parsed(self, tmp_path):
        """有列正常取值：timeout 转 float、retry 转 int"""
        f = _write_xlsx(tmp_path, ['keyword', 'target', 'value', 'timeout', 'retry'],
                        [['click', '#btn', '', 5, 2]])
        steps = KeywordDriver(None).parse_excel(f)
        assert steps[0]['timeout'] == 5.0
        assert isinstance(steps[0]['timeout'], float)
        assert steps[0]['retry'] == 2
        assert isinstance(steps[0]['retry'], int)

    def test_only_timeout_column(self, tmp_path):
        """只有 timeout 列没有 retry 列 → retry 为 None"""
        f = _write_xlsx(tmp_path, ['keyword', 'target', 'value', 'timeout'],
                        [['click', '#btn', '', 3]])
        steps = KeywordDriver(None).parse_excel(f)
        assert steps[0]['timeout'] == 3.0
        assert steps[0]['retry'] is None

    def test_empty_cells_give_none(self, tmp_path):
        """空单元格（None / 空串）→ None"""
        f = _write_xlsx(tmp_path, ['keyword', 'target', 'value', 'timeout', 'retry'],
                        [['click', '#btn', '', None, '']])
        steps = KeywordDriver(None).parse_excel(f)
        assert steps[0]['timeout'] is None
        assert steps[0]['retry'] is None

    def test_invalid_values_give_none(self, tmp_path):
        """非数字等非法值宽容为 None（不 raise）"""
        f = _write_xlsx(tmp_path, ['keyword', 'target', 'value', 'timeout', 'retry'],
                        [['click', '#btn', '', 'abc', 'x']])
        steps = KeywordDriver(None).parse_excel(f)
        assert steps[0]['timeout'] is None
        assert steps[0]['retry'] is None


class TestExecuteStepTimeout:
    def test_open_with_timeout(self, mock_page):
        """open：step timeout 覆盖默认 30s（秒→毫秒）"""
        driver = KeywordDriver(mock_page)
        result = driver.execute_step({'keyword': 'open', 'target': 'https://test.com',
                                      'value': '', 'timeout': 5.0})
        mock_page.goto.assert_called_with('https://test.com', timeout=5000.0)
        assert result['success'] is True

    def test_open_without_timeout_keeps_default(self, mock_page):
        """open：无 timeout 时保持现状（显式 30s）"""
        driver = KeywordDriver(mock_page)
        driver.execute_step({'keyword': 'open', 'target': 'https://test.com', 'value': ''})
        mock_page.goto.assert_called_with('https://test.com', timeout=30000)

    def test_click_with_timeout(self, mock_page):
        driver = KeywordDriver(mock_page)
        with patch('public.make_scripts.find_element') as mock_find:
            el = MagicMock()
            mock_find.return_value = el
            result = driver.execute_step({'keyword': 'click', 'target': '#btn',
                                          'value': '', 'timeout': 1.5})
            el.click.assert_called_once_with(timeout=1500.0)
            assert result['success'] is True

    def test_click_without_timeout(self, mock_page):
        """timeout 为 None 时不传参（吃 Playwright 默认）"""
        driver = KeywordDriver(mock_page)
        with patch('public.make_scripts.find_element') as mock_find:
            el = MagicMock()
            mock_find.return_value = el
            driver.execute_step({'keyword': 'click', 'target': '#btn', 'value': ''})
            el.click.assert_called_once_with()

    def test_input_with_timeout(self, mock_page):
        driver = KeywordDriver(mock_page)
        with patch('public.make_scripts.find_element') as mock_find:
            el = MagicMock()
            mock_find.return_value = el
            driver.execute_step({'keyword': 'input', 'target': '#name',
                                 'value': 'hello', 'timeout': 2})
            el.fill.assert_called_once_with('hello', timeout=2000.0)

    def test_input_without_timeout(self, mock_page):
        driver = KeywordDriver(mock_page)
        with patch('public.make_scripts.find_element') as mock_find:
            el = MagicMock()
            mock_find.return_value = el
            driver.execute_step({'keyword': 'input', 'target': '#name', 'value': 'hello'})
            el.fill.assert_called_once_with('hello')

    def test_assert_text_with_timeout(self, mock_page):
        driver = KeywordDriver(mock_page)
        with patch('public.make_scripts.find_element') as mock_find:
            el = MagicMock()
            el.inner_text.return_value = 'ok'
            mock_find.return_value = el
            result = driver.execute_step({'keyword': 'assert_text', 'target': '#msg',
                                          'value': 'ok', 'timeout': 3})
            el.inner_text.assert_called_once_with(timeout=3000.0)
            assert result['success'] is True

    def test_assert_text_without_timeout(self, mock_page):
        driver = KeywordDriver(mock_page)
        with patch('public.make_scripts.find_element') as mock_find:
            el = MagicMock()
            el.inner_text.return_value = 'ok'
            mock_find.return_value = el
            driver.execute_step({'keyword': 'assert_text', 'target': '#msg', 'value': 'ok'})
            el.inner_text.assert_called_once_with()


class TestRunRetry:
    def test_retry_succeeds_on_second_attempt(self, tmp_path, mock_page):
        """首次失败第二次成功 → 最终成功，message 含重试轨迹，仍只留一条记录"""
        f = _write_xlsx(tmp_path, ['keyword', 'target', 'value', 'retry'],
                        [['click', '#btn', '', 1]])
        driver = KeywordDriver(mock_page)
        with patch.object(KeywordDriver, 'execute_step',
                          side_effect=[{'success': False, 'message': 'click 执行失败: boom'},
                                       {'success': True, 'message': '点击 #btn'}]) as mock_exec:
            result = driver.run(f)
        assert mock_exec.call_count == 2
        assert len(result['results']) == 1
        assert result['results'][0]['success'] is True
        assert result['passed'] == 1 and result['failed'] == 0
        msg = result['results'][0]['message']
        assert '（第 1/2 次）' in msg
        assert '（第 2 次尝试）' in msg

    def test_retry_exhausted(self, tmp_path, mock_page):
        """重试耗尽仍失败 → 计入 failed，message 含每次（第 N/M 次）"""
        f = _write_xlsx(tmp_path, ['keyword', 'target', 'value', 'retry'],
                        [['click', '#btn', '', 2]])
        driver = KeywordDriver(mock_page)
        with patch.object(KeywordDriver, 'execute_step',
                          return_value={'success': False, 'message': 'click 执行失败: boom'}) as mock_exec:
            result = driver.run(f)
        assert mock_exec.call_count == 3  # 最多 retry+1 次尝试
        assert result['failed'] == 1
        assert result['results'][0]['success'] is False
        msg = result['results'][0]['message']
        assert '（第 1/3 次）' in msg
        assert '（第 2/3 次）' in msg
        assert '（第 3/3 次）' in msg

    def test_retry_zero_no_retry(self, tmp_path, mock_page):
        """retry=0 不重试，message 不追加尝试标注"""
        f = _write_xlsx(tmp_path, ['keyword', 'target', 'value', 'retry'],
                        [['click', '#btn', '', 0]])
        driver = KeywordDriver(mock_page)
        with patch.object(KeywordDriver, 'execute_step',
                          return_value={'success': False, 'message': 'click 执行失败: boom'}) as mock_exec:
            result = driver.run(f)
        assert mock_exec.call_count == 1
        assert result['results'][0]['message'] == 'click 执行失败: boom'

    def test_first_attempt_success_no_annotation(self, tmp_path, mock_page):
        """retry>0 但首次即成功 → message 保持原样"""
        f = _write_xlsx(tmp_path, ['keyword', 'target', 'value', 'retry'],
                        [['click', '#btn', '', 2]])
        driver = KeywordDriver(mock_page)
        with patch.object(KeywordDriver, 'execute_step',
                          return_value={'success': True, 'message': '点击 #btn'}) as mock_exec:
            result = driver.run(f)
        assert mock_exec.call_count == 1
        assert result['results'][0]['message'] == '点击 #btn'

    def test_failure_still_continues_next_row(self, tmp_path, mock_page):
        """重试耗尽仍失败 → 计入 failed，继续执行下一行（失败不中断现状保持）"""
        f = _write_xlsx(tmp_path, ['keyword', 'target', 'value', 'retry'],
                        [['click', '#btn', '', 1],
                         ['click', '#ok', '', 0]])
        driver = KeywordDriver(mock_page)
        with patch.object(KeywordDriver, 'execute_step',
                          side_effect=[{'success': False, 'message': 'click 执行失败: boom'},
                                       {'success': False, 'message': 'click 执行失败: boom'},
                                       {'success': True, 'message': '点击 #ok'}]) as mock_exec:
            result = driver.run(f)
        assert mock_exec.call_count == 3
        assert result['total'] == 2
        assert result['failed'] == 1 and result['passed'] == 1
        assert result['results'][1]['success'] is True

    def test_failure_row_captured_in_default_failure_mode(self, tmp_path, mock_page):
        """失败必截（默认 failure 模式）：失败行补现场图，成功行不多截"""
        f = _write_xlsx(tmp_path, ['keyword', 'target', 'value', 'retry'],
                        [['click', '#bad', '', 0],
                         ['click', '#ok', '', 0]])
        driver = KeywordDriver(mock_page, report_dir=tmp_path, run_id=1)
        with patch.object(KeywordDriver, 'execute_step',
                          side_effect=[{'success': False, 'message': 'click 执行失败: boom'},
                                       {'success': True, 'message': '点击 #ok'}]), \
                patch.object(KeywordDriver, '_capture', return_value='shot.png') as mock_cap:
            result = driver.run(f)
        # 仅失败行触发一次截图（fail_row2_click），成功行不截
        mock_cap.assert_called_once_with('fail_row2_click')
        assert result['results'][0]['screenshot'] == 'shot.png'
        assert result['results'][1]['screenshot'] is None

    def test_failure_row_no_capture_without_report_dir(self, tmp_path, mock_page):
        """无截图上下文（report_dir=None）：失败行截图 None，不报错不阻断"""
        f = _write_xlsx(tmp_path, ['keyword', 'target', 'value'],
                        [['click', '#bad', '']])
        driver = KeywordDriver(mock_page)  # 无 report_dir
        with patch.object(KeywordDriver, 'execute_step',
                          return_value={'success': False, 'message': 'click 执行失败: boom'}):
            result = driver.run(f)
        assert result['results'][0]['screenshot'] is None
        assert result['failed'] == 1
