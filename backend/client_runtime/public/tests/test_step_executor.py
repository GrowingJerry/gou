"""共享步骤执行语义（WP1）契约与回归测试。

覆盖：归一化步骤字段、动作全量覆盖、Agent 专属动作隔离、变量渲染一次完成（9 个语义
字段）、chain 空值不生成/不覆盖、受限 extract_var、普通断言、dialog、switch_tab、
deadline/取消、错误分类、element_provider/file_provider 适配，以及共享模块无
Django/ORM 依赖（可随 client_runtime 打进 ZIP）。

本地服务端前置与 Agent 前置共用这一份实现，故这里只验证共享核自身语义；本地链的
进度/导航/arm 行为由 backend test_record05_prechain 覆盖。
"""
import ast
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from .. import step_executor
from .. import tools as tools_mod
from ..step_executor import (
    AGENT_ONLY_ACTIONS, STEP_ACTIONS, STEP_FIELDS, ActionContext, DialogPolicy, StepError,
    UploadDirFileProvider, error_category, execute_step, normalize_step, render_step,
    set_chain_var,
)


def _ctx(page=None, **kwargs):
    return ActionContext(page if page is not None else MagicMock(name='page'), **kwargs)


def _patch_tools(**overrides):
    """把共享核调用的 tools 函数族整体替换（动作语义对拍不需要真实页面）。"""
    names = ('find_element', 'tool_get_object', 'healed_click', 'healed_fill',
             'healed_select_option', 'healed_contextmenu', 'healed_dblclick',
             'healed_hover', 'assert_text', 'assert_visible', 'assert_hidden',
             'assert_attribute', 'assert_url', 'assert_title', 'assert_count',
             'switch_tab', 'press_key', 'upload_files', 'download_and_assert',
             'scroll_region', 'drag_element', 'select_option_smart')
    stubs = {name: MagicMock(name=name) for name in names}
    stubs.update(overrides)
    return patch.multiple(tools_mod, **stubs), stubs


# ---------- 契约：字段、动作表、JSON 化 ----------

def test_step_fields_frozen():
    assert STEP_FIELDS == ('action', 'seq', 'method', 'value', 'input_value',
                           'elem_index', 'element_id', 'tag_html', 'locators',
                           'extra', 'frame_chain')
    out = normalize_step({'action': 'click', 'seq': 3, 'method': 'css selector',
                          'value': '#a', 'elem_index': '2',
                          'extra': {'frame_chain': [{'url': 'f'}]},
                          'locators': [{'method': 'xpath', 'value': '//a'}],
                          'unknown': 'drop'})
    assert tuple(out.keys()) == STEP_FIELDS
    assert out['elem_index'] == 2
    assert out['frame_chain'] == [{'url': 'f'}]  # extra.frame_chain 提升为顶层字段
    assert 'unknown' not in out
    json.dumps(out)  # 纯 JSON（无 ORM 对象）


def test_step_actions_cover_full_execute_step_set():
    """动作表等于迁移前 execute_step 的全部分支（不以“常用动作”缩水）。"""
    assert tuple(STEP_ACTIONS) == (
        'open', 'click', 'input', 'select_option', 'assert_text', 'assert_visible',
        'assert_hidden', 'assert_attribute', 'assert_url', 'assert_title', 'assert_count',
        'wait', 'sleep', 'switch_tab', 'contextmenu', 'dialog', 'key_press',
        'dblclick', 'hover', 'upload', 'download', 'scroll', 'drag')
    assert not set(AGENT_ONLY_ACTIONS) & set(STEP_ACTIONS)
    assert set(AGENT_ONLY_ACTIONS) == {'evaluate', 'script', 'goto', 'wait_until'}


