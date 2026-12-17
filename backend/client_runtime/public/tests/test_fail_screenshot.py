"""#116 失败截图文件名回传（error_info.fail_screenshot）。

覆盖：_capture_and_register_failure 返回文件名（空串边界）、_build_error_info
键写入规则、run_keyword_case 首失败行截图选择（含无图失败行跳过）、
execute_platform_case 两条路径 payload 带键（.py 兜底图 / xlsx 首失败行优先）。
"""
import sys
from unittest.mock import MagicMock, patch

from .. import tools
from ..tools import (
    _build_error_info,
    _capture_and_register_failure,
    execute_platform_case,
    run_keyword_case,
)

# 同 test_fault01_executor：被执行脚本内 `from tools import ...` 走顶层别名
sys.modules.setdefault('tools', sys.modules[tools.__name__])


# ========== _capture_and_register_failure ==========

def test_capture_returns_filename_on_success():
    """截图成功：返回纯文件名（不含目录），并注册到报告"""
    html_gen = MagicMock(name='html_gen')
    with patch('public.tools.capture_failure_screenshot',
               return_value='/x/run_9/screenshots/fail_001.png') as cap:
        name = _capture_and_register_failure(
            page=MagicMock(), html_gen=html_gen, report_dir='/x',
            run_id=9, step_name='case_1', error=ValueError('炸了'))
    assert name == 'fail_001.png'
    html_gen.add_screenshot.assert_called_once()
    assert cap.call_args[1]['run_id'] == 9


def test_capture_returns_empty_without_page_or_gen():
    """page/html_gen 缺一直接空串（不截图）"""
    assert _capture_and_register_failure(
        page=None, html_gen=MagicMock(), report_dir='/x',
        run_id=9, step_name='s', error=ValueError('x')) == ''
    assert _capture_and_register_failure(
        page=MagicMock(), html_gen=None, report_dir='/x',
        run_id=9, step_name='s', error=ValueError('x')) == ''


def test_capture_returns_empty_when_screenshot_failed():
    """截图未产出（capture 返回 None）→ 空串不注册"""
    html_gen = MagicMock(name='html_gen')
    with patch('public.tools.capture_failure_screenshot', return_value=None):
        name = _capture_and_register_failure(
            page=MagicMock(), html_gen=html_gen, report_dir='/x',
            run_id=9, step_name='s', error=ValueError('x'))
    assert name == ''
    html_gen.add_screenshot.assert_not_called()


# ========== _build_error_info ==========

def test_build_error_info_includes_fail_screenshot_when_present():
    """有文件名 → error_info 带 fail_screenshot 键"""
    info = _build_error_info(reporter=None, last_error=ValueError('断言不符'),
                             fail_screenshot='fail_001.png')
    assert info['fail_screenshot'] == 'fail_001.png'
    assert info['message'] == '断言不符'


def test_build_error_info_omits_fail_screenshot_when_empty():
    """空文件名（老客户端/截图失败）→ 不带键，其余字段不变"""
    info = _build_error_info(reporter=None, last_error=ValueError('断言不符'))
    assert 'fail_screenshot' not in info
    assert info['message'] == '断言不符'


# ========== run_keyword_case 首失败行截图选择 ==========

def _mock_keyword_driver(summary):
    driver_cls = MagicMock(name='KeywordDriver')
    driver_cls.return_value.run.return_value = summary
    return patch('public.make_scripts.KeywordDriver', driver_cls, create=True)


def test_keyword_case_picks_first_failed_row_screenshot():
    """首条失败行截图 basename 胜出；无图失败行跳过继续找"""
    summary = {
        'total': 3, 'passed': 1, 'failed': 2,
        'results': [
            {'step': {'keyword': '点击', 'target': 'a', 'row': 2}, 'success': True,
             'message': 'ok', 'screenshot': None},
            {'step': {'keyword': '点击', 'target': 'b', 'row': 3}, 'success': False,
             'message': 'x', 'screenshot': None},
            {'step': {'keyword': '输入', 'target': 'c', 'row': 4}, 'success': False,
             'message': 'y', 'screenshot': 'reports/run_9/screenshots/fail_row4.png'},
        ],
    }
    with _mock_keyword_driver(summary):
        out = run_keyword_case(MagicMock(), 'case.xlsx', run_id=9)
    assert out['fail_screenshot'] == 'fail_row4.png'


