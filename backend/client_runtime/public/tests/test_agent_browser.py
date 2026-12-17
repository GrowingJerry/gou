import json
import logging
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest

from agent_runtime import browser as browser_module
from agent_runtime.browser import BrowserSession
from ..tools import SELECT_LABEL_PROBE_TIMEOUT_MS


@pytest.fixture
def browser_stack(monkeypatch):
    page = MagicMock(name='page')
    page.is_closed.return_value = False
    page.evaluate.side_effect = lambda script, *args: None
    context = MagicMock(name='context')
    context.new_page.return_value = page
    browser = MagicMock(name='browser')
    browser.is_connected.return_value = True
    browser.new_context.return_value = context
    playwright = MagicMock(name='playwright')
    playwright.chromium.launch.return_value = browser
    manager = MagicMock(name='playwright_manager')
    manager.start.return_value = playwright
    sync = MagicMock(name='sync_playwright', return_value=manager)
    monkeypatch.setattr(browser_module, 'sync_playwright', sync)
    process_iter = MagicMock(name='process_iter', return_value=[])
    monkeypatch.setattr(browser_module.psutil, 'process_iter', process_iter)

    locator = MagicMock(name='locator')
    page.locator.return_value.nth.return_value = locator
    page.get_by_role.return_value.nth.return_value = locator
    page.get_by_text.return_value.nth.return_value = locator
    stack = SimpleNamespace(
        page=page, context=context, browser=browser, playwright=playwright,
        manager=manager, sync=sync, locator=locator, process_iter=process_iter,
    )
    sessions = []

    def create_session(on_step=None, on_error=None, on_stop_requested=None, allow_script=False):
        session = BrowserSession(
            on_step or (lambda session_id, step: None),
            on_error or (lambda session_id, code, message: None),
            on_stop_requested or (lambda session_id: None),
            allow_script=allow_script,
        )
        sessions.append(session)
        return session

    yield stack, create_session
    for session in sessions:
        session.stop(timeout=1)


def _handlers(mock, method_name):
    method = getattr(mock, method_name)
    return {entry.args[0]: entry.args[1] for entry in method.call_args_list}


def test_start_uses_headed_chromium_tag_and_config(browser_stack):
    stack, create_session = browser_stack
    session = create_session()

    result = session.start('session-A', {
        'host': 'https://example.test',
        'viewport': {'width': 800, 'height': 600},
        'ignore_https_errors': True,
    })

    assert result == {'ok': True}
    assert session.is_active is True
    launch_kwargs = stack.playwright.chromium.launch.call_args.kwargs
    assert launch_kwargs['headless'] is False
    assert '--uitest-agent-session=session-A' in launch_kwargs['args']
    stack.browser.new_context.assert_called_once_with(
        viewport={'width': 800, 'height': 600}, ignore_https_errors=True)
    stack.page.goto.assert_called_once_with(
        'https://example.test', wait_until='networkidle')


def test_start_injects_recorder_bindings_and_storage_state(browser_stack):
    stack, create_session = browser_stack
    session = create_session()
    storage_state = {
        'cookies': [{'name': 'session', 'value': 'placeholder', 'url': 'https://example.test'}],
        'origins': [{
            'origin': 'https://example.test',
            'localStorage': [{'name': 'locale', 'value': 'zh-CN'}],
        }],
    }

    assert session.start('session-B', {'auth_storage_state': storage_state}) == {'ok': True}

    stack.context.add_cookies.assert_called_once_with(storage_state['cookies'])
    scripts = [entry.args[0] for entry in stack.context.add_init_script.call_args_list]
    assert any('__recorderInjected' in script for script in scripts)
    assert any(
        'https://example.test' in script and 'localStorage.setItem' in script and 'zh-CN' in script
        for script in scripts
    )
    assert set(_handlers(stack.context, 'expose_binding')) == {'saveStep'}
    assert set(_handlers(stack.context, 'expose_function')) == {'logInfo', '__notifyStop'}


