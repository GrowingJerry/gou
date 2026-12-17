"""批三变量面测试：#105 链级变量/unique_id + #114 原语族（env/rand/复合日期）。

覆盖渲染单函数、链变量生成/复用/缺失、env/rand、rel_date 月年偏移，以及
execute_platform_case 参数组通路上的链变量生成与回传。
"""
import json
import re
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from types import SimpleNamespace  # noqa: E402

from .. import tools  # noqa: E402
from ..tools import (  # noqa: E402
    _inject_skip_labels, _load_py_script, execute_platform_case, rand_suffix, rel_date,
    render_variables, report_skip, unique_id,
)


# ========== 原语族 ==========

def test_unique_id_pattern_and_uniqueness():
    a, b = unique_id('user'), unique_id('user')
    assert re.fullmatch(r'user_\d{14}_[0-9a-f]{4}', a)
    assert a != b


def test_rand_suffix_length_and_charset():
    assert re.fullmatch(r'[0-9a-f]{4}', rand_suffix())
    assert re.fullmatch(r'[0-9a-f]{8}', rand_suffix(8))


def test_rel_date_month_and_year_offsets():
    today = datetime.today()
    total = today.year * 12 + today.month - 1 + 1
    year, month = divmod(total, 12)
    assert rel_date(months=1, fmt='%Y-%m') == f'{year}-{month + 1:02d}'
    assert rel_date(years=1, fmt='%Y-%m-%d').startswith(f'{today.year + 1}-')


def test_rel_date_month_first():
    today = datetime.today()
    total = today.year * 12 + today.month - 1 + 1
    year, month = divmod(total, 12)
    assert rel_date(months=1, month_first=True) == f'{year}-{month + 1:02d}-01'


def test_rel_date_backward_compatible_positional():
    today = datetime.today()
    assert rel_date(0) == today.strftime('%Y-%m-%d')


# ========== 渲染单函数 ==========

def test_render_variables_param_domain():
    rendered, missing, missing_chain = render_variables('a{{param.x}}b', {'x': 1})
    assert (rendered, missing, missing_chain) == ('a1b', [], [])


def test_render_variables_chain_generate_then_reuse():
    chain = {}
    rendered, _, missing = render_variables(
        '{{chain.uname}}/{{chain.uname}}', chain_vars=chain, chain_generate=True)
    assert not missing
    value = chain['uname']
    assert value.startswith('uname_')
    assert rendered == f'{value}/{value}'


def test_render_variables_chain_missing_without_generate():
    rendered, _, missing = render_variables('{{chain.uname}}', chain_vars={})
    assert missing == ['uname']
    assert rendered == '{{chain.uname}}'


def test_render_variables_env_prefers_task_env():
    rendered, _, _ = render_variables('{{env.主机}}', env_vars={'主机': 'https://a'})
    assert rendered == 'https://a'


def test_render_variables_env_missing_raises():
    with pytest.raises(RuntimeError, match='环境变量缺失: NOT_EXIST_KEY_X'):
        render_variables('{{env.NOT_EXIST_KEY_X}}', env_vars={})


def test_render_variables_rand_and_untouched_text():
    rendered, _, _ = render_variables('suffix={{rand.suffix}}; plain')
    assert re.fullmatch(r'suffix=[0-9a-f]{4}; plain', rendered)


def test_render_variables_domains_do_not_cross_match():
    rendered, _, _ = render_variables(
        '{{param.name}}|{{var.name}}|{{chain.name}}',
        {'name': 'P'}, chain_vars={'name': 'C'}, chain_generate=False)
    assert rendered == 'P|{{var.name}}|C'


# ========== _load_py_script：chain 生成/消费 ==========

def test_load_py_script_generates_chain_vars(tmp_path):
    script = tmp_path / 'case.py'
    script.write_text("value = '{{chain.uname}}'\n", encoding='utf-8')
    chain = {}
    module = _load_py_script(str(script), {}, chain_vars=chain, chain_generate=True)
    assert module.value == chain['uname']
    assert module.value.startswith('uname_')


def test_load_py_script_missing_chain_raises(tmp_path):
    script = tmp_path / 'case.py'
    script.write_text("value = '{{chain.uname}}'\n", encoding='utf-8')
    with pytest.raises(RuntimeError, match='链变量缺失: uname'):
        _load_py_script(str(script), {}, chain_vars={}, chain_generate=False)


def test_load_py_script_consumes_injected_chain(tmp_path):
    script = tmp_path / 'case.py'
    script.write_text("value = '{{chain.uname}}'\n", encoding='utf-8')
    module = _load_py_script(str(script), {}, chain_vars={'uname': 'u_fixed'})
    assert module.value == 'u_fixed'


# ========== 参数组通路：链变量生成一次、组内复用、上行回传 ==========

def _mock_browser_stack():
    mock_page = MagicMock(name='page')
    pw_ctx = MagicMock(name='playwright_ctx')
    pw_ctx.__enter__.return_value.chromium.launch.return_value = MagicMock(name='browser')
    return pw_ctx, mock_page


def _mock_client(data_sheet):
    client = MagicMock(name='PlatformClient')
    client.get_case_data_sheet.return_value = data_sheet
    client.get_case_secrets.return_value = {}
    return client


