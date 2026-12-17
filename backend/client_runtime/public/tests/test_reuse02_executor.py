"""US-REUSE-02 执行端数据驱动参数化测试。

覆盖：rel_date 相对日期（基准/正负偏移/自定义格式）、_render_params 渲染与缺失列表、
PlatformClient.get_case_data_sheet 通道（200/404）、execute_platform_case 多组循环
（两组全过/__vars 组内隔离/组缺列不启动但续组/组内异常组失败续组/空表+占位直接失败/
单跑路径零回归）。
"""
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from ..tools import (
    PlatformClient, _render_params, execute_platform_case, rel_date,
)


# ========== rel_date ==========

def test_rel_date_today_default():
    """默认：执行日本身，%Y-%m-%d 格式"""
    assert rel_date() == datetime.today().strftime('%Y-%m-%d')


def test_rel_date_offset_positive_and_negative():
    """正负偏移：执行日 ±N 天"""
    assert rel_date(3) == (datetime.today() + timedelta(days=3)).strftime('%Y-%m-%d')
    assert rel_date(-2) == (datetime.today() - timedelta(days=2)).strftime('%Y-%m-%d')


def test_rel_date_custom_fmt():
    """自定义格式透传"""
    assert rel_date(1, '%Y/%m/%d') == (datetime.today() + timedelta(days=1)).strftime('%Y/%m/%d')


# ========== _render_params ==========

def test_render_params_replaces_group_values():
    """组值替换：多列多处，数值 str() 化"""
    src = "fill('{{param.账号}}'); fill('{{param.次数}}'); fill('{{param.账号}}')"
    rendered, missing = _render_params(src, {'账号': 'admin', '次数': 3})
    assert rendered == "fill('admin'); fill('3'); fill('admin')"
    assert missing == []


def test_render_params_missing_columns_listed():
    """组缺列：占位保留并入 missing（调用方按「参数缺失」失败收口）"""
    src = "fill('{{param.账号}}'); fill('{{param.密码}}')"
    rendered, missing = _render_params(src, {'账号': 'admin'})
    assert missing == ['密码']
    assert 'admin' in rendered
    assert '{{param.密码}}' in rendered


def test_render_params_only_matches_param_domain():
    """三域互不冲突：{{var.名}}/{{SECRET:键}} 不被 param 渲染触碰"""
    src = "a = '{{var.订单号}}'; b = '{{SECRET:密码}}'; c = '{{param.x}}'"
    rendered, missing = _render_params(src, {})
    assert "'{{var.订单号}}'" in rendered
    assert "'{{SECRET:密码}}'" in rendered
    assert missing == ['x']


def test_render_params_non_dict_group_treated_empty():
    """畸形组（非 dict）按空组：全部占位入 missing"""
    rendered, missing = _render_params("fill('{{param.账号}}')", 'oops')
    assert missing == ['账号']
    assert rendered == "fill('{{param.账号}}')"


# ========== PlatformClient.get_case_data_sheet ==========

def test_platform_client_get_case_data_sheet():
    """走 /client/cases/<cid>/data-sheet/ 并解析 data.data_sheet"""
    client = PlatformClient('http://test.com', 'fake-token')
    with patch('requests.get') as mock_get:
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {
            'code': 0, 'data': {'data_sheet': [{'账号': 'admin'}]},
        }
        mock_get.return_value.raise_for_status = lambda: None
        out = client.get_case_data_sheet(7)
        assert out == [{'账号': 'admin'}]
        called_url = mock_get.call_args[0][0]
        assert '/api/v1/ui/client/cases/7/data-sheet/' in called_url


def test_platform_client_get_case_data_sheet_404_returns_empty():
    """404（旧版服务端无端点）→ []（按空表走单跑路径）"""
    client = PlatformClient('http://test.com', 'fake-token')
    with patch('requests.get') as mock_get:
        mock_get.return_value.status_code = 404
        assert client.get_case_data_sheet(7) == []


def test_platform_client_get_case_data_sheet_missing_key_returns_empty():
    """响应无 data_sheet 键 → []"""
    client = PlatformClient('http://test.com', 'fake-token')
    with patch('requests.get') as mock_get:
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {'code': 0, 'data': {}}
        mock_get.return_value.raise_for_status = lambda: None
        assert client.get_case_data_sheet(7) == []


# ========== execute_platform_case 多组循环 ==========

def _mock_browser_stack():
    """mock sync_playwright 上下文 + 初始页（与 test_platform_flow 同形）。"""
    mock_page = MagicMock(name='page')
    pw_ctx = MagicMock(name='playwright_ctx')
    pw_ctx.__enter__.return_value.chromium.launch.return_value = MagicMock(name='browser')
    return pw_ctx, mock_page


def _write_script(tmp_path, body: str) -> str:
    script = tmp_path / 'uploaded_case.py'
    script.write_text(body, encoding='utf-8')
    return str(script)


def _cfg(script_path, run_id=99, host=''):
    return {
        'server': 'http://test.com', 'token': 't', 'case_id': 1,
        'run_id': run_id, 'script': script_path,
        'host': host, 'retry': 1, 'local': False,
    }


def _mock_client(data_sheet):
    """MagicMock 客户端：显式配置数据表/敏感值拉取结果（防 MagicMock 默认值误入多组路径）。"""
    client = MagicMock(name='PlatformClient')
    client.get_case_data_sheet.return_value = data_sheet
    client.get_case_secrets.return_value = {}
    return client