def test_storage_state_injection_is_best_effort(browser_stack):
    stack, create_session = browser_stack
    stack.context.add_cookies.side_effect = RuntimeError('invalid cookie')
    session = create_session()

    result = session.start('session-C', {'auth_storage_state': {
        'cookies': [{'name': 'bad'}],
        'origins': [{
            'origin': 'https://example.test',
            'localStorage': [{'name': 'locale', 'value': 'zh-CN'}],
        }],
    }})

    assert result == {'ok': True}
    scripts = [entry.args[0] for entry in stack.context.add_init_script.call_args_list]
    assert any('localStorage.setItem' in script for script in scripts)
    assert any('__recorderInjected' in script for script in scripts)


def test_storage_state_injection_failures_log_only_exception_type(browser_stack, caplog):
    stack, create_session = browser_stack
    stack.context.add_cookies.side_effect = RuntimeError('cookie session=top-secret')

    def add_init_script(script, *args):
        if 'location.origin' in script and 'localStorage.setItem' in script:
            raise RuntimeError('localStorage blocked: top-secret')

    stack.context.add_init_script.side_effect = add_init_script
    session = create_session()

    with caplog.at_level(logging.WARNING, logger=browser_module.__name__):
        result = session.start('session-redact', {'auth_storage_state': {
            'cookies': [{'name': 'session', 'value': 'top-secret', 'url': 'https://example.test'}],
            'origins': [{
                'origin': 'https://example.test',
                'localStorage': [{'name': 'token', 'value': 'top-secret'}],
            }],
        }})

    assert result == {'ok': True}
    assert 'top-secret' not in caplog.text
    assert 'RuntimeError' in caplog.text
    scripts = [entry.args[0] for entry in stack.context.add_init_script.call_args_list]
    assert any('__recorderInjected' in script for script in scripts)


def test_save_step_parses_json_and_log_info_writes_log(browser_stack, caplog):
    stack, create_session = browser_stack
    steps = []
    session = create_session(on_step=lambda session_id, step: steps.append((session_id, step)))
    session.start('session-D', {})

    save_step = _handlers(stack.context, 'expose_binding')['saveStep']
    save_step({'page': stack.page}, json.dumps({'action': 'click', 'value': '#save'}))
    log_info = _handlers(stack.context, 'expose_function')['logInfo']
    with caplog.at_level(logging.INFO, logger=browser_module.__name__):
        log_info('recorder ready')

    assert steps == [(
        'session-D',
        {'action': 'click', 'value': '#save', 'extra': {'tab_id': 'tab_1'}},
    )]
    assert '[JS recorder] recorder ready' in caplog.text


def test_save_step_uses_source_page_tab_mapping(browser_stack):
    stack, create_session = browser_stack
    steps = []
    session = create_session(on_step=lambda session_id, step: steps.append(step))
    session.start('session-tabs', {})
    on_page = _handlers(stack.context, 'on')['page']
    save_step = _handlers(stack.context, 'expose_binding')['saveStep']
    second_page = MagicMock(name='second_page')
    unknown_page = MagicMock(name='unknown_page')
    on_page(stack.page)
    on_page(second_page)
    on_page(second_page)

    save_step({'page': second_page}, {
        'action': 'click', 'extra': {'tab_id': 'tab_99', 'kept': True},
    })
    save_step({'page': unknown_page}, {'action': 'click'})
    save_step({}, {'action': 'click'})
    save_step({'page': stack.page}, {'action': 'click', 'extra': None})

    assert [step['extra']['tab_id'] for step in steps] == [
        'tab_2', 'tab_3', 'tab_1', 'tab_1',
    ]
    assert steps[0]['extra']['kept'] is True


def test_notify_stop_calls_outer_callback_without_closing_in_playwright_callback(browser_stack):
    stack, create_session = browser_stack
    called = threading.Event()
    calls = []
    holder = {}

    def stop_requested(session_id):
        calls.append(session_id)
        holder['session'].stop(timeout=1)
        called.set()

    session = create_session(on_stop_requested=stop_requested)
    holder['session'] = session
    session.start('session-E', {})
    notify_stop = _handlers(stack.context, 'expose_function')['__notifyStop']

    notify_stop()
    notify_stop()

    assert called.wait(timeout=2)
    assert calls == ['session-E']
    session.stop(timeout=1)
    assert session.is_active is False
    stack.browser.close.assert_called_once_with()