_STEP_SAMPLES = {
    'open': {'value': 'https://example.com'},
    'click': {'method': 'css selector', 'value': '#a'},
    'input': {'method': 'css selector', 'value': '#a', 'input_value': 'hi'},
    'select_option': {'method': 'css selector', 'value': '#s', 'input_value': '北京'},
    'assert_text': {'method': 'css selector', 'value': '#m', 'input_value': 'ok'},
    'assert_visible': {'method': 'css selector', 'value': '#m'},
    'assert_hidden': {'method': 'css selector', 'value': '#m'},
    'assert_attribute': {'method': 'css selector', 'value': '#m',
                         'input_value': 'v', 'extra': {'attribute': 'href'}},
    'assert_url': {'input_value': '/home'},
    'assert_title': {'input_value': '首页'},
    'assert_count': {'method': 'css selector', 'value': '.row', 'input_value': '3'},
    'wait': {'value': 0},
    'sleep': {'value': 0},
    'switch_tab': {'extra': {'tab_id': 'tab_2'}},
    'contextmenu': {'method': 'css selector', 'value': '#a'},
    'dialog': {'extra': {'type': 'alert', 'action': 'accept'}},
    'key_press': {'extra': {'key': 'Enter', 'press_count': 2}},
    'dblclick': {'method': 'css selector', 'value': '#a'},
    'hover': {'method': 'css selector', 'value': '#a'},
    'upload': {'method': 'css selector', 'value': '#f', 'extra': {'filenames': ['a.txt']}},
    'download': {'method': 'css selector', 'value': '#d', 'input_value': 'out.xlsx'},
    'scroll': {'method': 'css selector', 'value': '#list', 'extra': {'delta_y': 100}},
    'drag': {'method': 'css selector', 'value': '#src',
             'extra': {'target_value': '#dst', 'drop_position': {'x': 1, 'y': 2}}},
}


@pytest.mark.parametrize('action', list(STEP_ACTIONS))
def test_every_action_executes(action):
    page = MagicMock(name='page')
    ctx = _ctx(page, file_provider=UploadDirFileProvider(None))
    step = dict(_STEP_SAMPLES[action], action=action)
    patcher, stubs = _patch_tools()
    with patcher:
        stubs['find_element'].return_value = MagicMock(name='locator')
        out = execute_step(ctx, step)
    assert out['ok'] is True


# ---------- Agent 专属动作隔离 ----------

@pytest.mark.parametrize('action', AGENT_ONLY_ACTIONS)
def test_agent_only_actions_are_not_in_shared_core(action):
    ctx = _ctx()
    with pytest.raises(StepError) as exc:
        execute_step(ctx, {'action': action, 'value': 'x'})
    assert exc.value.category == 'protocol'
    assert 'Agent 专属动作' in str(exc.value)


def test_unknown_action_keeps_runtime_error_message():
    with pytest.raises(RuntimeError) as exc:
        execute_step(_ctx(), {'action': 'fly'})
    assert str(exc.value) == "不支持的步骤动作: 'fly'"


# ---------- 变量渲染：共享核一次完成 ----------

def test_render_step_covers_nine_semantic_fields():
    step = {
        'action': 'click', 'input_value': '{{chain.x}}', 'expected': '{{chain.x}}',
        'text': '{{chain.x}}', 'input': '{{chain.x}}', 'value': '{{chain.x}}',
        'target': '{{chain.x}}', 'url': '{{chain.x}}',
        'extra': {'target_value': '{{chain.x}}', 'attribute': '{{chain.x}}',
                  'operator': '{{chain.x}}'},
    }
    rendered = render_step(step, chain_vars={'x': 'V'})
    for key in ('input_value', 'expected', 'text', 'input', 'value', 'target', 'url'):
        assert rendered[key] == 'V'
    for key in ('target_value', 'attribute', 'operator'):
        assert rendered['extra'][key] == 'V'
    # 不改写入参步骤
    assert step['value'] == '{{chain.x}}'
    assert step['extra']['operator'] == '{{chain.x}}'


def test_render_generates_chain_var_once_in_core():
    page = MagicMock(name='page')
    chain_vars = {}
    ctx = _ctx(page, render_context={'chain_vars': chain_vars, 'chain_generate': True})
    patcher, stubs = _patch_tools()
    with patcher:
        execute_step(ctx, {'action': 'input', 'method': 'css selector', 'value': '#u',
                           'input_value': '{{chain.user}}'})
    assert list(chain_vars) == ['user']
    filled = stubs['find_element'].return_value.fill.call_args[0][0]
    assert filled == chain_vars['user']
    assert filled.startswith('user_')


def test_context_without_render_context_does_not_render():
    """debug/auth 回放：无 render_context → 零渲染，行为与迁移前一致。"""
    page = MagicMock(name='page')
    patcher, stubs = _patch_tools()
    with patcher:
        execute_step(_ctx(page), {'action': 'input', 'method': 'css selector',
                                  'value': '#u', 'input_value': '{{chain.user}}'})
    assert stubs['find_element'].return_value.fill.call_args[0][0] == '{{chain.user}}'