def test_param_groups_two_groups_all_pass(tmp_path):
    """两组全过：组标记行落报告，终态 2/2/0；每组新页 + goto host + 组页即用即弃"""
    script = _write_script(tmp_path, """
def run(page):
    assert '{{param.账号}}' in ('admin', 'guest')
    return True
""")
    pw_ctx, first_page = _mock_browser_stack()
    group_pages = [MagicMock(name=f'group_page_{i}') for i in range(2)]
    client = _mock_client([{'账号': 'admin'}, {'账号': 'guest'}])

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', side_effect=[first_page] + group_pages) as mock_create:
        summary = execute_platform_case(_cfg(script, host='https://example.com'), client)

    assert summary == {'total': 2, 'passed': 2, 'failed': 0}
    assert mock_create.call_count == 3  # 初始页 + 每组新页
    first_page.goto.assert_called_once_with('https://example.com')
    for gp in group_pages:
        gp.goto.assert_called_once_with('https://example.com')
        gp.context.close.assert_called_once()
    payload = client.report_result.call_args[0][1]
    assert payload['total'] == 2 and payload['passed'] == 2 and payload['failed'] == 0
    html = payload['html_content']
    assert '第 1 组' in html and '第 2 组' in html
    assert '开始（数据行' in html


def test_param_groups_vars_reset_between_groups(tmp_path):
    """__vars 组内隔离：每组 exec 进新 module dict（未重置则第二组 n=2 断言失败）"""
    script = _write_script(tmp_path, """
__vars = {}
def run(page):
    __vars['n'] = __vars.get('n', 0) + 1
    assert __vars['n'] == 1, f'__vars 未重置: {__vars}'
    return True
""")
    pw_ctx, first_page = _mock_browser_stack()
    client = _mock_client([{'账号': 'a'}, {'账号': 'b'}])

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', side_effect=[first_page, MagicMock(), MagicMock()]):
        summary = execute_platform_case(_cfg(script), client)

    assert summary == {'total': 2, 'passed': 2, 'failed': 0}


def test_param_groups_missing_column_skips_group_but_continues(tmp_path):
    """组缺列：该组「参数缺失」失败且不启动（计数文件不增），后续组仍跑"""
    script = _write_script(tmp_path, """
from pathlib import Path
_counter = Path(__file__).parent / '.run_counter'
_n = int(_counter.read_text()) if _counter.exists() else 0
_counter.write_text(str(_n + 1))
def run(page):
    return '{{param.账号}}' != ''
""")
    pw_ctx, first_page = _mock_browser_stack()
    client = _mock_client([{'账号': 'a'}, {'密码': 'x'}, {'账号': 'c'}])

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page',
                  side_effect=[first_page, MagicMock(), MagicMock(), MagicMock()]):
        summary = execute_platform_case(_cfg(script), client)

    assert summary == {'total': 3, 'passed': 2, 'failed': 1}
    # 缺列的第 2 组未启动（模块体未 exec，计数仍为 2）
    assert (tmp_path / '.run_counter').read_text() == '2'
    html = client.report_result.call_args[0][1]['html_content']
    assert '参数缺失' in html
    assert '第 3 组' in html


def test_param_groups_exception_fails_group_but_continues(tmp_path):
    """组内异常：该组失败（失败行进报告），不中断后续组"""
    script = _write_script(tmp_path, """
from pathlib import Path
_counter = Path(__file__).parent / '.run_counter'
_n = int(_counter.read_text()) if _counter.exists() else 0
_counter.write_text(str(_n + 1))
def run(page):
    v = '{{param.值}}'
    if v == 'bad':
        raise RuntimeError('boom')
    return True
""")
    pw_ctx, first_page = _mock_browser_stack()
    client = _mock_client([{'值': 'bad'}, {'值': 'ok'}, {'值': 'ok2'}])

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page',
                  side_effect=[first_page, MagicMock(), MagicMock(), MagicMock()]):
        summary = execute_platform_case(_cfg(script), client)

    assert summary == {'total': 3, 'passed': 2, 'failed': 1}
    assert (tmp_path / '.run_counter').read_text() == '3'  # 三组都启动
    html = client.report_result.call_args[0][1]['html_content']
    assert '失败: boom' in html


def test_param_placeholder_with_empty_sheet_fails_before_start(tmp_path):
    """执行前校验：含 {{param.}} 占位但数据表为空 → 直接失败（脚本不启动）"""
    script = _write_script(tmp_path, """
from pathlib import Path
Path(__file__).parent.joinpath('.run_counter').write_text('started')
def run(page):
    return '{{param.账号}}' != ''
""")
    pw_ctx, first_page = _mock_browser_stack()
    client = _mock_client([])

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=first_page) as mock_create:
        summary = execute_platform_case(_cfg(script), client)

    assert summary == {'total': 1, 'passed': 0, 'failed': 1}
    assert mock_create.call_count == 1  # 仅初始页，未进入组循环
    assert not (tmp_path / '.run_counter').exists()  # 脚本未启动
    html = client.report_result.call_args[0][1]['html_content']
    assert '含参数占位但数据表为空' in html


def test_single_run_path_unchanged_when_sheet_empty(tmp_path):
    """单跑零回归：data_sheet=[] 且无参数占位 → 旧路径 total=1 passed=1"""
    script = _write_script(tmp_path, 'def run(page):\n    return True\n')
    pw_ctx, mock_page = _mock_browser_stack()
    client = _mock_client([])

    with patch('public.tools.sync_playwright', return_value=pw_ctx), \
            patch('public.tools.create_page', return_value=mock_page):
        summary = execute_platform_case(_cfg(script), client)

    assert summary == {'total': 1, 'passed': 1, 'failed': 0}
    client.get_case_data_sheet.assert_called_once_with(1)
    payload = client.report_result.call_args[0][1]
    assert payload['total'] == 1 and payload['passed'] == 1 and payload['failed'] == 0
