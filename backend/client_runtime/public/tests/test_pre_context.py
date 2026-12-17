"""#40/#41 前置上下文跨进程传递——客户端执行器测试（pre_context.json 文件通道）。

覆盖：--pre-context-file 加载（缺参 → {} 零回归；文件缺失/坏 JSON/非对象 → 退出非零）；
injected_vars 灌入脚本模块 __vars（模块加载后、run() 前 update）；
提取变量采集过滤 secrets 键名与不可 JSON 序列化值并随 report_result 上行；
secrets 拉取失败 → payload 不带 extracted_vars（P9 fail-closed，防过滤集为空泄漏）；
pre_session_state 注入 create_page（优先级高于 AuthProfile 拉取注入）；
export_session_state=true 且执行成功 → 回传带 session_state；缺省不传零回归；
xlsx 关键字引擎 {{var.名}} 渲染与缺变量失败收口。
"""
import json
from unittest.mock import MagicMock, patch

import pytest

from ..make_scripts import KeywordDriver
from ..tools import (
    PlatformClient, _collect_extracted_vars, _inject_extracted_vars, _load_pre_context,
    execute_platform_case, run_keyword_case,
)


def _write_pre_ctx(tmp_path, **ctx) -> str:
    """写 run_<run_id>/pre_context.json 形态的临时文件，返回绝对路径"""
    path = tmp_path / 'pre_context.json'
    path.write_text(json.dumps(ctx), encoding='utf-8')
    return str(path)


# ========== _load_pre_context ==========

def test_load_pre_context_no_arg_returns_empty():
    """未提供 --pre-context-file → {}（无注入内容的普通 run 不带该参数，零回归旧路）"""
    assert _load_pre_context(None) == {}
    assert _load_pre_context('') == {}


def test_load_pre_context_valid_file(tmp_path):
    path = _write_pre_ctx(tmp_path, injected_vars={'order_no': 'A-1'},
                          export_session_state=True)
    assert _load_pre_context(path) == {'injected_vars': {'order_no': 'A-1'},
                                       'export_session_state': True}


def test_load_pre_context_missing_file_exits(tmp_path):
    """文件缺失 → logger 报错 + 退出非零（fail-closed，不静默降级）"""
    with pytest.raises(SystemExit) as exc:
        _load_pre_context(str(tmp_path / 'nope.json'))
    assert exc.value.code != 0


def test_load_pre_context_bad_json_exits(tmp_path):
    """坏 JSON → 退出非零"""
    path = tmp_path / 'pre_context.json'
    path.write_text('{broken', encoding='utf-8')
    with pytest.raises(SystemExit) as exc:
        _load_pre_context(str(path))
    assert exc.value.code != 0


def test_load_pre_context_non_dict_exits(tmp_path):
    """JSON 非对象 → 退出非零"""
    path = tmp_path / 'pre_context.json'
    path.write_text('[1, 2]', encoding='utf-8')
    with pytest.raises(SystemExit) as exc:
        _load_pre_context(str(path))
    assert exc.value.code != 0


# ========== _inject_extracted_vars / _collect_extracted_vars ==========

def test_inject_extracted_vars_updates_module_vars():
    """模块级 __vars 初始化在前、update 覆盖在其后：同名键被注入值覆盖"""
    module = MagicMock()
    module.__dict__['__vars'] = {'order_no': '', 'local': 'keep'}
    _inject_extracted_vars(module, {'order_no': 'A-1'})
    assert module.__dict__['__vars'] == {'order_no': 'A-1', 'local': 'keep'}


def test_inject_extracted_vars_creates_when_absent():
    """脚本无 __vars 行（手写脚本）→ 建 dict 再灌入，不炸"""
    module = MagicMock()
    module.__dict__.pop('__vars', None)
    _inject_extracted_vars(module, {'a': 1})
    assert module.__dict__['__vars'] == {'a': 1}


def test_inject_extracted_vars_none_noop():
    module = MagicMock()
    module.__dict__.pop('__vars', None)
    _inject_extracted_vars(module, None)
    assert '__vars' not in module.__dict__