def test_chain_var_empty_values_never_generate_or_overwrite():
    chain_vars = {'keep': 'v1'}
    assert set_chain_var(chain_vars, 'a', None) is False
    assert set_chain_var(chain_vars, 'b', '') is False
    assert set_chain_var(chain_vars, 'c', '   ') is False
    assert set_chain_var(chain_vars, '', 'x') is False
    assert chain_vars == {'keep': 'v1'}
    # 同名后者非空覆盖
    assert set_chain_var(chain_vars, 'keep', 'v2') is True
    assert chain_vars['keep'] == 'v2'


def test_chain_var_accumulates_across_entries():
    """跨前置累积：同一 chain_vars 由调用方持有，后续前置复用前序产物。"""
    page = MagicMock(name='page')
    chain_vars = {}
    ctx = _ctx(page, render_context={'chain_vars': chain_vars, 'chain_generate': True})
    patcher, stubs = _patch_tools()
    stubs['find_element'].return_value.inner_text.return_value = '  A-1  '
    with patcher:
        execute_step(ctx, {'action': 'assert_text', 'method': 'css selector',
                           'value': '#no', 'extra': {'extract_var': 'order_no'}})
        execute_step(ctx, {'action': 'input', 'method': 'css selector', 'value': '#q',
                           'input_value': '{{chain.order_no}}'})
    assert chain_vars['order_no'] == 'A-1'
    assert stubs['find_element'].return_value.fill.call_args[0][0] == 'A-1'


# ---------- 受限 extract_var ----------

def test_extract_var_assert_text_replaces_assertion():
    page = MagicMock(name='page')
    chain_vars = {}
    ctx = _ctx(page, render_context={'chain_vars': chain_vars})
    patcher, stubs = _patch_tools()
    stubs['find_element'].return_value.inner_text.return_value = ' 单号123 '
    with patcher:
        out = execute_step(ctx, {'action': 'assert_text', 'method': 'css selector',
                                 'value': '#no', 'input_value': '单号',
                                 'extra': {'extract_var': 'order_no'}})
    assert out == {'ok': True, 'extracted': {'order_no': '单号123'}}
    stubs['assert_text'].assert_not_called()
    assert chain_vars['order_no'] == '单号123'


def test_extract_var_assert_visible_linked_uses_element_id():
    page = MagicMock(name='page')
    chain_vars = {}
    ctx = _ctx(page, element_provider=MagicMock(name='provider'),
               render_context={'chain_vars': chain_vars})
    patcher, stubs = _patch_tools()
    stubs['tool_get_object'].return_value = {'method': 'css selector', 'value': '#l',
                                             'elem_index': 0}
    stubs['find_element'].return_value.inner_text.return_value = '文本'
    with patcher:
        execute_step(ctx, {'action': 'assert_visible', 'element_id': 7,
                           'extra': {'extract_var': 'v'}})
    assert stubs['tool_get_object'].call_args[0][1] == 7
    stubs['assert_visible'].assert_not_called()
    assert chain_vars['v'] == '文本'


def test_extract_var_ignored_on_non_whitelisted_action():
    page = MagicMock(name='page')
    chain_vars = {}
    ctx = _ctx(page, render_context={'chain_vars': chain_vars})
    patcher, stubs = _patch_tools()
    with patcher:
        execute_step(ctx, {'action': 'click', 'method': 'css selector', 'value': '#a',
                           'extra': {'extract_var': 'nope'}})
    assert chain_vars == {}
    stubs['find_element'].return_value.click.assert_called_once_with()


def test_plain_assertion_semantics_unchanged():
    page = MagicMock(name='page')
    ctx = _ctx(page, render_context={'chain_vars': {}})
    patcher, stubs = _patch_tools()
    with patcher:
        execute_step(ctx, {'action': 'assert_text', 'method': 'css selector',
                           'value': '#m', 'input_value': '保存成功'})
    stubs['assert_text'].assert_called_once_with(
        page, {'method': 'css selector', 'value': '#m', 'elem_index': 0}, '保存成功')


# ---------- dialog / 标签页 ----------

def test_dialog_action_returns_note_without_installing_listener():
    page = MagicMock(name='page')
    policy = DialogPolicy([{'type': 'alert', 'message': 'm', 'action': 'accept'}])
    out = execute_step(_ctx(page, dialog_policy=policy),
                       {'action': 'dialog', 'extra': {'type': 'alert', 'action': 'dismiss'}})
    assert out['note'] == '对话框 alert（按录制选择 dismiss 处理）'
    page.on.assert_not_called()


