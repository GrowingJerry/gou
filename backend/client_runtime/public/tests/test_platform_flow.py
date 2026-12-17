"""平台模式主流程测试（P4-L1）：execute_platform_case 执行→报告→回传。"""
from unittest.mock import MagicMock, patch

from ..tools import execute_platform_case


def _mock_browser_stack():
    """mock sync_playwright 上下文 + create_page 返回假 page。"""
    mock_page = MagicMock(name='page')
    pw_ctx = MagicMock(name='playwright_ctx')
    pw_ctx.__enter__.return_value.chromium.launch.return_value = MagicMock(name='browser')
    return pw_ctx, mock_page


def _write_script(tmp_path, body: str) -> str:
    script = tmp_path / 'uploaded_case.py'
    script.write_text(body, encoding='utf-8')
    return str(script)


def _cfg(script_path, run_id=99):
    return {
        'server': 'http://test.com', 'token': 't', 'case_id': 1,
        'run_id': run_id, 'script': script_path,
        'host': '', 'retry': 1, 'local': False,
    }


def test_execute_py_script_success_reports_result(tmp_path):
    """.py 脚本通过：total=1 passed=1，回传含 html_content"""
    script = _write_script(tmp_path, 'def run(page):\n    return True\n')
    pw_ctx, mock_page = _mock_browser_stack()
    client = MagicMock(name='PlatformClient')

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page):
        summary = execute_platform_case(_cfg(script), client)

    assert summary == {'total': 1, 'passed': 1, 'failed': 0}
    client.report_result.assert_called_once()
    run_id, payload = client.report_result.call_args[0]
    assert run_id == 99
    assert payload['total'] == 1 and payload['passed'] == 1 and payload['failed'] == 0
    assert '<html' in payload['html_content'].lower()


def test_execute_py_script_exception_marks_failed(tmp_path):
    """.py 脚本抛异常：failed=1，回传失败"""
    script = _write_script(tmp_path, "def run(page):\n    raise RuntimeError('元素找不到')\n")
    pw_ctx, mock_page = _mock_browser_stack()
    client = MagicMock(name='PlatformClient')

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page):
        summary = execute_platform_case(_cfg(script), client)

    assert summary == {'total': 1, 'passed': 0, 'failed': 1}
    payload = client.report_result.call_args[0][1]
    assert payload['failed'] == 1


def test_execute_py_script_false_return_counts_failed(tmp_path):
    """.py 脚本返回 False：按失败计"""
    script = _write_script(tmp_path, 'def run(page):\n    return False\n')
    pw_ctx, mock_page = _mock_browser_stack()
    client = MagicMock(name='PlatformClient')

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page):
        summary = execute_platform_case(_cfg(script), client)

    assert summary['failed'] == 1


def test_execute_py_script_retry_success_on_second_attempt(tmp_path):
    """retry=2：第一次失败第二次成功 → passed=1（计数经文件持久化，抗模块重载）"""
    script = _write_script(tmp_path, """
from pathlib import Path
_counter = Path(__file__).parent / '.retry_counter'
_n = int(_counter.read_text()) if _counter.exists() else 0
_counter.write_text(str(_n + 1))
def run(page):
    if _n < 1:
        raise RuntimeError('抖动')
    return True
""")
    pw_ctx, mock_page = _mock_browser_stack()
    client = MagicMock(name='PlatformClient')
    cfg = _cfg(script)
    cfg['retry'] = 2

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page):
        summary = execute_platform_case(cfg, client)

    assert summary == {'total': 1, 'passed': 1, 'failed': 0}


def test_execute_xlsx_delegates_keyword_engine(tmp_path):
    """.xlsx 路径分派给 run_keyword_case，步骤写入报告"""
    pw_ctx, mock_page = _mock_browser_stack()
    client = MagicMock(name='PlatformClient')
    fake_result = {'total': 3, 'passed': 2, 'failed': 1,
                   'results': [{'step': {'keyword': 'click', 'target': '#btn'},
                                'success': True, 'message': '通过'}]}

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page), \
            patch('public.tools.run_keyword_case', return_value=fake_result) as mock_kw:
        summary = execute_platform_case(_cfg(str(tmp_path / 'case.xlsx')), client)

    mock_kw.assert_called_once()
    assert summary == {'total': 3, 'passed': 2, 'failed': 1}
    payload = client.report_result.call_args[0][1]
    assert payload['failed'] == 1
    assert '点击「#btn」' in payload['html_content']