def test_param_groups_chain_generate_reuse_and_payload(tmp_path):
    script = tmp_path / 'case.py'
    script.write_text("""
def run(page):
    a = '{{chain.uname}}'
    b = '{{chain.uname}}'
    assert a == b and a.startswith('uname_'), (a, b)
    return True
""", encoding='utf-8')
    ctx = tmp_path / 'pre_context.json'
    ctx.write_text(json.dumps({'chain_generate': True}), encoding='utf-8')
    pw_ctx, first_page = _mock_browser_stack()
    client = _mock_client([{'k': 1}])
    cfg = {'server': 'http://t', 'token': 't', 'case_id': 1, 'run_id': 7,
           'script': str(script), 'host': '', 'retry': 1, 'local': False,
           'pre_context_file': str(ctx)}
    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', side_effect=[first_page, MagicMock()]):
        summary = execute_platform_case(cfg, client)
    assert summary == {'total': 1, 'passed': 1, 'failed': 0}
    payload = client.report_result.call_args[0][1]
    assert payload['chain_vars']['uname'].startswith('uname_')


def test_chain_extracted_empty_does_not_override(tmp_path):
    """2026-10-24 拍板：提取值为空不覆盖链变量原值。"""
    script = tmp_path / 'case.py'
    script.write_text("""
__vars = {}

def run(page):
    __vars['uname'] = ''
    return True
""", encoding='utf-8')
    ctx = tmp_path / 'pre_context.json'
    ctx.write_text(json.dumps({'chain_vars': {'uname': 'u_fixed'}}), encoding='utf-8')
    pw_ctx, first_page = _mock_browser_stack()
    client = _mock_client([{'k': 1}])
    cfg = {'server': 'http://t', 'token': 't', 'case_id': 1, 'run_id': 7,
           'script': str(script), 'host': '', 'retry': 1, 'local': False,
           'pre_context_file': str(ctx)}
    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', side_effect=[first_page, MagicMock()]):
        summary = execute_platform_case(cfg, client)
    assert summary == {'total': 1, 'passed': 1, 'failed': 0}
    payload = client.report_result.call_args[0][1]
    assert payload['chain_vars'] == {'uname': 'u_fixed'}


def test_chain_empty_value_not_uploaded(tmp_path):
    """空值不生成 key：链变量为空时不进回传载荷。"""
    script = tmp_path / 'case.py'
    script.write_text("def run(page):\n    return True\n", encoding='utf-8')
    ctx = tmp_path / 'pre_context.json'
    ctx.write_text(json.dumps({'chain_vars': {'blank': '', 'spaces': '  '}}),
                   encoding='utf-8')
    pw_ctx, first_page = _mock_browser_stack()
    client = _mock_client([{'k': 1}])
    cfg = {'server': 'http://t', 'token': 't', 'case_id': 1, 'run_id': 7,
           'script': str(script), 'host': '', 'retry': 1, 'local': False,
           'pre_context_file': str(ctx)}
    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', side_effect=[first_page, MagicMock()]):
        summary = execute_platform_case(cfg, client)
    assert summary == {'total': 1, 'passed': 1, 'failed': 0}
    payload = client.report_result.call_args[0][1]
    assert not payload.get('chain_vars')


def test_chain_same_key_later_non_empty_wins(tmp_path):
    """同名 key：后续非空提取值覆盖前序（渲染值与载荷一致）。"""
    script = tmp_path / 'case.py'
    script.write_text("""
__vars = {}

def run(page):
    __vars['uname'] = 'u_2'
    return True
""", encoding='utf-8')
    ctx = tmp_path / 'pre_context.json'
    ctx.write_text(json.dumps({'chain_vars': {'uname': 'u_1'}}), encoding='utf-8')
    pw_ctx, first_page = _mock_browser_stack()
    client = _mock_client([{'k': 1}])
    cfg = {'server': 'http://t', 'token': 't', 'case_id': 1, 'run_id': 7,
           'script': str(script), 'host': '', 'retry': 1, 'local': False,
           'pre_context_file': str(ctx)}
    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', side_effect=[first_page, MagicMock()]):
        summary = execute_platform_case(cfg, client)
    assert summary == {'total': 1, 'passed': 1, 'failed': 0}
    payload = client.report_result.call_args[0][1]
    assert payload['chain_vars'] == {'uname': 'u_2'}


def test_param_groups_chain_missing_fails_group(tmp_path):
    script = tmp_path / 'case.py'
    script.write_text("""
def run(page):
    return True
""", encoding='utf-8')
    ctx = tmp_path / 'pre_context.json'
    ctx.write_text(json.dumps({}), encoding='utf-8')
    # 占位在脚本源码里（渲染发生在执行前）
    script.write_text("def run(page):\n    return '{{chain.uname}}'\n", encoding='utf-8')
    pw_ctx, first_page = _mock_browser_stack()
    client = _mock_client([{'k': 1}])
    cfg = {'server': 'http://t', 'token': 't', 'case_id': 1, 'run_id': 7,
           'script': str(script), 'host': '', 'retry': 1, 'local': False,
           'pre_context_file': str(ctx)}
    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', side_effect=[first_page, MagicMock()]):
        summary = execute_platform_case(cfg, client)
    assert summary == {'total': 1, 'passed': 0, 'failed': 1}
    html = client.report_result.call_args[0][1]['html_content']
    assert '链变量缺失: uname' in html


# ========== #114 跳过列标签制 ==========

def test_inject_skip_labels_from_row():
    module = SimpleNamespace()
    labels = _inject_skip_labels(module, {
        '跳过.编辑段': 'true', '跳过.删除段': '0', '账号': 'admin'})
    assert labels == {'编辑段'}
    assert module.__skipped == {'编辑段'}


def test_report_skip_records_step():
    reporter = MagicMock()
    tools._set_active_reporter(reporter)
    try:
        assert report_skip('编辑段') is True
        reporter.add_step.assert_called_once_with('skip', '编辑段', '按数据表跳过')
    finally:
        tools._set_active_reporter(None)
