"""#91-C 截图同画面分组与 HTML 报告折叠渲染测试（客户端侧）。"""
import os
from pathlib import Path

import pytest

from ..html_runner import HTMLReportGenerator
from .. import shot_group
from ..shot_group import (
    file_md5, group_same_shots, reset_cache_for_tests,
)


def _step(seq, result='成功', screenshot='', ok=True):
    return {'seq': seq, 'action': 'click', 'target': f'#t{seq}',
            'result': result, 'ok': ok, 'screenshot': str(screenshot),
            'time': '10:00:0%d' % (seq % 10)}


def _fake_digest(mapping):
    return lambda path: mapping.get(str(path))


@pytest.fixture(autouse=True)
def _clear_cache():
    reset_cache_for_tests()
    yield
    reset_cache_for_tests()


# ---------------- 纯函数规则 ----------------

def test_adjacent_success_same_hash_forms_group():
    steps = [_step(i, screenshot=f'/{i}.png') for i in (1, 2, 3)]
    out = group_same_shots(steps, digest=lambda p: 'same')
    assert out[0]['group'] == {'head': True, 'size': 3, 'start': 1, 'end': 3}
    assert out[1]['group']['head'] is False
    assert out[2]['group']['head'] is False
    assert 'group' not in steps[0]  # 不修改入参


def test_failure_breaks_group_and_never_grouped():
    steps = [_step(1, screenshot='/a'), _step(2, screenshot='/b'),
             _step(3, result='失败：x', screenshot='/c', ok=False),
             _step(4, screenshot='/d'), _step(5, screenshot='/e')]
    out = group_same_shots(steps, digest=lambda p: 'same')
    assert out[0]['group']['size'] == 2
    assert 'group' not in out[2]
    assert out[3]['group'] == {'head': True, 'size': 2, 'start': 4, 'end': 5}


def test_continued_failure_breaks_group():
    steps = [_step(1, screenshot='/a'), _step(2, screenshot='/b'),
             _step(3, result='失败-已继续：x', screenshot='/c'),
             _step(4, screenshot='/d'), _step(5, screenshot='/e')]
    out = group_same_shots(steps, digest=lambda p: 'same')
    assert out[0]['group']['size'] == 2
    assert 'group' not in out[2]
    assert out[3]['group']['size'] == 2


def test_hash_drift_not_grouped():
    steps = [_step(1, screenshot='/a'), _step(2, screenshot='/b')]
    out = group_same_shots(steps, digest=_fake_digest({'/a': 'h1', '/b': 'h2'}))
    assert all('group' not in step for step in out)


def test_no_screenshot_between_does_not_break_group():
    steps = [_step(1, screenshot='/a'), _step(2, screenshot=''),
             _step(3, screenshot='/c')]
    out = group_same_shots(steps, digest=lambda p: 'same')
    assert out[0]['group'] == {'head': True, 'size': 2, 'start': 1, 'end': 3}
    assert 'group' not in out[1]
    assert out[2]['group']['head'] is False


def test_single_step_has_no_group():
    out = group_same_shots([_step(1, screenshot='/a')], digest=lambda p: 'same')
    assert 'group' not in out[0]


def test_size_one_not_marked():
    steps = [_step(1, screenshot='/a'), _step(2, screenshot='/b'),
             _step(3, screenshot='/c')]
    out = group_same_shots(steps, digest=_fake_digest({'/a': 'h1', '/b': 'h1', '/c': 'h2'}))
    assert out[0]['group']['size'] == 2
    assert 'group' not in out[2]


# ---------------- md5 缓存 ----------------

def test_file_md5_missing_returns_none(tmp_path):
    assert file_md5(tmp_path / 'nope.png') is None
    assert file_md5('') is None


def test_file_md5_cache_and_mtime(tmp_path, monkeypatch):
    shot = tmp_path / 'a.png'
    shot.write_bytes(b'abc')
    calls = []
    real_read = shot_group._read_file

    def counting(path):
        calls.append(path)
        return real_read(path)

    monkeypatch.setattr(shot_group, '_read_file', counting)
    first = file_md5(shot)
    second = file_md5(shot)
    assert first == second
    assert len(calls) == 1  # 同 路径+mtime+大小 命中缓存
    os.utime(shot, (shot.stat().st_atime, shot.stat().st_mtime + 10))
    file_md5(shot)
    assert len(calls) == 2  # mtime 变化重算


# ---------------- HTML 报告渲染 ----------------

def _make_png(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'\x89PNG\r\n\x1a\n same')
    return path


@pytest.fixture
def report_dir(tmp_path):
    d = tmp_path / 'reports'
    d.mkdir()
    return d


def test_html_report_renders_group_badge_and_same_shot(report_dir):
    shot = _make_png(report_dir / 's1.png')
    gen = HTMLReportGenerator(str(report_dir), run_id=1)
    for i in range(3):
        gen.add_step('click', f'#b{i}', '成功', screenshot=str(shot))
    gen.add_step('click', '#bad', '失败：找不到元素', screenshot=str(shot))
    path = Path(gen.generate('c', 4, 3, 1))
    html = path.read_text(encoding='utf-8')
    assert '步骤 1-3 同画面（3 步）' in html
    assert html.count('同上 ⤴') == 2          # 组内非首行折叠
    assert html.count('<img src="data:image/png;base64,') == 2  # 组头 + 失败行
    assert 'tr class="fail"' in html          # 失败行独立红显


def test_html_report_all_unique_stays_plain(report_dir):
    gen = HTMLReportGenerator(str(report_dir), run_id=2)
    for i in range(3):
        gen.add_step('click', f'#b{i}', '成功', screenshot=None)
    html = Path(gen.generate('c', 3, 3, 0)).read_text(encoding='utf-8')
    assert 'group-badge' not in html
    assert '同上' not in html