def test_execute_supports_basic_actions_and_locators(browser_stack):
    stack, create_session = browser_stack
    session = create_session()
    session.start('session-F', {})

    assert session.execute({'action': 'click', 'selector': '#save'}) == {'ok': True}
    assert session.execute({
        'action': 'fill',
        'selector': {'method': 'name', 'value': 'username'},
        'value': 'alice',
    }) == {'ok': True}
    assert session.execute({
        'action': 'input', 'method': 'id', 'value': 'email', 'input_value': 'a@example.test',
    }) == {'ok': True}
    assert session.execute({
        'action': 'click', 'method': 'role', 'value': 'button:Save',
    }) == {'ok': True}
    assert session.execute({
        'action': 'click', 'method': 'text', 'value': 'Save',
    }) == {'ok': True}
    assert session.execute({
        'action': 'hover', 'method': 'xpath', 'value': '//button[@id="save"]',
    }) == {'ok': True}
    assert session.execute({'action': 'goto', 'url': 'https://next.test'}) == {'ok': True}
    assert session.execute({'action': 'press_key', 'key': 'Enter'}) == {'ok': True}
    assert session.execute({
        'action': 'key_press', 'selector': '#name', 'key': 'Tab',
    }) == {'ok': True}
    assert session.execute({'action': 'wait', 'ms': 10}) == {'ok': True}
    assert session.execute({'action': 'sleep', 'seconds': 0.02}) == {'ok': True}

    stack.page.locator.assert_has_calls([
        call('#save'), call('[name="username"]'), call('#email'),
        call('xpath=//button[@id="save"]'), call('#name'),
    ], any_order=True)
    stack.page.get_by_role.assert_called_once_with('button', name='Save', exact=True)
    stack.page.get_by_text.assert_called_once_with('Save', exact=True)
    assert stack.locator.click.call_count == 3
    stack.locator.fill.assert_has_calls([call('alice'), call('a@example.test')])
    stack.locator.hover.assert_called_once_with()
    stack.page.goto.assert_called_once_with('https://next.test')
    stack.page.keyboard.press.assert_called_once_with('Enter')
    stack.locator.press.assert_called_once_with('Tab')
    stack.page.wait_for_timeout.assert_has_calls([call(10.0), call(20.0)])
    assert call('void 0') in stack.page.evaluate.call_args_list


def test_execute_supports_recorded_open_dblclick_and_contextmenu(browser_stack):
    stack, create_session = browser_stack
    session = create_session()
    session.start('session-recorded-actions', {})

    assert session.execute({
        'action': 'open', 'method': '', 'value': 'https://recorded.test/next',
    }) == {'ok': True}
    assert session.execute({
        'action': 'dblclick', 'method': 'css selector', 'value': '#tree-node', 'elem_index': 0,
    }) == {'ok': True}
    assert session.execute({
        'action': 'contextmenu', 'method': 'css selector', 'value': '#row', 'elem_index': 0,
    }) == {'ok': True}

    stack.page.goto.assert_called_once_with('https://recorded.test/next')
    stack.locator.dblclick.assert_called_once_with()
    stack.locator.click.assert_called_once_with(button='right')
    stack.page.locator.assert_has_calls([call('#tree-node'), call('#row')], any_order=True)


def test_execute_key_press_prefers_recorder_extra_key(browser_stack):
    stack, create_session = browser_stack
    session = create_session()
    session.start('session-recorded-key', {})

    assert session.execute({
        'action': 'key_press', 'method': 'css selector', 'value': '#search',
        'input_value': '', 'extra': {'key': 'Enter'},
    }) == {'ok': True}
    assert session.execute({
        'action': 'key_press', 'method': '', 'value': '', 'extra': {'key': 'Tab'},
    }) == {'ok': True}

    stack.locator.press.assert_called_once_with('Enter')
    stack.page.locator.assert_called_once_with('#search')
    stack.page.keyboard.press.assert_called_once_with('Tab')


