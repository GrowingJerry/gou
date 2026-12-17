"""HTMLReportGenerator 截图能力测试（1.10.1）。"""
import re
from pathlib import Path

import pytest

from ..html_runner import HTMLReportGenerator


@pytest.fixture
def report_dir(tmp_path):
    d = tmp_path / 'reports'
    d.mkdir()
    return d


def _make_fake_png(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'\x89PNG\r\n\x1a\n fake')
    return path


def test_generate_without_screenshots(report_dir):
    """无截图时报告正常生成，且不含截图区域"""
    gen = HTMLReportGenerator(report_dir=str(report_dir))
    html_path = gen.generate('case_a', total=1, passed=1, failed=0)
    content = Path(html_path).read_text(encoding='utf-8')
    assert '失败截图' not in content
    assert 'case_a' in content


def test_add_screenshot_with_path(report_dir):
    """添加截图（路径引用）后，报告含截图区域与相对路径"""
    gen = HTMLReportGenerator(report_dir=str(report_dir))
    shot_file = _make_fake_png(report_dir / 'run_run1' / 'screenshots' / 'fail_1.png')
    gen.add_screenshot('元素 X 失败', shot_file, inline=False)

    html_path = gen.generate('case_a', total=1, passed=0, failed=1)
    content = Path(html_path).read_text(encoding='utf-8')
    assert '失败截图' in content
    assert '元素 X 失败' in content
    assert ('run_run1/screenshots/fail_1.png' in content
            or 'run_run1\\screenshots\\fail_1.png' in content)


def test_add_screenshot_inline_base64(report_dir):
    """inline=True 时截图以 base64 内嵌"""
    gen = HTMLReportGenerator(report_dir=str(report_dir))
    shot_file = _make_fake_png(report_dir / 'run_run1' / 'screenshots' / 'fail_inline.png')
    gen.add_screenshot('内嵌截图', shot_file, inline=True)

    html_path = gen.generate('case_b', total=1, passed=0, failed=1)
    content = Path(html_path).read_text(encoding='utf-8')
    assert 'data:image/png;base64,' in content
    assert '内嵌截图' in content


def test_add_screenshot_inline_missing_file_fallback(report_dir):
    """inline 但文件不存在时降级为路径引用"""
    gen = HTMLReportGenerator(report_dir=str(report_dir))
    fake_path = report_dir / 'not_exists.png'
    gen.add_screenshot('不存在', fake_path, inline=True)
    assert gen.screenshots[0]['inline'] is False


def test_multiple_screenshots(report_dir):
    """多张截图全部渲染"""
    gen = HTMLReportGenerator(report_dir=str(report_dir))
    for i in range(3):
        f = _make_fake_png(report_dir / 'screenshots' / f'fail_{i}.png')
        gen.add_screenshot(f'失败 {i}', f)

    html_path = gen.generate('case_c', total=3, passed=0, failed=3)
    content = Path(html_path).read_text(encoding='utf-8')
    for i in range(3):
        assert f'失败 {i}' in content


def test_step_screenshot_column(report_dir):
    """步骤带截图 → 步骤表第 5 列渲染 base64 缩略图；不带 → '-'（A5）"""
    gen = HTMLReportGenerator(report_dir=str(report_dir))
    shot_file = _make_fake_png(report_dir / 'screenshots' / 'step_click.png')
    gen.add_step('click', '#btn', '成功', screenshot=str(shot_file))
    gen.add_step('open', 'https://x.com', '成功')

    html_path = gen.generate('case_d', total=2, passed=2, failed=0)
    content = Path(html_path).read_text(encoding='utf-8')
    assert '<th>截图</th>' in content
    assert 'data:image/png;base64,' in content  # 带图步骤内嵌
    assert '>-</td>' in content  # 无图步骤显示 '-'


def test_step_screenshot_missing_file_fallback(report_dir):
    """截图文件读不到时降级为 '-'（不炸报告生成）"""
    gen = HTMLReportGenerator(report_dir=str(report_dir))
    gen.add_step('click', '#btn', '成功', screenshot=str(report_dir / 'nope.png'))
    html_path = gen.generate('case_e', total=1, passed=1, failed=0)
    content = Path(html_path).read_text(encoding='utf-8')
    assert '>-</td>' in content


def test_assert_action_label_in_step_table(report_dir):
    """US-METRICS-03：操作列输出中文句式；未知动作原文（BR-10）"""
    gen = HTMLReportGenerator(report_dir=str(report_dir))
    gen.add_step('click', '#btn', '成功')
    gen.add_step('assert', 'css=.title', '成功: 期望包含「欢迎」，实际「欢迎回来」')
    gen.add_step('brand_new_action', '#x', '成功')

    html_path = gen.generate('case_f', total=3, passed=3, failed=0)
    content = Path(html_path).read_text(encoding='utf-8')
    assert '<td>点击「#btn」</td>' in content
    assert '<td>断言「css=.title」</td>' in content
    assert '<td>brand_new_action</td>' in content  # 未覆盖动作回退原文


def test_fail_step_row_highlighted(report_dir):
    """US-ASSERT-02：result 以「失败」开头的行 <tr class="fail"> 浅红底标红，成功行不带"""
    gen = HTMLReportGenerator(report_dir=str(report_dir))
    gen.add_step('click', '#btn', '成功')
    gen.add_step('assert', 'css=.title', '失败: 期望包含「欢迎」，实际「再见」')

    html_path = gen.generate('case_g', total=2, passed=1, failed=1)
    content = Path(html_path).read_text(encoding='utf-8')
    assert 'tr.fail td{background:#fef0f0;}' in content  # 浅红底样式
    rows = re.findall(r'<tr[^>]*>.*?</tr>', content)
    fail_rows = [r for r in rows if '失败: 期望包含' in r]
    ok_rows = [r for r in rows if '<td>成功</td>' in r]
    assert fail_rows and 'class="fail"' in fail_rows[0]
    assert ok_rows and 'class="fail"' not in ok_rows[0]


def test_assert_fail_row_screenshot_inline(report_dir):
    """US-ASSERT-02：assert 失败行截图单元格渲染 base64 缩略图（ASSERT-01 埋点失败必带截图）"""
    gen = HTMLReportGenerator(report_dir=str(report_dir))
    shot_file = _make_fake_png(report_dir / 'screenshots' / 'assert_fail.png')
    gen.add_step('assert', 'css=.title', '失败: 期望包含「欢迎」，实际「再见」',
                 screenshot=str(shot_file))

    html_path = gen.generate('case_h', total=1, passed=0, failed=1)
    content = Path(html_path).read_text(encoding='utf-8')
    assert '<td>断言「css=.title」</td>' in content
    assert 'class="fail"' in content
    assert 'data:image/png;base64,' in content
