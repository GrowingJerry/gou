"""US-FAULT-01 步骤级容错执行端测试。

覆盖：run_fault_step 纯语义（首过/重试转过/耗尽抛出/失败继续吞错+计数/超时注入恢复/
轨迹行文案/内层记录抑制/无 reporter 直跑）、execute_platform_case 集成（单跑失败继续
终态翻转+后续步骤照常/分层用例级重试/参数组逐组隔离/零回归）。
"""
from unittest.mock import MagicMock, patch

import pytest

from .. import tools
from ..tools import (
    _FAULT_DEFAULT_TIMEOUT_MS, _fault_failures, _LoggingLocator, execute_platform_case,
    run_fault_step,
)

import sys

# 被执行脚本体内 `from tools import run_fault_step` 走的是顶层 'tools' 模块名——
# 生产直跑模式靠 tools.py 尾部的 sys.modules.setdefault('tools', __main__)；
# pytest 下 tools 以 public.tools 名义导入，这里同样注册顶层别名，两条路径同一模块实例。
sys.modules.setdefault('tools', sys.modules[tools.__name__])


@pytest.fixture(autouse=True)
def _clean_fault_state():
    """每个用例前后复位容错全局（计数器/抑制位/报告器），防串扰。"""
    tools._reset_fault_failures()
    tools._FAULT_ACTIVE = False
    yield
    tools._reset_fault_failures()
    tools._FAULT_ACTIVE = False
    tools._set_active_reporter(None)
    tools._set_active_shotter(None)
    tools._set_active_run_id(None)


def _reporter():
    reporter = MagicMock(name='reporter')
    reporter.report_dir = 'reports'
    return reporter


# ========== run_fault_step 纯语义 ==========

def test_fault_success_first_attempt_returns_value():
    """首次成功：返回 fn() 结果，记一行「成功」（无尝试后缀）"""
    reporter = _reporter()
    tools._set_active_reporter(reporter)
    page = MagicMock(name='page')
    out = run_fault_step(page, lambda: 42, action='click', label='点击 #btn')
    assert out == 42
    reporter.add_step.assert_called_once()
    args = reporter.add_step.call_args[0]
    assert args[0] == 'click' and args[1] == '点击 #btn' and args[2] == '成功'
    # 无 timeout → 不碰默认超时
    page.set_default_timeout.assert_not_called()


def test_fault_retry_succeeds_on_second_attempt():
    """重试转过：失败行带（第 1/2 次）、成功行带（第 2 次尝试），以最后一次结果为准"""
    reporter = _reporter()
    tools._set_active_reporter(reporter)
    calls = {'n': 0}

    def flaky():
        calls['n'] += 1
        if calls['n'] == 1:
            raise RuntimeError('抖动')
        return 'ok'

    with patch('public.tools.capture_step_screenshot', return_value=None):
        out = run_fault_step(MagicMock(), flaky, action='click', label='点击 #x', retry=2)
    assert out == 'ok'
    rows = [c[0] for c in reporter.add_step.call_args_list]
    assert len(rows) == 2
    assert rows[0][2].startswith('失败（第 1/3 次）')  # retry=2 → 共 3 次尝试
    assert rows[1][2] == '成功（第 2 次尝试）'


def test_fault_exhaustion_raises_last_error():
    """耗尽且不继续：抛末次异常（现状失败语义），轨迹 3 行"""
    reporter = _reporter()
    tools._set_active_reporter(reporter)

    def always_fail():
        raise ValueError('炸了')

    with patch('public.tools.capture_step_screenshot', return_value=None):
        with pytest.raises(ValueError, match='炸了'):
            run_fault_step(MagicMock(), always_fail, action='click', label='点击 #x', retry=2)
    rows = [c[0][2] for c in reporter.add_step.call_args_list]
    assert [r[:9] for r in rows] == ['失败（第 1/3 次）'[:9], '失败（第 2/3 次）'[:9], '失败（第 3/3 次）'[:9]]
    assert _fault_failures() == []  # 未配置继续 → 不计数（异常上抛走现状）


def test_fault_continue_on_fail_swallows_and_counts():
    """失败继续：耗尽 → 返回 None + 末行「失败-已继续」+ 计入 _FAULT_FAILURES"""
    reporter = _reporter()
    tools._set_active_reporter(reporter)

    def always_fail():
        raise ValueError('炸了')

    with patch('public.tools.capture_step_screenshot', return_value=None):
        out = run_fault_step(MagicMock(), always_fail, action='assert_text',
                             label='文本断言 css selector=#r', retry=1, continue_on_fail=True)
    assert out is None
    assert _fault_failures() == ['文本断言 css selector=#r']
    last = reporter.add_step.call_args_list[-1][0]
    assert last[2].startswith('失败-已继续（重试 2 次耗尽）')