def test_switch_tab_updates_ctx_page():
    page = MagicMock(name='page')
    new_page = MagicMock(name='new-page')
    ctx = _ctx(page)
    patcher, stubs = _patch_tools(switch_tab=MagicMock(return_value=new_page))
    with patcher:
        execute_step(ctx, {'action': 'switch_tab', 'extra': {'tab_id': 'tab_2'}})
    assert stubs['switch_tab'].call_args[0] == (page, 'tab_2')
    assert ctx.page is new_page


# ---------- deadline / 取消 ----------

def test_paced_wait_deadline_raises_timeout():
    ctx = _ctx(MagicMock(name='page'), deadline=__import__('time').monotonic() - 1)
    with pytest.raises(TimeoutError):
        step_executor.paced_wait(ctx, 0.2)


def test_paced_wait_stop_event_raises_cancel():
    import threading
    stop_event = threading.Event()
    stop_event.set()
    ctx = _ctx(MagicMock(name='page'), stop_event=stop_event)
    with pytest.raises(RuntimeError) as exc:
        step_executor.paced_wait(ctx, 5)
    assert str(exc.value) == '用户中止前置预备'


def test_wait_step_checks_stop_event_before_actions():
    import threading
    stop_event = threading.Event()
    stop_event.set()
    with pytest.raises(RuntimeError) as exc:
        execute_step(_ctx(stop_event=stop_event), {'action': 'click', 'value': '#a'})
    assert str(exc.value) == '用户中止前置预备'


# ---------- 错误分类 ----------

def test_error_category_mapping():
    assert error_category(StepError('x', category='protocol')) == 'protocol'
    assert error_category(AssertionError('mismatch')) == 'assertion'
    assert error_category(TimeoutError('慢')) == 'timeout'
    assert error_category(RuntimeError('用户中止前置预备')) == 'cancelled'
    assert error_category(RuntimeError('元素『名』已停用，请改绑')) == 'locator'
    assert error_category(RuntimeError('元素 3 click 失败且自愈未成功')) == 'locator'
    assert error_category(RuntimeError('浏览器已关闭')) == 'browser_lost'
    assert error_category(RuntimeError('page.goto: net::ERR_NAME_NOT_RESOLVED')) == 'navigation'
    assert error_category(RuntimeError('whatever')) == 'locator'


# ---------- 适配器：element_provider / file_provider ----------

def test_linked_action_uses_element_provider_not_inline_locator():
    page = MagicMock(name='page')
    provider = MagicMock(name='provider')
    ctx = _ctx(page, element_provider=provider, run_id=None, case_id=5)
    patcher, stubs = _patch_tools()
    with patcher:
        execute_step(ctx, {'action': 'click', 'element_id': 9,
                           'method': 'css selector', 'value': '#stale'})
    assert stubs['healed_click'].call_args[0] == (page, provider, 9)
    assert stubs['healed_click'].call_args[1] == {'run_id': None, 'case_id': 5}
    stubs['find_element'].assert_not_called()


def test_linked_action_without_provider_fails_before_page_action():
    with pytest.raises(StepError) as exc:
        execute_step(_ctx(), {'action': 'click', 'element_id': 9})
    assert exc.value.category == 'locator'


def test_upload_uses_file_provider(tmp_path):
    page = MagicMock(name='page')
    provider = UploadDirFileProvider(tmp_path)
    ctx = _ctx(page, file_provider=provider)
    patcher, stubs = _patch_tools()
    with patcher:
        execute_step(ctx, {'action': 'upload', 'method': 'css selector', 'value': '#f',
                           'extra': {'filenames': ['a.txt', 'b.txt']}})
    assert stubs['upload_files'].call_args[0][2] == ['a.txt', 'b.txt']
    assert tools_mod._FILES_DIR == tmp_path


# ---------- 打包边界：无 Django/ORM 依赖 ----------

def test_shared_module_has_no_django_or_orm_imports():
    source = Path(step_executor.__file__).read_text(encoding='utf-8')
    tree = ast.parse(source)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    forbidden = [name for name in imported
                 if name.split('.')[0] in ('django', 'apps') or
                 name.startswith(('django.', 'apps.'))]
    assert forbidden == []
    assert 'script_generator' not in source