def test_execute_key_press_press_count_loops(browser_stack):
    """#108：Agent 侧按 extra.press_count 循环按键"""
    stack, create_session = browser_stack
    session = create_session()
    session.start('session-press-count', {})

    assert session.execute({
        'action': 'key_press', 'method': '', 'value': '',
        'extra': {'key': 'ArrowDown', 'press_count': 3},
    }) == {'ok': True}
    assert stack.page.keyboard.press.call_count == 3
    stack.page.keyboard.press.assert_called_with('ArrowDown')


def test_execute_page_and_state_assertions(browser_stack):
    """#112：Agent 断言分支扩展（url/title/hidden/attribute）"""
    stack, create_session = browser_stack
    session = create_session()
    session.start('session-assert-b3', {})
    stack.page.url = 'https://recorded.test/admin/home'
    stack.page.title.return_value = '管理平台'
    stack.locator.is_visible.return_value = False

    assert session.execute({'action': 'assert_url', 'input_value': '/admin',
                            'extra': {'operator': 'contains'}}) == {'ok': True}
    assert session.execute({'action': 'assert_title', 'input_value': '平台'}) == {'ok': True}
    assert session.execute({'action': 'assert_hidden', 'method': 'css selector',
                            'value': '#row'}) == {'ok': True}
    assert session.execute({'action': 'assert_attribute', 'method': 'css selector',
                            'value': '#btn', 'input_value': 'true',
                            'extra': {'attribute': 'disabled'}}) == {'ok': True}


def test_execute_renders_render_context_values(browser_stack):
    """#114：Agent 步骤分发前按会话 render_context 渲染变量（param/chain/env）"""
    stack, create_session = browser_stack
    session = create_session()
    session.start('session-render-b3', {
        'render_context': {
            'param': {'账号': 'admin'},
            'chain_vars': {'uname': 'u_1'},
            'env': {'主机': 'https://env.test'},
        }
    })
    session.execute({'action': 'fill', 'method': 'css selector', 'value': '#kw',
                     'input_value': '{{param.账号}}-{{chain.uname}}-{{env.主机}}'})
    stack.locator.fill.assert_called_with('admin-u_1-https://env.test')


def test_execute_scroll_uses_wheel_for_window_and_scroll_by_for_element(browser_stack):
    stack, create_session = browser_stack
    session = create_session()
    session.start('session-recorded-scroll', {})

    assert session.execute({
        'action': 'scroll', 'method': 'css selector', 'value': 'html',
        'extra': {'delta_y': 720},
    }) == {'ok': True}
    assert session.execute({
        'action': 'scroll', 'method': 'css selector', 'value': '#list',
        'elem_index': 2, 'extra': {'delta_y': -300},
    }) == {'ok': True}

    stack.page.mouse.wheel.assert_called_once_with(0, 720.0)
    stack.page.locator.assert_called_once_with('#list')
    stack.page.locator.return_value.nth.assert_called_once_with(2)
    stack.locator.evaluate.assert_called_once_with(
        '(element, delta) => element.scrollBy(0, delta)', -300.0)


def test_execute_scroll_without_delta_fails_as_action_error(browser_stack):
    stack, create_session = browser_stack
    session = create_session()
    session.start('session-recorded-scroll-empty', {})

    result = session.execute({'action': 'scroll', 'method': 'css selector', 'value': 'html'})

    assert result['ok'] is False
    assert result['code'] == 'action_failed'
    stack.page.mouse.wheel.assert_not_called()


@pytest.mark.parametrize('action_name', ['evaluate', 'script'])
def test_script_actions_are_disabled_by_default(browser_stack, action_name):
    stack, create_session = browser_stack
    session = create_session()
    session.start(f'session-no-script-{action_name}', {})

    result = session.execute({'action': action_name, 'script': '1 + 1'})

    assert result['ok'] is False
    assert result['code'] == 'script_not_allowed'
    assert call('1 + 1') not in stack.page.evaluate.call_args_list
    assert call('void 0') in stack.page.evaluate.call_args_list


@pytest.mark.parametrize('action_name', ['evaluate', 'script'])
def test_script_actions_can_be_explicitly_enabled(browser_stack, action_name):
    stack, create_session = browser_stack
    stack.page.evaluate.side_effect = lambda script, *args: 2 if script == '1 + 1' else None
    session = create_session(allow_script=True)
    session.start(f'session-allow-script-{action_name}', {})

    result = session.execute({'action': action_name, 'script': '1 + 1'})

    assert result == {'ok': True, 'result': 2}