def test_fault_timeout_injected_and_restored():
    """超时收窄：尝试前 set_default_timeout/set_default_navigation_timeout（秒→毫秒），
    finally 恢复 30s 基线（含异常路径）"""
    page = MagicMock(name='page')
    run_fault_step(page, lambda: None, action='open', label='打开URL http://x', timeout=10)
    page.set_default_timeout.assert_any_call(10000.0)
    page.set_default_navigation_timeout.assert_any_call(10000.0)
    # 恢复在最后（finally）
    assert page.set_default_timeout.call_args_list[-1][0][0] == _FAULT_DEFAULT_TIMEOUT_MS
    assert page.set_default_navigation_timeout.call_args_list[-1][0][0] == _FAULT_DEFAULT_TIMEOUT_MS

    page2 = MagicMock(name='page2')
    with patch('public.tools.capture_step_screenshot', return_value=None):
        with pytest.raises(RuntimeError):
            run_fault_step(page2, lambda: (_ for _ in ()).throw(RuntimeError('x')), timeout=2)
    assert page2.set_default_timeout.call_args_list[-1][0][0] == _FAULT_DEFAULT_TIMEOUT_MS


def test_fault_inner_logging_suppressed():
    """内层记录抑制：_FAULT_ACTIVE 置位期间 _LoggingLocator 不记行（包装内每步每尝试
    只由 run_fault_step 记一行）；复位后恢复记录"""
    reporter = _reporter()
    loc = MagicMock(name='locator')
    proxy = _LoggingLocator(loc, 'css selector=#x', reporter)
    tools._FAULT_ACTIVE = True
    proxy.click()
    reporter.add_step.assert_not_called()
    tools._FAULT_ACTIVE = False
    proxy.click()
    reporter.add_step.assert_called_once()


def test_fault_works_without_reporter():
    """独立直跑（无活动报告器）：语义不变、不因记录缺失炸"""
    tools._set_active_reporter(None)
    assert run_fault_step(MagicMock(), lambda: 'v') == 'v'
    with pytest.raises(ValueError):
        run_fault_step(MagicMock(), lambda: (_ for _ in ()).throw(ValueError('e')), retry=1)
    assert run_fault_step(MagicMock(), lambda: (_ for _ in ()).throw(ValueError('e')),
                          continue_on_fail=True) is None
    assert len(_fault_failures()) == 1


# ========== execute_platform_case 集成 ==========

def _mock_browser_stack():
    mock_page = MagicMock(name='page')
    pw_ctx = MagicMock(name='playwright_ctx')
    pw_ctx.__enter__.return_value.chromium.launch.return_value = MagicMock(name='browser')
    return pw_ctx, mock_page


def _write_script(tmp_path, body: str) -> str:
    script = tmp_path / 'uploaded_case.py'
    script.write_text(body, encoding='utf-8')
    return str(script)


def _cfg(script_path, run_id=99, host='', retry=1):
    return {
        'server': 'http://test.com', 'token': 't', 'case_id': 1,
        'run_id': run_id, 'script': script_path,
        'host': host, 'retry': retry, 'local': False,
    }


def _mock_client(data_sheet=None):
    client = MagicMock(name='PlatformClient')
    client.get_case_data_sheet.return_value = data_sheet or []
    client.get_case_secrets.return_value = {}
    return client


def test_single_run_continue_on_fail_marks_failed_but_executes_rest(tmp_path):
    """AC-4：失败继续步骤失败后后续步骤照常执行，用例终态仍计失败（ execute_script
    行带「N 个步骤失败已继续」）"""
    script = _write_script(tmp_path, """
from pathlib import Path
from tools import run_fault_step

def run(page):
    run_fault_step(page, lambda: (_ for _ in ()).throw(ValueError('定位不到')),
                   action='click', label='点击 #bad', retry=1, continue_on_fail=True)
    Path(__file__).parent.joinpath('.after_marker').write_text('reached')
    return True
""")
    pw_ctx, mock_page = _mock_browser_stack()
    client = _mock_client()

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page), \
            patch('public.tools.capture_step_screenshot', return_value=None), \
            patch('public.tools._capture_and_register_failure'):
        summary = execute_platform_case(_cfg(script), client)

    assert summary == {'total': 1, 'passed': 0, 'failed': 1}  # 失败继续仍计失败
    assert (tmp_path / '.after_marker').exists()  # 后续步骤照常执行
    html = client.report_result.call_args[0][1]['html_content']
    assert '失败-已继续' in html
    assert '1 个步骤失败已继续' in html