def test_keyword_case_empty_when_all_passed():
    """全通过 → 空串（通过行无图）"""
    summary = {
        'total': 1, 'passed': 1, 'failed': 0,
        'results': [{'step': {'keyword': '点击', 'target': 'a', 'row': 2}, 'success': True,
                     'message': 'ok', 'screenshot': None}],
    }
    with _mock_keyword_driver(summary):
        out = run_keyword_case(MagicMock(), 'case.xlsx', run_id=9)
    assert out['fail_screenshot'] == ''


# ========== execute_platform_case payload ==========

def _mock_browser_stack():
    mock_page = MagicMock(name='page')
    pw_ctx = MagicMock(name='playwright_ctx')
    pw_ctx.__enter__.return_value.chromium.launch.return_value = MagicMock(name='browser')
    return pw_ctx, mock_page


def _cfg(script_path, run_id=99):
    return {
        'server': 'http://test.com', 'token': 't', 'case_id': 1,
        'run_id': run_id, 'script': script_path,
        'host': '', 'retry': 1, 'local': False,
    }


def _mock_client():
    client = MagicMock(name='PlatformClient')
    client.get_case_data_sheet.return_value = []
    client.get_case_secrets.return_value = {}
    return client


def test_py_path_payload_carries_fail_screenshot(tmp_path):
    """.py 失败：末态兜底截图文件名随 error_info 回传"""
    script = tmp_path / 'case.py'
    script.write_text("def run(page):\n    raise ValueError('炸了')\n", encoding='utf-8')
    pw_ctx, mock_page = _mock_browser_stack()
    client = _mock_client()

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page), \
            patch('public.tools.capture_step_screenshot', return_value=None), \
            patch('public.tools._capture_and_register_failure', return_value='fail_end.png'):
        summary = execute_platform_case(_cfg(str(script)), client)

    assert summary['failed'] == 1
    payload = client.report_result.call_args[0][1]
    assert payload['error_info']['fail_screenshot'] == 'fail_end.png'


def test_xlsx_path_first_failed_row_wins_over_fallback(tmp_path):
    """xlsx 失败：error_info.fail_screenshot 取首失败行截图（优先于 .py 末态兜底）"""
    script = tmp_path / 'case.xlsx'
    script.write_bytes(b'fake-xlsx')
    pw_ctx, mock_page = _mock_browser_stack()
    client = _mock_client()
    keyword_summary = {
        'total': 1, 'passed': 0, 'failed': 1, 'fail_screenshot': 'fail_row2.png',
        'results': [{'step': {'keyword': '点击', 'target': 'a', 'row': 2},
                     'success': False, 'message': '点击 执行失败', 'screenshot': None}],
    }

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page), \
            patch('public.tools.capture_step_screenshot', return_value=None), \
            patch('public.tools.run_keyword_case', return_value=keyword_summary), \
            patch('public.tools._capture_and_register_failure',
                  return_value='fail_end.png') as fallback:
        summary = execute_platform_case(_cfg(str(script)), client)

    assert summary['failed'] == 1
    payload = client.report_result.call_args[0][1]
    assert payload['error_info']['fail_screenshot'] == 'fail_row2.png'
    fallback.assert_not_called()  # xlsx 路径不走 .py 末态兜底截图


def test_passed_case_payload_without_error_info(tmp_path):
    """通过用例：payload 无 error_info（零回归）"""
    script = tmp_path / 'case.py'
    script.write_text("def run(page):\n    return True\n", encoding='utf-8')
    pw_ctx, mock_page = _mock_browser_stack()
    client = _mock_client()

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page), \
            patch('public.tools.capture_step_screenshot', return_value=None), \
            patch('public.tools._capture_and_register_failure') as cap:
        summary = execute_platform_case(_cfg(str(script)), client)

    assert summary['passed'] == 1
    payload = client.report_result.call_args[0][1]
    assert 'error_info' not in payload
    cap.assert_not_called()