def test_execute_returns_action_error_without_stopping_session(browser_stack):
    stack, create_session = browser_stack
    errors = []
    session = create_session(on_error=lambda *args: errors.append(args))
    stack.locator.click.side_effect = ValueError('bad click')
    session.start('session-G', {})

    result = session.execute({'action': 'click', 'selector': '#save'})

    assert result['ok'] is False
    assert result['code'] == 'action_failed'
    assert 'bad click' in result['error']
    assert session.is_active is True
    assert errors == []


def test_execute_timeout_returns_without_touching_playwright_on_caller_thread(browser_stack):
    stack, create_session = browser_stack
    session = create_session()
    started = threading.Event()
    release = threading.Event()

    def blocking_click():
        started.set()
        release.wait(timeout=1)

    stack.locator.click.side_effect = blocking_click
    session.start('session-H', {})

    result = session.execute({'action': 'click', 'selector': '#save'}, timeout=0.2)

    assert result['ok'] is False
    assert result['code'] == 'timeout'
    assert started.is_set()
    release.set()
    session.stop(timeout=1)


def test_execute_timeout_cancels_action_still_waiting_in_queue(browser_stack):
    stack, create_session = browser_stack
    session = create_session()
    session.start('session-cancel', {})
    pump_started = threading.Event()
    release_pump = threading.Event()
    resumed_pump = threading.Event()
    pump_calls = []

    def evaluate(script, *args):
        if script == 'void 0':
            pump_calls.append(script)
            if len(pump_calls) == 1:
                pump_started.set()
                release_pump.wait(timeout=2)
            else:
                resumed_pump.set()

    stack.page.evaluate.side_effect = evaluate
    assert pump_started.wait(timeout=1)

    result = session.execute({'action': 'click', 'selector': '#save'}, timeout=0.02)

    assert result['code'] == 'timeout'
    release_pump.set()
    assert resumed_pump.wait(timeout=1)
    stack.locator.click.assert_not_called()
    session.stop(timeout=1)


@pytest.mark.parametrize(('owner', 'event_name'), [
    ('page', 'crash'),
    ('browser', 'disconnected'),
])
def test_page_and_browser_crashes_are_reported(browser_stack, owner, event_name):
    stack, create_session = browser_stack
    errors = []
    reported = threading.Event()

    def on_error(*args):
        errors.append(args)
        reported.set()

    session = create_session(on_error=on_error)
    session.start('session-I', {})
    event_handler = _handlers(getattr(stack, owner), 'on')[event_name]
    other_owner = 'browser' if owner == 'page' else 'page'
    other_event = 'disconnected' if owner == 'page' else 'crash'
    other_handler = _handlers(getattr(stack, other_owner), 'on')[other_event]

    event_handler()
    other_handler()
    event_handler()

    assert reported.wait(timeout=2)
    assert errors[0][0] == 'session-I'
    assert errors[0][1] == 'browser_crashed'
    session.stop(timeout=1)
    assert len(errors) == 1
    assert session.is_active is False
    stack.browser.close.assert_called_once_with()
    stack.playwright.stop.assert_called_once_with()


def test_stop_is_idempotent_and_execute_after_stop_fails(browser_stack):
    stack, create_session = browser_stack
    session = create_session()
    session.stop()
    session.start('session-J', {})
    worker = session._thread

    session.stop()
    session.stop()

    assert session.is_active is False
    assert worker.is_alive() is False
    stack.process_iter.assert_not_called()
    stack.browser.close.assert_called_once_with()
    stack.playwright.stop.assert_called_once_with()
    result = session.execute({'action': 'click', 'selector': '#save'}, timeout=0.01)
    assert result['ok'] is False
    assert result['code'] == 'session_inactive'


def test_start_failure_is_reported_by_start_result_without_on_error(browser_stack):
    stack, create_session = browser_stack
    errors = []
    session = create_session(on_error=lambda *args: errors.append(args))
    stack.playwright.chromium.launch.side_effect = RuntimeError('launch failed')

    result = session.start('session-start-failure', {})

    assert result == {'ok': False, 'code': 'browser_crashed', 'error': 'launch failed'}
    assert session.is_active is False
    assert session._thread.is_alive() is False
    assert errors == []
    stack.playwright.stop.assert_called_once_with()
    stack.process_iter.assert_not_called()