def test_collect_extracted_vars_filters_secrets_and_non_serializable():
    """secrets 键名剔除；不可 JSON 序列化值剔除；其余保留"""
    out = _collect_extracted_vars(
        {'order_no': 'A-1', 'password': 'real-pw', 'page_obj': object(), 'n': 3},
        secret_keys={'password'})
    assert out == {'order_no': 'A-1', 'n': 3}


def test_collect_extracted_vars_non_dict_returns_empty():
    assert _collect_extracted_vars(None, set()) == {}
    assert _collect_extracted_vars(['x'], set()) == {}


# ========== execute_platform_case 全链 ==========

def _mock_browser_stack():
    mock_page = MagicMock(name='page')
    pw_ctx = MagicMock(name='playwright_ctx')
    pw_ctx.__enter__.return_value.chromium.launch.return_value = MagicMock(name='browser')
    return pw_ctx, mock_page


def _write_script(tmp_path, body: str) -> str:
    script = tmp_path / 'uploaded_case.py'
    script.write_text(body, encoding='utf-8')
    return str(script)


def _cfg(script_path, run_id=99, pre_context_file=None):
    return {
        'server': 'http://test.com', 'token': 't', 'case_id': 1,
        'run_id': run_id, 'script': script_path,
        'host': '', 'retry': 1, 'local': False,
        'pre_context_file': pre_context_file,
    }


def _mock_client():
    client = MagicMock(name='PlatformClient')
    client.get_case_data_sheet.return_value = []
    client.get_case_secrets.return_value = {}
    return client


def test_injected_vars_via_file_into_script_and_collected_back(tmp_path):
    """pre_context.json 的 injected_vars 灌入 __vars（run() 内可读）+ run() 后采集回传"""
    ctx_file = _write_pre_ctx(tmp_path, injected_vars={'order_no': 'A-1'})
    script = _write_script(tmp_path, """
__vars = {}
def run(page):
    assert __vars.get('order_no') == 'A-1', f'注入未生效: {__vars}'
    __vars['produced'] = 'new-v'
    return True
""")
    pw_ctx, mock_page = _mock_browser_stack()
    client = _mock_client()

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page):
        summary = execute_platform_case(_cfg(script, pre_context_file=ctx_file), client)

    assert summary == {'total': 1, 'passed': 1, 'failed': 0}
    payload = client.report_result.call_args[0][1]
    assert payload['extracted_vars'] == {'order_no': 'A-1', 'produced': 'new-v'}


def test_collected_vars_filter_secret_keys(tmp_path):
    """secrets 键名不进入 extracted_vars 上行（凭证不出执行器）"""
    script = _write_script(tmp_path, """
__vars = {}
def run(page):
    __vars['password'] = 'real-pw'
    __vars['ok'] = 'v'
    __vars['page_obj'] = object()
    return True
""")
    pw_ctx, mock_page = _mock_browser_stack()
    client = _mock_client()
    client.get_case_secrets.return_value = {'password': 'real-pw'}

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page):
        summary = execute_platform_case(_cfg(script), client)

    assert summary['passed'] == 1
    assert client.report_result.call_args[0][1]['extracted_vars'] == {'ok': 'v'}


def test_secrets_fetch_failure_blocks_extracted_vars_upload(tmp_path, caplog):
    """P9 fail-closed（单跑路径）：secrets 拉取失败 → payload 不带 extracted_vars + 告警"""
    script = _write_script(tmp_path, """
__vars = {}
def run(page):
    __vars['password'] = 'real-pw'
    __vars['ok'] = 'v'
    return True
""")
    pw_ctx, mock_page = _mock_browser_stack()
    client = _mock_client()
    client.get_case_secrets.side_effect = RuntimeError('boom')

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page), \
            caplog.at_level('WARNING'):
        summary = execute_platform_case(_cfg(script), client)

    assert summary['passed'] == 1  # 执行本身不受 P9 闸门影响（按缺失渲染照旧）
    payload = client.report_result.call_args[0][1]
    assert 'extracted_vars' not in payload
    assert '变量回传已跳过' in caplog.text