def test_single_run_layered_case_retry_with_fault(tmp_path):
    """BR-5 分层：步骤失败继续 → 用例判失败 → 用例级 retry=2 整跑两次（步骤重试与
    用例重试不叠加重复——每轮 _FAULT_FAILURES 清零）"""
    script = _write_script(tmp_path, """
from pathlib import Path
from tools import run_fault_step

def run(page):
    p = Path(__file__).parent / '.rounds'
    n = int(p.read_text()) if p.exists() else 0
    p.write_text(str(n + 1))
    run_fault_step(page, lambda: (_ for _ in ()).throw(ValueError('x')),
                   action='click', label='点击 #bad', continue_on_fail=True)
    return True
""")
    pw_ctx, mock_page = _mock_browser_stack()
    client = _mock_client()

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page), \
            patch('public.tools.capture_step_screenshot', return_value=None), \
            patch('public.tools._capture_and_register_failure'):
        summary = execute_platform_case(_cfg(script, retry=2), client)

    assert summary == {'total': 1, 'passed': 0, 'failed': 1}
    assert (tmp_path / '.rounds').read_text() == '2'  # 用例级整跑两轮
    html = client.report_result.call_args[0][1]['html_content']
    assert html.count('失败-已继续') == 2  # 每轮各一条（计数器逐轮清零，不叠加）


def test_param_groups_fault_counter_isolated_per_group(tmp_path):
    """参数组路径：失败继续组判 failed，后续组不受影响（_FAULT_FAILURES 逐组清零）"""
    script = _write_script(tmp_path, """
from tools import run_fault_step

def run(page):
    v = '{{param.模式}}'
    if v == '坏':
        run_fault_step(page, lambda: (_ for _ in ()).throw(ValueError('组内失败')),
                       action='click', label='点击 #bad', continue_on_fail=True)
    return True
""")
    pw_ctx, first_page = _mock_browser_stack()
    client = _mock_client([{'模式': '坏'}, {'模式': '好'}])

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', side_effect=[first_page, MagicMock(), MagicMock()]), \
            patch('public.tools.capture_step_screenshot', return_value=None), \
            patch('public.tools._capture_and_register_failure'):
        summary = execute_platform_case(_cfg(script), client)

    assert summary == {'total': 2, 'passed': 1, 'failed': 1}
    html = client.report_result.call_args[0][1]['html_content']
    assert '失败-已继续' in html
    assert '1 个步骤失败已继续' in html
    assert '第 2 组' in html and '通过' in html


def test_fault_zero_regression_no_fault_script(tmp_path):
    """零回归：无容错脚本产物/行为不变（html 无容错痕迹，单跑照旧通过）"""
    script = _write_script(tmp_path, 'def run(page):\n    return True\n')
    pw_ctx, mock_page = _mock_browser_stack()
    client = _mock_client()

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page):
        summary = execute_platform_case(_cfg(script), client)

    assert summary == {'total': 1, 'passed': 1, 'failed': 0}
    html = client.report_result.call_args[0][1]['html_content']
    assert '失败-已继续' not in html


def test_xlsx_failed_row_prefixed_for_red_mark(tmp_path):
    """xlsx 分支补齐：success=False 的关键字行映射进步骤表时统一「失败」前缀
    （ok 派生/HTML 红行/time line 失败态都靠此前缀；成功行原样不动）；
    失败行截图同步入底部「截图记录」专区（base64 内嵌）"""
    shot = tmp_path / 'fail_shot.png'
    shot.write_bytes(b'\x89PNG-fake')  # add_screenshot inline 只按字节读取，无需真图片
    pw_ctx, mock_page = _mock_browser_stack()
    client = _mock_client()
    fake_result = {'total': 2, 'passed': 1, 'failed': 1,
                   'results': [
                       {'step': {'keyword': 'click', 'target': '#bad', 'row': 2},
                        'success': False, 'message': 'click 执行失败: boom（第 1/2 次）',
                        'screenshot': str(shot)},
                       {'step': {'keyword': 'open', 'target': 'https://x', 'row': 1},
                        'success': True, 'message': '打开 https://x'},
                   ]}

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page), \
            patch('public.tools.run_keyword_case', return_value=fake_result):
        summary = execute_platform_case(_cfg(str(tmp_path / 'case.xlsx')), client)

    assert summary == {'total': 2, 'passed': 1, 'failed': 1}
    html = client.report_result.call_args[0][1]['html_content']
    assert '失败: click 执行失败: boom（第 1/2 次）' in html
    assert 'class="fail"' in html  # 失败行标红
    assert '打开 https://x' in html
    # 底部「截图记录」专区：失败行截图入区（base64 内嵌），成功行不入
    assert '截图记录（含失败截图）' in html
    assert 'click #bad（Excel 第 2 行）' in html
    assert '打开 https://x（' not in html