def test_thread_start_failure_returns_failure_without_on_error(browser_stack, monkeypatch):
    stack, create_session = browser_stack
    errors = []

    class BrokenThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError('thread start failed')

        def is_alive(self):
            return False

        def join(self, timeout=None):
            pass

    monkeypatch.setattr(browser_module, 'threading', SimpleNamespace(
        Thread=BrokenThread, Event=threading.Event,
        Lock=threading.Lock, current_thread=threading.current_thread,
    ))
    session = create_session(on_error=lambda *args: errors.append(args))

    result = session.start('session-thread-failure', {})

    assert result == {'ok': False, 'code': 'browser_crashed', 'error': 'thread start failed'}
    assert session.is_active is False
    assert session._thread is None
    assert errors == []
    stack.sync.assert_not_called()


def test_start_timeout_cleans_up_and_worker_can_be_joined(browser_stack, monkeypatch):
    stack, create_session = browser_stack
    monkeypatch.setattr(browser_module, 'START_TIMEOUT', 0.02)
    started = threading.Event()
    release = threading.Event()

    def slow_goto(*args, **kwargs):
        started.set()
        release.wait(timeout=2)

    stack.page.goto.side_effect = slow_goto
    session = create_session()

    result = session.start('session-start-timeout', {'host': 'https://slow.test'})

    assert result['code'] == 'start_timeout'
    assert started.is_set()
    stack.process_iter.assert_called_once_with(['pid', 'cmdline'])
    worker = session._thread
    release.set()
    session.stop(timeout=1)
    assert worker.is_alive() is False


def test_stop_timeout_kills_only_exact_tagged_playwright_chromium(browser_stack):
    stack, create_session = browser_stack

    def process(argv):
        proc = MagicMock(name='process')
        proc.info = {'cmdline': argv}
        return proc

    executable = r'C:\ms-playwright\chromium-123\chrome.exe'
    matched = process([executable, '--uitest-agent-session=1'])
    session_10 = process([executable, '--uitest-agent-session=10'])
    daily_chromium = process([r'C:\daily\chromium\chrome.exe', '--uitest-agent-session=1'])
    wrong_engine = process([r'C:\ms-playwright\firefox\firefox.exe', '--uitest-agent-session=1'])
    stack.process_iter.return_value = [matched, session_10, daily_chromium, wrong_engine]
    started = threading.Event()
    release = threading.Event()

    def blocking_click():
        started.set()
        release.wait(timeout=5)

    stack.locator.click.side_effect = blocking_click
    session = create_session()
    session.start(1, {})
    result = session.execute({'action': 'click', 'selector': '#save'}, timeout=0.2)
    assert result['code'] == 'timeout'
    assert started.is_set()
    worker = session._thread

    session.stop(timeout=0.01)

    assert worker.is_alive() is True
    matched.terminate.assert_called_once_with()
    matched.wait.assert_called_once_with(timeout=5)
    for proc in (session_10, daily_chromium, wrong_engine):
        proc.terminate.assert_not_called()
        proc.wait.assert_not_called()
    stack.process_iter.assert_called_once_with(['pid', 'cmdline'])
    release.set()
    session.stop(timeout=1)
    assert worker.is_alive() is False
    stack.process_iter.assert_called_once_with(['pid', 'cmdline'])


def test_pump_survives_navigation_transient(browser_stack):
    """#102：整页导航瞬态异常跳过，不判 browser_crashed"""
    stack, create_session = browser_stack
    errors = []

    def evaluate(script, *args):
        if script == 'void 0':
            raise Exception(
                'Execution context was destroyed, most likely because of a navigation')
        return None

    stack.page.evaluate.side_effect = evaluate
    session = create_session(on_error=lambda sid, code, msg: errors.append((code, msg)))

    assert session.start('session-nav-transient', {}) == {'ok': True}
    time.sleep(0.3)

    assert session.is_active is True
    assert errors == []


