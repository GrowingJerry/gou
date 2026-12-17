"""US-VERIFY-01 试跑步骤流落盘测试（html_runner steps.jsonl）。"""
import json
from pathlib import Path

from ..html_runner import HTMLReportGenerator, source_step


def test_add_step_writes_jsonl_with_run_id(tmp_path):
    gen = HTMLReportGenerator(report_dir=str(tmp_path), run_id=42)
    gen.add_step('open', 'https://e.com', '成功')
    gen.add_step('click', '#btn', '失败: Timeout', screenshot='/tmp/x.png')
    path = tmp_path / 'run_42' / 'steps.jsonl'
    assert path.exists()
    lines = path.read_text(encoding='utf-8').splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first['seq'] == 1 and first['ok'] is True and first['action'] == 'open'
    second = json.loads(lines[1])
    assert second['ok'] is False and second['screenshot'] == '/tmp/x.png'


def test_source_identity_is_additive_and_scoped(tmp_path):
    gen = HTMLReportGenerator(report_dir=str(tmp_path), run_id=42)
    for index in range(7):
        gen.add_step('open', f'https://e.com/{index}', '成功')
    with source_step(123, 12):
        gen.add_step('assert_title', 'expected title', '失败: unexpected')
    gen.add_step('execute_script', 'recorded.py', '失败: stopped')

    rows = [json.loads(line) for line in (tmp_path / 'run_42' / 'steps.jsonl').read_text(encoding='utf-8').splitlines()]
    assert rows[7]['seq'] == 8
    assert rows[7]['source_step_id'] == 123
    assert rows[7]['source_step_seq'] == 12
    assert all('source_step_seq' not in row for row in rows[:7])
    assert 'source_step_seq' not in rows[8]


def test_add_step_no_run_id_skips_jsonl(tmp_path):
    gen = HTMLReportGenerator(report_dir=str(tmp_path))
    gen.add_step('open', 'https://e.com', '成功')
    assert not list(tmp_path.glob('run_*/steps.jsonl'))  # 本地调试不落盘


def test_jsonl_failure_does_not_break_add_step(tmp_path):
    gen = HTMLReportGenerator(report_dir=str(tmp_path), run_id=43)
    # 人为制造落盘失败：run_43 是文件不是目录
    (tmp_path / 'run_43').write_text('block')
    gen.add_step('open', 'https://e.com', '成功')  # 不抛异常
    assert len(gen.steps) == 1  # 内存步骤照常