def test_secrets_fetch_failure_blocks_extracted_vars_upload_param_groups(tmp_path):
    """P9 同口径（参数组路径）：secrets 拉取失败 → payload 不带 extracted_vars"""
    script = _write_script(tmp_path, """
__vars = {}
def run(page):
    __vars['g'] = '{{param.名}}'
    return True
""")
    pw_ctx, first_page = _mock_browser_stack()
    client = _mock_client()
    client.get_case_secrets.side_effect = RuntimeError('boom')
    client.get_case_data_sheet.return_value = [{'名': 'g1'}]

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', side_effect=[first_page, MagicMock()]):
        summary = execute_platform_case(_cfg(script), client)

    assert summary == {'total': 1, 'passed': 1, 'failed': 0}
    assert 'extracted_vars' not in client.report_result.call_args[0][1]


def test_pre_session_state_takes_priority_over_auth_profile(tmp_path):
    """pre_session_state 注入 create_page；AuthProfile 拉取被跳过"""
    pre_state = {'cookies': [{'name': 'sid', 'value': 'x'}], 'origins': []}
    ctx_file = _write_pre_ctx(tmp_path, pre_session_state=pre_state)
    script = _write_script(tmp_path, 'def run(page):\n    return True\n')
    pw_ctx, mock_page = _mock_browser_stack()
    client = _mock_client()
    cfg = {**_cfg(script, pre_context_file=ctx_file), 'auth_profile_id': 5}

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page) as mock_create:
        summary = execute_platform_case(cfg, client)

    assert summary['passed'] == 1
    assert mock_create.call_args[1]['storage_state'] == pre_state
    client.get_auth_storage_state.assert_not_called()  # 前置导出在则不拉 profile


def test_auth_profile_still_used_without_pre_session(tmp_path):
    """零回归：pre_context.json 无 pre_session_state 时 AuthProfile 拉取注入照旧"""
    ctx_file = _write_pre_ctx(tmp_path, injected_vars={'a': 1})
    script = _write_script(tmp_path, 'def run(page):\n    return True\n')
    pw_ctx, mock_page = _mock_browser_stack()
    client = _mock_client()
    client.get_auth_storage_state.return_value = {'cookies': [], 'origins': []}
    cfg = {**_cfg(script, pre_context_file=ctx_file), 'auth_profile_id': 5}

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page) as mock_create:
        summary = execute_platform_case(cfg, client)

    assert summary['passed'] == 1
    client.get_auth_storage_state.assert_called_once_with(5)
    assert mock_create.call_args[1]['storage_state'] == {'cookies': [], 'origins': []}


def test_export_session_state_on_success(tmp_path):
    """export_session_state=true（经文件传递）且执行成功 → 回传 payload 带 session_state"""
    ctx_file = _write_pre_ctx(tmp_path, export_session_state=True)
    script = _write_script(tmp_path, 'def run(page):\n    return True\n')
    pw_ctx, mock_page = _mock_browser_stack()
    exported = {'cookies': [{'name': 'sid', 'value': 'fresh'}], 'origins': []}
    mock_page.context.storage_state.return_value = exported
    client = _mock_client()

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page):
        summary = execute_platform_case(_cfg(script, pre_context_file=ctx_file), client)

    assert summary == {'total': 1, 'passed': 1, 'failed': 0}
    assert client.report_result.call_args[0][1]['session_state'] == exported


def test_export_session_state_skipped_on_failure(tmp_path):
    """执行失败不导出（导出语义绑定成功终态）"""
    ctx_file = _write_pre_ctx(tmp_path, export_session_state=True)
    script = _write_script(tmp_path, 'def run(page):\n    raise RuntimeError("boom")\n')
    pw_ctx, mock_page = _mock_browser_stack()
    client = _mock_client()

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page):
        summary = execute_platform_case(_cfg(script, pre_context_file=ctx_file), client)

    assert summary['failed'] == 1
    assert 'session_state' not in client.report_result.call_args[0][1]


def test_no_pre_context_zero_regression_payload(tmp_path):
    """缺省无 --pre-context-file：payload 不带 extracted_vars/session_state；脚本 __vars 不受影响"""
    script = _write_script(tmp_path, 'def run(page):\n    return True\n')
    pw_ctx, mock_page = _mock_browser_stack()
    client = _mock_client()

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page) as mock_create:
        summary = execute_platform_case(_cfg(script), client)

    assert summary == {'total': 1, 'passed': 1, 'failed': 0}
    payload = client.report_result.call_args[0][1]
    assert 'extracted_vars' not in payload
    assert 'session_state' not in payload
    assert mock_create.call_args[1]['storage_state'] is None


