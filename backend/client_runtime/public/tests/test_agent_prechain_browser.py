"""WP4：Agent 前置模式浏览器会话（BrowserSession）单测。

用 mock Playwright 校验任务书 4.2／4.5／4.6／4.7 的现场纪律：

- 前置模式同一 headed context，先不注入 recorder，也不导航到主 host；
- 按 WP1 共享执行器顺序执行整链，进度递增，失败即停；
- arm：先 ``context.add_init_script``，再对**所有现有 pages** 逐页 evaluate 注入；
  会话级幂等标记（重复 arm 不再注入）；任一页注入失败不得 arm 成功；
- arm 前新建的页面同样注入；不刷新、不重建 context；
- 取消/超时停止后续动作并回报 cleanup；上传缺文件通道/缺元素通道时以清晰错误受阻。
"""
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent_runtime import browser as browser_module
from agent_runtime.browser import BrowserSession

ATTEMPT_ID = 'attempt-1234abcd'
FINGERPRINT = 'a' * 64


class PrepEvents:
    """线程安全前置事件收集器（浏览器 worker 线程 → 测试线程）。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._events = []
        self._cond = threading.Condition(self._lock)

    def __call__(self, session_id, event, payload):
        with self._cond:
            self._events.append((session_id, event, dict(payload or {})))
            self._cond.notify_all()

    def snapshot(self):
        with self._lock:
            return list(self._events)

    def names(self):
        return [event for _sid, event, _payload in self.snapshot()]

    def wait_for(self, name, timeout=10):
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                for _sid, event, payload in self._events:
                    if event == name:
                        return payload
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(min(0.2, remaining))

    def wait_names(self, expected, timeout=10):
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                names = [event for _sid, event, _payload in self._events]
                if all(name in names for name in expected):
                    return True
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(min(0.2, remaining))


class FakeElementProvider:
    """元素通道替身：与 public.tools.PlatformClient 同最小契约。"""

    def __init__(self, payload=None):
        self.payload = dict(payload or {
            'method': 'css selector', 'value': '#linked', 'elem_index': 0,
            'tag_html': '', 'locators': [], 'frame_chain': [], 'name': '元素',
        })
        self.get_calls = []
        self.heal_calls = []

    def get_element(self, element_id):
        self.get_calls.append(element_id)
        return dict(self.payload)

    def self_heal(self, element_id, method, value, confidence=0.0, run_id=None,
                  tag_html=''):
        self.heal_calls.append((element_id, method, value))
        return {'updated': 1}


@pytest.fixture
def prep_stack(monkeypatch):
    page = MagicMock(name='page')
    page.is_closed.return_value = False
    page.evaluate.return_value = None
    context = MagicMock(name='context')
    context.new_page.return_value = page
    context.pages = [page]
    browser = MagicMock(name='browser')
    browser.is_connected.return_value = True
    browser.new_context.return_value = context
    playwright = MagicMock(name='playwright')
    playwright.chromium.launch.return_value = browser
    manager = MagicMock(name='playwright_manager')
    manager.start.return_value = playwright
    sync = MagicMock(name='sync_playwright', return_value=manager)
    monkeypatch.setattr(browser_module, 'sync_playwright', sync)
    monkeypatch.setattr(browser_module.psutil, 'process_iter', MagicMock(return_value=[]))
    locator = MagicMock(name='locator')
    page.locator.return_value.nth.return_value = locator
    page.get_by_role.return_value.nth.return_value = locator
    page.get_by_text.return_value.nth.return_value = locator
    stack = SimpleNamespace(page=page, context=context, browser=browser,
                            playwright=playwright, manager=manager, sync=sync,
                            locator=locator)
    sessions = []

    def create_session(element_provider=None, file_channel=None, events=None,
                       on_error=None):
        session = BrowserSession(
            lambda _sid, _step: None,
            on_error or (lambda _sid, _code, _message: None),
            lambda _sid: None,
            file_channel=file_channel,
        )
        collector = events if events is not None else PrepEvents()
        session.bind_prep_events(collector)
        if element_provider is not None:
            session.bind_element_provider(element_provider)
        sessions.append(session)
        return session, collector

    yield stack, create_session
    for session in sessions:
        session.stop(timeout=2)


def entry(case_id=21, steps=None, host='https://example.test/a', **extra):
    data = {
        'case_id': case_id, 'index': 0, 'name': f'前置{case_id}', 'host': host,
        'source_session_id': 5, 'source_deleted': False,
        'steps': steps if steps is not None else [{'action': 'open', 'value': host}],
        'steps_fingerprint': 'b' * 64, 'storage_state': None, 'secrets': {},
        'error': None, 'last_duration_ms': 1000,
    }
    data.update(extra)
    return data


def prep_config(entries=None, **extra):
    plan = {
        'attempt_id': ATTEMPT_ID, 'plan_fingerprint': FINGERPRINT,
        'deadline_ts': time.time() + 120, 'entries': entries or [entry()],
        'estimated_ms': 1000, 'timeout_seconds': 120,
        'host': 'https://main.example.test',
        'viewport': {'width': 800, 'height': 600},
        'ignore_https_errors': False,
    }
    plan.update(extra)
    return {'host': 'https://main.example.test', 'viewport': {'width': 800, 'height': 600},
            'pre_chain': plan}


def recorder_scripts(context):
    return [call.args[0] for call in context.add_init_script.call_args_list
            if call.args and '__recorderInjected' in str(call.args[0])]


def recorder_evals(page):
    return [call.args[0] for call in page.evaluate.call_args_list
            if call.args and '__recorderInjected' in str(call.args[0])]


def test_prechain_start_skips_recorder_and_defers_host_navigation(prep_stack):
    stack, create_session = prep_stack
    session, events = create_session(element_provider=object())

    result = session.start('session-1', prep_config())
    try:
        assert result['ok'] is True
        assert result.get('preparing') is True
        assert recorder_scripts(stack.context) == []
        # 主 host 不预先导航；链内 open 步导航到前置自己的地址
        assert stack.page.goto.call_args_list[0].args[0] == 'https://example.test/a'
        assert all(call.args[0] != 'https://main.example.test'
                   for call in stack.page.goto.call_args_list)
        assert stack.browser.new_context.call_args.kwargs['viewport'] == {
            'width': 800, 'height': 600}
        assert events.wait_names(['started', 'result'], timeout=10)
        payload = events.wait_for('result')
        assert payload['ok'] is True
    finally:
        session.stop(timeout=10)


def test_prechain_runs_entries_in_order_with_progress_sequence(prep_stack):
    stack, create_session = prep_stack
    session, events = create_session(element_provider=FakeElementProvider())
    entries = [
        entry(case_id=21, host='https://a.example.test',
              steps=[{'action': 'wait', 'value': 0}]),
        entry(case_id=22, index=1, host='https://b.example.test',
              steps=[{'action': 'wait', 'value': 0}]),
    ]
    result = session.start('session-2', prep_config(entries=entries))
    try:
        assert result['ok'] is True
        assert events.wait_names(['started', 'result'], timeout=10)
        visits = [call.args[0] for call in stack.page.goto.call_args_list]
        assert visits == ['https://a.example.test', 'https://b.example.test']
        progresses = [payload for _sid, event, payload in events.snapshot()
                      if event == 'progress']
        assert [item['progress_seq'] for item in progresses] == [1, 2, 3, 4]
        assert progresses[0] == {'progress_seq': 1, 'current_index': 0,
                                 'current_case_id': 21, 'completed': []}
        assert progresses[1] == {'progress_seq': 2, 'current_index': 1,
                                 'current_case_id': None, 'completed': [21]}
        assert progresses[3] == {'progress_seq': 4, 'current_index': 2,
                                 'current_case_id': None, 'completed': [21, 22]}
    finally:
        session.stop(timeout=10)


def test_prechain_extract_vars_and_empty_values_are_not_set(prep_stack, monkeypatch):
    stack, create_session = prep_stack
    element = MagicMock(name='element')
    element.inner_text.return_value = '  ORDER-77 \n'
    monkeypatch.setattr(browser_module.tools_mod, 'find_element',
                        MagicMock(return_value=element))
    steps = [
        {'action': 'open', 'value': 'https://example.test/a'},
        {'action': 'assert_text', 'element_id': 5, 'input_value': '',
         'extra': {'extract_var': 'order'}},
        {'action': 'assert_visible', 'element_id': 6,
         'extra': {'extract_var': 'blank'}},
    ]
    element.inner_text.side_effect = ['  ORDER-77 \n', '   ']
    session, events = create_session(element_provider=MagicMock())
    result = session.start('session-3', prep_config(entries=[entry(steps=steps)]))
    try:
        assert result['ok'] is True
        payload = events.wait_for('result', timeout=10)
        assert payload['ok'] is True
        assert payload['chain_vars'] == {'order': 'ORDER-77'}
    finally:
        session.stop(timeout=10)


def test_prechain_failure_stops_remaining_entries(prep_stack):
    stack, create_session = prep_stack
    stack.page.goto.side_effect = RuntimeError('net::ERR_NAME_NOT_RESOLVED')
    session, events = create_session(element_provider=object())
    entries = [entry(case_id=21), entry(case_id=22, index=1)]
    result = session.start('session-4', prep_config(entries=entries))
    try:
        assert result['ok'] is True
        payload = events.wait_for('result', timeout=10)
        assert payload['ok'] is False
        assert payload['error']['category'] == 'navigation'
        assert payload['error']['case_id'] == 21
        assert 'chain_vars' not in payload or not payload.get('chain_vars')
        assert len(stack.page.goto.call_args_list) == 1  # 第二个前置不执行
        assert events.wait_for('cleanup', timeout=10)['cleanup_state'] == 'cleaned'
    finally:
        session.stop(timeout=10)


def test_entry_error_blocks_before_any_step(prep_stack):
    stack, create_session = prep_stack
    session, events = create_session(element_provider=object())
    entries = [entry(case_id=21, error='前置来源已删除，需重新绑定', steps=[])]
    result = session.start('session-5', prep_config(entries=entries))
    try:
        assert result['ok'] is True
        payload = events.wait_for('result', timeout=10)
        assert payload['ok'] is False
        assert '重新绑定' in payload['error']['message']
        assert stack.page.goto.call_count == 0
    finally:
        session.stop(timeout=10)


def test_arm_injects_init_script_then_each_existing_page_once(prep_stack):
    stack, create_session = prep_stack
    second_page = MagicMock(name='second-page')
    second_page.is_closed.return_value = False
    second_page.evaluate.return_value = None
    session, events = create_session(element_provider=object())
    result = session.start('session-6', prep_config())
    try:
        assert result['ok'] is True
        assert events.wait_for('result', timeout=10)['ok'] is True
        # arm 前已存在的页面（arm 时逐页注入）
        stack.context.pages = [stack.page, second_page]

        armed = session.arm_recorder()
        assert armed == {'ok': True, 'pages': 2}
        assert len(recorder_scripts(stack.context)) == 1
        assert len(recorder_evals(stack.page)) == 1
        assert len(recorder_evals(second_page)) == 1
        assert events.wait_for('armed', timeout=10)['pages'] == 2

        # 重复 arm（断线重连补发/重复指令）：会话级幂等，不再重复绑定
        assert session.arm_recorder() == {'ok': True, 'pages': 2, 'already_armed': True}
        assert len(recorder_scripts(stack.context)) == 1
        assert len(recorder_evals(stack.page)) == 1
        assert events.names().count('armed') == 1
    finally:
        session.stop(timeout=10)


def test_arm_failure_on_any_existing_page_does_not_report_armed(prep_stack):
    stack, create_session = prep_stack
    broken = MagicMock(name='broken-page')
    broken.is_closed.return_value = False
    broken.evaluate.side_effect = RuntimeError('Target page closed')
    session, events = create_session(element_provider=object())
    result = session.start('session-7', prep_config())
    try:
        assert result['ok'] is True
        assert events.wait_for('result', timeout=10)['ok'] is True
        stack.context.pages = [stack.page, broken]

        armed = session.arm_recorder()
        assert armed['ok'] is False
        assert armed['code'] == 'arm_failed'
        assert 'armed' not in events.names()
        assert events.wait_for('cleanup', timeout=10) is not None
    finally:
        session.stop(timeout=10)


def test_prechain_stop_aborts_wait_step_and_reports_cleaned(prep_stack):
    stack, create_session = prep_stack
    session, events = create_session(element_provider=object())
    steps = [{'action': 'open', 'value': 'https://example.test/a'},
             {'action': 'wait', 'value': 30}]
    started = time.monotonic()
    result = session.start('session-8', prep_config(entries=[entry(steps=steps)]))
    try:
        assert result['ok'] is True
        assert events.wait_for('started', timeout=10) is not None
        session.stop(timeout=10)
        elapsed = time.monotonic() - started
        assert elapsed < 15, f'取消未中断等待步（耗时 {elapsed:.1f}s）'
        assert events.wait_for('cleanup', timeout=10)['cleanup_state'] == 'cleaned'
        assert session.is_active is False
    finally:
        session.stop(timeout=10)


def test_prechain_missing_element_provider_is_blocked_with_clear_error(prep_stack):
    stack, create_session = prep_stack
    session, events = create_session()  # 未绑定元素通道
    steps = [{'action': 'click', 'element_id': 5}]
    result = session.start('session-9', prep_config(entries=[entry(steps=steps)]))
    try:
        assert result['ok'] is True
        payload = events.wait_for('result', timeout=10)
        assert payload['ok'] is False
        assert payload['error']['code'] == 'element_provider_unavailable'
        assert 'element_provider' in payload['error']['message']
        assert stack.page.locator.call_count == 0
    finally:
        session.stop(timeout=10)


def test_prechain_upload_without_file_channel_is_blocked(prep_stack):
    stack, create_session = prep_stack
    session, events = create_session(element_provider=FakeElementProvider(),
                                     file_channel=None)
    steps = [{'action': 'upload', 'element_id': 5,
              'extra': {'filenames': ['a.txt']}}]
    result = session.start('session-10', prep_config(entries=[entry(steps=steps)]))
    try:
        assert result['ok'] is True
        payload = events.wait_for('result', timeout=10)
        assert payload['ok'] is False
        assert payload['error']['code'] == 'file_channel_unavailable'
        assert 'file_channel' in payload['error']['message']
    finally:
        session.stop(timeout=10)


def test_prechain_deadline_stops_chain_with_timeout(prep_stack):
    stack, create_session = prep_stack
    session, events = create_session(element_provider=object())
    config = prep_config(entries=[entry(steps=[
        {'action': 'open', 'value': 'https://example.test/a'},
        {'action': 'wait', 'value': 30}])])
    config['pre_chain']['deadline_ts'] = time.time() + 0.5
    result = session.start('session-11', config)
    try:
        assert result['ok'] is True
        payload = events.wait_for('result', timeout=10)
        assert payload['ok'] is False
        assert payload['error']['category'] == 'timeout'
    finally:
        session.stop(timeout=10)


def test_prechain_reuses_single_context_and_never_refreshes(prep_stack):
    stack, create_session = prep_stack
    session, events = create_session(element_provider=object())
    result = session.start('session-12', prep_config(
        entries=[entry(case_id=21, host='https://a.example.test'),
                 entry(case_id=22, index=1, host='https://a.example.test/next')]))
    try:
        assert result['ok'] is True
        assert events.wait_for('result', timeout=10)['ok'] is True
        assert stack.browser.new_context.call_count == 1
        assert stack.context.new_page.call_count == 1
        assert stack.page.reload.call_count == 0
    finally:
        session.stop(timeout=10)
