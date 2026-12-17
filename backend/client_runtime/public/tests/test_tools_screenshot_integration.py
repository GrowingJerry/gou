"""_capture_and_register_failure 集成测试（1.10.2）。"""
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from ..tools import _capture_and_register_failure


def _fake_screenshot(path, **kwargs):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(b'\x89PNG fake')


def test_capture_register_success(tmp_path):
    """正常截图 + 注册到报告（label 含错误类型，默认 inline=True）"""
    page = MagicMock()
    page.screenshot.side_effect = _fake_screenshot
    html_gen = MagicMock()

    _capture_and_register_failure(
        page, html_gen, tmp_path, run_id='r1',
        step_name='case_1_failed', error=AssertionError('期望 X 实际 Y'))

    html_gen.add_screenshot.assert_called_once()
    args, kwargs = html_gen.add_screenshot.call_args
    assert 'AssertionError' in args[0]          # label 含错误类型
    assert kwargs.get('inline') is True          # 默认内嵌


def test_capture_register_page_none(tmp_path):
    """page 为 None 时安全返回，不抛异常、不注册"""
    html_gen = MagicMock()
    _capture_and_register_failure(
        None, html_gen, tmp_path, run_id='r1', step_name='x', error=Exception('x'))
    html_gen.add_screenshot.assert_not_called()


def test_capture_register_screenshot_fails(tmp_path):
    """截图失败不影响主流程（不抛异常、不注册）"""
    page = MagicMock()
    page.screenshot.side_effect = Exception('browser crashed')
    html_gen = MagicMock()
    _capture_and_register_failure(
        page, html_gen, tmp_path, run_id='r1', step_name='x', error=Exception('x'))
    html_gen.add_screenshot.assert_not_called()


def test_capture_register_no_run_id(tmp_path):
    """无 run_id 时截图落 screenshots/ 根目录"""
    page = MagicMock()
    page.screenshot.side_effect = _fake_screenshot
    html_gen = MagicMock()
    _capture_and_register_failure(
        page, html_gen, tmp_path, run_id=None, step_name='x', error=Exception('x'))
    html_gen.add_screenshot.assert_called_once()
    shot_dir = tmp_path / 'screenshots'
    assert shot_dir.exists()
    assert list(shot_dir.glob('*.png'))