def test_missing_pre_context_file_fails_closed(tmp_path):
    """给了 --pre-context-file 但文件缺失 → 执行器退出非零（不静默降级继续跑）"""
    script = _write_script(tmp_path, 'def run(page):\n    return True\n')
    cfg = _cfg(script, pre_context_file=str(tmp_path / 'nope.json'))

    with pytest.raises(SystemExit) as exc:
        execute_platform_case(cfg, _mock_client())
    assert exc.value.code != 0


def test_param_groups_inject_and_collect(tmp_path):
    """参数组路径：每组灌入前置变量；成功组采集合并（同名后组覆盖）"""
    ctx_file = _write_pre_ctx(tmp_path, injected_vars={'base': 'B'})
    script = _write_script(tmp_path, """
__vars = {}
def run(page):
    assert __vars.get('base') == 'B', f'组内注入未生效: {__vars}'
    __vars['g'] = '{{param.名}}'
    return True
""")
    pw_ctx, first_page = _mock_browser_stack()
    client = _mock_client()
    client.get_case_data_sheet.return_value = [{'名': 'g1'}, {'名': 'g2'}]

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page',
                  side_effect=[first_page, MagicMock(), MagicMock()]):
        summary = execute_platform_case(_cfg(script, pre_context_file=ctx_file), client)

    assert summary == {'total': 2, 'passed': 2, 'failed': 0}
    payload = client.report_result.call_args[0][1]
    assert payload['extracted_vars'] == {'base': 'B', 'g': 'g2'}  # 同名后组覆盖


# ========== xlsx 关键字引擎（#40 注入消费端） ==========

def test_keyword_driver_render_vars():
    """{{var.名}} 按注入值渲染；数值 str() 化；无占位原样返回"""
    driver = KeywordDriver(MagicMock(), vars={'账号': 'admin', 'n': 3})
    assert driver._render_vars('{{var.账号}}') == 'admin'
    assert driver._render_vars('第{{var.n}}行') == '第3行'
    assert driver._render_vars('plain') == 'plain'


def test_keyword_driver_render_vars_missing_raises():
    """缺变量 → RuntimeError（execute_step 按步骤失败收口）"""
    driver = KeywordDriver(MagicMock(), vars={})
    result = driver.execute_step({'keyword': 'input', 'target': '#f',
                                  'value': '{{var.缺}}', 'row': 2})
    assert result['success'] is False
    assert '变量缺失' in result['message']


def test_keyword_driver_vars_rendered_in_step():
    """execute_step 消费注入变量（wait 关键字验证渲染后的 target）"""
    driver = KeywordDriver(MagicMock(), vars={'sec': 0})
    result = driver.execute_step({'keyword': 'wait', 'target': '{{var.sec}}',
                                  'value': '', 'row': 2})
    assert result['success'] is True
    assert result['message'] == '等待 0s'


def test_run_keyword_case_passes_injected_vars():
    """run_keyword_case 把 injected_vars 透传到 KeywordDriver 构造"""
    with patch('public.make_scripts.KeywordDriver') as MockDriver:
        MockDriver.return_value.run.return_value = {
            'total': 0, 'passed': 0, 'failed': 0, 'results': []}
        run_keyword_case(MagicMock(), 'f.xlsx', injected_vars={'a': 1})
        assert MockDriver.call_args[1]['vars'] == {'a': 1}


def test_platform_client_report_result_payload_passthrough():
    """PlatformClient.report_result 原样 POST payload（extracted_vars/session_state 透传）"""
    client = PlatformClient('http://test.com', 'fake-token')
    with patch('requests.post') as mock_post:
        mock_post.return_value.raise_for_status = lambda: None
        client.report_result(7, {'total': 1, 'passed': 1, 'failed': 0,
                                 'extracted_vars': {'a': 1},
                                 'session_state': {'cookies': []}})
    body = mock_post.call_args[1]['json']
    assert body['extracted_vars'] == {'a': 1}
    assert body['session_state'] == {'cookies': []}