def test_execute_with_healing_passes_run_id_to_self_heal():
    """execute_case_with_healing：回写时透传 run_id 到 self_heal（审计关联）"""
    from ..tools import execute_case_with_healing

    mock_page = MagicMock(name='page')
    mock_page.locator.side_effect = Exception('定位失败')  # 原定位必败，触发自愈
    client = MagicMock(name='PlatformClient')
    client.get_element.return_value = {'tag_html': '<button id="login">Login</button>'}

    with patch('public.tools.heal_element', return_value={
            'healed': True, 'confidence': 0.9,
            'new_method': 'css selector', 'new_value': '#login-btn'}):
        # 重试的新定位：第二次 locator 调用返回可点击 mock
        mock_page.locator.side_effect = None
        mock_page.locator.return_value = MagicMock(name='locator')
        # 第一次调用（原定位）需抛异常——用 side_effect 序列区分
        mock_page.locator.side_effect = [Exception('定位失败'), mock_page.locator.return_value]
        result = execute_case_with_healing(
            mock_page, case_id=1, platform_client=client, element_id=7,
            original_method='xpath', original_value="//button[@id='login']",
            run_id=42)

    assert result['success'] is True
    client.self_heal.assert_called_once()
    assert client.self_heal.call_args.kwargs['run_id'] == 42


def test_invoke_user_script_multi_param_injection(tmp_path):
    """多参脚本 run(page, client, run_id, case_id)：按名注入上下文"""
    script = _write_script(tmp_path, """
captured = {}
def run(page, client, run_id, case_id):
    captured['client'] = client
    captured['run_id'] = run_id
    captured['case_id'] = case_id
    return True
""")
    pw_ctx, mock_page = _mock_browser_stack()
    client = MagicMock(name='PlatformClient')
    cfg = _cfg(script, run_id=88)
    cfg['case_id'] = 5

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page):
        summary = execute_platform_case(cfg, client)

    assert summary['passed'] == 1
    # report_result 成功说明注入路径无异常；再直接验证注入函数行为
    from ..tools import _invoke_user_script
    marker = {}


    def fake_run(page, client, run_id, case_id):
        marker.update(client=client, run_id=run_id, case_id=case_id)
        return True

    fake_client = MagicMock()
    _invoke_user_script(fake_run, mock_page, fake_client, {'run_id': 88, 'case_id': 5})
    assert marker == {'client': fake_client, 'run_id': 88, 'case_id': 5}


def test_invoke_user_script_single_param_compat():
    """单参 run(page) 兼容（不注入）"""
    from ..tools import _invoke_user_script
    seen = {}

    def fake_run(page):
        seen['page'] = page
        return True

    mock_page = MagicMock()
    _invoke_user_script(fake_run, mock_page, MagicMock(), {'run_id': 1})
    assert seen['page'] is mock_page


# ===== US-SUITE-02：耗时与结构化失败信息（服务端失败聚合数据面） =====

def _run_with_error(tmp_path, body: str):
    script = _write_script(tmp_path, body)
    pw_ctx, mock_page = _mock_browser_stack()
    client = MagicMock(name='PlatformClient')
    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page):
        execute_platform_case(_cfg(script), client)
    return client.report_result.call_args[0][1]


def test_payload_carries_duration_on_success(tmp_path):
    """成功回传带 duration_ms，且不带 error_info"""
    payload = _run_with_error(tmp_path, 'def run(page):\n    return True\n')

    assert isinstance(payload['duration_ms'], int)
    assert payload['duration_ms'] >= 0
    assert 'error_info' not in payload


def test_error_info_locator_timeout_classified_as_locator(tmp_path):
    """Playwright locator 等待超时归「定位失效」（优先于超时）"""
    payload = _run_with_error(
        tmp_path,
        'def run(page):\n'
        "    raise TimeoutError('Timeout 30000ms exceeded. waiting for locator(\"h1\")')\n")

    info = payload['error_info']
    assert info['reason'] == 'locator'
    assert info['message']
    assert info['failed_step']['action'] == 'execute_script'


def test_error_info_assertion_classified_as_assert(tmp_path):
    payload = _run_with_error(
        tmp_path, "def run(page):\n    raise AssertionError('标题不符')\n")

    assert payload['error_info']['reason'] == 'assert'


def test_error_info_plain_timeout_classified_as_timeout(tmp_path):
    payload = _run_with_error(
        tmp_path, "def run(page):\n    raise TimeoutError('用例整体执行超时')\n")

    assert payload['error_info']['reason'] == 'timeout'


def test_error_info_message_truncated(tmp_path):
    payload = _run_with_error(
        tmp_path, "def run(page):\n    raise RuntimeError('x' * 900)\n")

    assert len(payload['error_info']['message']) <= 500
    assert payload['error_info']['reason'] == 'other'