def test_pump_marks_crashed_when_page_really_closed(browser_stack):
    """#102：确凿关闭证据（page.is_closed=True）才判崩溃"""
    stack, create_session = browser_stack
    captured = {}
    errored = threading.Event()

    def evaluate(script, *args):
        if script == 'void 0':
            raise Exception('Target page, context or browser has been closed')
        return None

    stack.page.evaluate.side_effect = evaluate
    stack.page.is_closed.return_value = True

    def on_error(sid, code, message):
        captured.update({'code': code, 'message': message})
        errored.set()

    session = create_session(on_error=on_error)
    assert session.start('session-really-closed', {}) == {'ok': True}
    assert errored.wait(timeout=5) is True
    assert captured['code'] == 'browser_crashed'


def test_pump_exits_after_ten_consecutive_unknown_errors(browser_stack):
    """#102：浏览器仍存活时连续异常 ≥10 次才收会话"""
    stack, create_session = browser_stack
    captured = {}
    errored = threading.Event()

    def evaluate(script, *args):
        if script == 'void 0':
            raise Exception('unexpected boom')
        return None

    stack.page.evaluate.side_effect = evaluate
    stack.page.is_closed.return_value = False
    stack.browser.is_connected.return_value = True

    def on_error(sid, code, message):
        captured.update({'code': code, 'message': message})
        errored.set()

    session = create_session(on_error=on_error)
    assert session.start('session-pump-threshold', {}) == {'ok': True}
    assert errored.wait(timeout=5) is True
    assert captured['code'] == 'browser_crashed'
    assert '10' in captured['message']


def test_execute_select_option_by_label_and_value_fallback(browser_stack):
    """#109：select_option 按 label 选；label 失配按 option value 兜底"""
    stack, create_session = browser_stack

    def evaluate(script, *args):
        if 'tagName' in script:
            return 'SELECT'
        return False

    stack.locator.evaluate.side_effect = evaluate
    session = create_session()
    session.start('session-select-option', {})

    assert session.execute({
        'action': 'select_option', 'method': 'css selector', 'value': '#city',
        'input_value': '北京', 'extra': {'option_value': 'bj'},
    }) == {'ok': True}
    stack.locator.select_option.assert_called_once_with(
        label='北京', timeout=SELECT_LABEL_PROBE_TIMEOUT_MS)

    stack.locator.select_option.reset_mock()

    def select_option(**kwargs):
        if 'label' in kwargs:
            raise Exception('no option with this label')

    stack.locator.select_option.side_effect = select_option
    assert session.execute({
        'action': 'select_option', 'method': 'css selector', 'value': '#city',
        'input_value': '旧文案', 'extra': {'option_value': 'bj'},
    }) == {'ok': True}
    assert stack.locator.select_option.call_args.kwargs == {'value': 'bj'}


def test_execute_input_on_select_uses_select_option_compat(browser_stack):
    """#109 存量兼容：input 步遇到 SELECT 自动转 select_option，不再 fill() 报错"""
    stack, create_session = browser_stack

    def evaluate(script, *args):
        if 'tagName' in script:
            return 'SELECT'
        return False

    stack.locator.evaluate.side_effect = evaluate
    session = create_session()
    session.start('session-select-compat', {})

    assert session.execute({
        'action': 'input', 'method': 'css selector', 'value': '#city',
        'input_value': '北京',
    }) == {'ok': True}

    stack.locator.fill.assert_not_called()
    stack.locator.select_option.assert_called_once_with(
        label='北京', timeout=SELECT_LABEL_PROBE_TIMEOUT_MS)


def test_execute_input_on_text_input_keeps_fill(browser_stack):
    """#109 零回归：非 select 的 input/textarea 仍走 fill"""
    stack, create_session = browser_stack

    def evaluate(script, *args):
        if 'tagName' in script:
            return 'INPUT'
        return False

    stack.locator.evaluate.side_effect = evaluate
    session = create_session()
    session.start('session-input-regression', {})

    assert session.execute({
        'action': 'input', 'method': 'css selector', 'value': '#name',
        'input_value': 'alice',
    }) == {'ok': True}

    stack.locator.fill.assert_called_once_with('alice')
    stack.locator.select_option.assert_not_called()
