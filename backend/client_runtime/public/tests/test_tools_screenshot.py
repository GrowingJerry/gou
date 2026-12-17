"""步骤与失败截图工具测试。"""
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from ..tools import FAILURE_SCREENSHOT_MAX, capture_failure_screenshot, capture_step_screenshot


@pytest.fixture
def report_dir(tmp_path):
    d = tmp_path / 'reports'
    d.mkdir()
    return d


def test_capture_success_with_run_id(report_dir):
    """正常截图：按 run_<id>/screenshots/ 组织目录"""
    page = MagicMock()
    result = capture_failure_screenshot(page, report_dir, 'step_1', 'run123')
    assert result is not None
    assert 'run_run123' in str(result)
    assert 'screenshots' in str(result)
    assert result.parent.exists()  # 目录已创建（MagicMock 不写盘，但路径与目录正确）
    page.screenshot.assert_called_once()


def test_capture_without_run_id(report_dir):
    """无 run_id 时使用 screenshots/ 根目录（不套 run_<id> 子目录）"""
    page = MagicMock()
    result = capture_failure_screenshot(page, report_dir, 'step_1')
    assert result is not None
    assert result.parent.name == 'screenshots'      # 直接落在 screenshots/ 下
    assert result.parent.parent == report_dir       # 不经过 run_<id> 子目录


def test_capture_exception_returns_none(report_dir):
    """截图失败返回 None（不抛异常）"""
    page = MagicMock()
    page.screenshot.side_effect = Exception('browser crashed')
    result = capture_failure_screenshot(page, report_dir, 'step_x')
    assert result is None


def test_capture_max_limit(report_dir):
    """达到 FAILURE_SCREENSHOT_MAX 上限时跳过"""
    page = MagicMock()
    shot_dir = report_dir / 'screenshots'
    shot_dir.mkdir(parents=True, exist_ok=True)
    for i in range(FAILURE_SCREENSHOT_MAX):
        (shot_dir / f'fake_{i}.png').write_bytes(b'x')

    result = capture_failure_screenshot(page, report_dir, 'step_y')
    assert result is None
    page.screenshot.assert_not_called()  # 上限后不再截图


def test_step_capture_waits_for_render_and_disables_animations(report_dir):
    page = MagicMock()

    result = capture_step_screenshot(page, report_dir, 'step_1', 'run123')

    assert result is not None
    page.wait_for_timeout.assert_called_once_with(200)
    page.screenshot.assert_called_once_with(
        path=str(result), full_page=True, animations='disabled')
