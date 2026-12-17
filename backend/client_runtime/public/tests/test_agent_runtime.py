import asyncio
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from agent_runtime.config import AgentConfig
from agent_runtime.protocol import create_message, decode_message, encode_message
from agent_runtime.registration import BindingRequired, RegistrationError
from agent_runtime.runtime import AgentRuntime


class FakeBrowser:
    def __init__(self, on_step, on_error, on_stop_requested, file_channel=None):
        self.on_step = on_step
        self.on_error = on_error
        self.on_stop_requested = on_stop_requested
        self.file_channel = file_channel
        self.active = False
        self.start_calls = []
        self.execute_calls = []
        self.stop_calls = []
        self.start_result = {'ok': True, 'browser': 'chromium'}

    @property
    def is_active(self):
        return self.active

    def start(self, session_id, config):
        self.start_calls.append((session_id, config))
        self.active = self.start_result.get('ok', False)
        return dict(self.start_result)

    def execute(self, action, timeout=15):
        self.execute_calls.append((action, timeout))
        return {'ok': True, 'action': action}

    def stop(self, timeout=10):
        self.stop_calls.append(timeout)
        self.active = False


class FakeWebSocket:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.sent = []
        self.closed = False
        self.on_send = None

    def push(self, message_type, payload=None):
        message = create_message(message_type, 1, payload or {})
        self.incoming.put_nowait(encode_message(message))

    async def send(self, raw):
        message = decode_message(raw)
        self.sent.append(message)
        if self.on_send is not None:
            self.on_send(message)

    async def recv(self):
        return await self.incoming.get()

    async def close(self):
        self.closed = True


class AuthThenFailWebSocket(FakeWebSocket):
    def __init__(self, failure):
        super().__init__()
        self.failure = failure
        self.recv_count = 0
        self.incoming.put_nowait(encode_message(create_message('auth_ok', 1)))

    async def recv(self):
        self.recv_count += 1
        if self.recv_count > 1:
            raise self.failure()
        return await super().recv()


class FakeCloseFrame:
    def __init__(self, code):
        self.code = code


class FakeConnectionClosed(OSError):
    def __init__(self, code):
        super().__init__(f'connection closed: {code}')
        self.rcvd = FakeCloseFrame(code)


def transport_closed():
    return OSError('transport closed')


def fail_after(clock_state, seconds, failure):
    def drop():
        clock_state[0] += seconds
        return failure()
    return drop


def make_config(tmp_path, **overrides):
    values = {
        'server': 'http://platform.test',
        'name': 'local-agent',
        'token_path': tmp_path / 'agent_token',
    }
    values.update(overrides)
    return AgentConfig(**values)


def save_identity(runtime, agent_id=7, token='saved-token'):
    runtime.token_store.save({
        'agent_id': agent_id,
        'client_token': token,
        'server_url': runtime.config.server_url,
    })


def command(message_type, payload, seq=1):
    return create_message(message_type, seq, payload, ts=1.0)


async def wait_for(predicate, timeout=2):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(poll(), timeout)


def test_registration_reuses_identity_and_reregisters_for_server_change(tmp_path):
    calls = []

    def register(config):
        calls.append(config.server_url)
        return {
            'agent_id': len(calls),
            'client_token': f'token-{len(calls)}',
        }

    config = make_config(tmp_path, bind_code='bind-code')
    first = AgentRuntime(config, register_client=register)
    assert first.bootstrap()['client_token'] == 'token-1'

    second = AgentRuntime(config, register_client=register)
    assert second.bootstrap()['client_token'] == 'token-1'
    assert calls == ['http://platform.test']

    other_config = make_config(
        tmp_path, server='http://other.test', bind_code='other-code')
    third = AgentRuntime(other_config, register_client=register)
    assert third.bootstrap()['client_token'] == 'token-2'
    assert calls == ['http://platform.test', 'http://other.test']
    assert third.token_store.load(other_config.server_url)['agent_id'] == 2


def test_401_clears_local_token_and_requires_rebinding(tmp_path, caplog):
    async def scenario():
        connections = []
        registrations = []

        def ws_factory(url):
            ws = FakeWebSocket()
            connections.append((url, ws))
            ws.push('auth_error', {'code': 401})
            return ws

        def register(config):
            registrations.append(config.server_url)
            return {'agent_id': 7, 'client_token': 'replacement-token'}

        runtime = AgentRuntime(
            make_config(tmp_path),
            ws_factory=ws_factory,
            register_client=register,
        )
        save_identity(runtime, token='expired-token')

        with caplog.at_level(logging.DEBUG):
            with pytest.raises(BindingRequired, match='请到平台重新生成绑定命令'):
                await asyncio.wait_for(runtime.run(), 2)

        assert len(connections) == 1
        assert connections[0][1].sent[0]['payload'] == {
            'agent_id': 7, 'token': 'expired-token',
        }
        assert '/ws/agent/7/' in connections[0][0]
        assert 'token' not in connections[0][0]
        assert registrations == []
        assert runtime._identity is None
        assert runtime.token_store.load(runtime.config.server_url) is None
        assert not (tmp_path / 'agent_token').exists()
        logged = caplog.text
        assert 'expired-token' not in logged
        assert 'replacement-token' not in logged

    asyncio.run(scenario())


def test_bootstrap_without_token_or_bind_code_requires_binding(tmp_path):
    runtime = AgentRuntime(
        make_config(tmp_path),
        register_client=lambda config: pytest.fail('缺少绑定码时不应注册'),
    )

    with pytest.raises(BindingRequired, match='请到平台重新生成绑定命令'):
        runtime.bootstrap()

    assert runtime.token_store.load(runtime.config.server_url) is None


def test_run_without_token_or_bind_code_exits_binding_required(tmp_path):
    async def scenario():
        runtime = AgentRuntime(
            make_config(tmp_path),
            ws_factory=lambda url: pytest.fail('无凭证时不应建立 WS 连接'),
            register_client=lambda config: pytest.fail('无绑定码时不应注册'),
        )

        with pytest.raises(BindingRequired, match='请到平台重新生成绑定命令'):
            await asyncio.wait_for(runtime.run(), 2)

    asyncio.run(scenario())


def test_auth_timeout_uses_backoff_without_clearing_identity(tmp_path):
    async def scenario():
        delays = []
        ws = FakeWebSocket()

        async def sleep(delay):
            delays.append(delay)
            runtime.stop()

        runtime = AgentRuntime(
            make_config(tmp_path, request_timeout=0.01),
            ws_factory=lambda url: ws,
            sleep=sleep,
        )
        save_identity(runtime)

        await asyncio.wait_for(runtime.run(), 2)

        assert delays == [1.0]
        assert ws.closed
        assert runtime.token_store.load(runtime.config.server_url)['client_token'] == 'saved-token'

    asyncio.run(scenario())


def test_reconnect_backoff_is_injected_and_capped_progression(tmp_path):
    async def scenario():
        delays = []
        attempts = []

        def ws_factory(url):
            attempts.append(url)
            raise OSError('offline')

        async def sleep(delay):
            delays.append(delay)
            if len(delays) == 3:
                runtime.stop()

        runtime = AgentRuntime(
            make_config(tmp_path), ws_factory=ws_factory, sleep=sleep)
        save_identity(runtime)

        await asyncio.wait_for(runtime.run(), 2)

        assert delays == [1.0, 2.0, 4.0]
        assert len(attempts) == 3

    asyncio.run(scenario())


def test_default_ws_factory_disables_proxy_and_keeps_injection(tmp_path, monkeypatch):
    calls = []

    def fake_connect(url, **kwargs):
        calls.append((url, kwargs))
        return 'connection'

    monkeypatch.setattr('agent_runtime.runtime.websockets.connect', fake_connect)

    runtime = AgentRuntime(make_config(tmp_path))
    assert runtime.ws_factory('ws://platform.test/ws/agent/7/') == 'connection'
    assert calls == [('ws://platform.test/ws/agent/7/', {'proxy': None})]

    injected = AgentRuntime(
        make_config(tmp_path), ws_factory=lambda url: f'injected:{url}')
    assert injected.ws_factory('ws://platform.test/ws/agent/7/') == (
        'injected:ws://platform.test/ws/agent/7/')
    assert calls == [('ws://platform.test/ws/agent/7/', {'proxy': None})]


def test_heartbeat_is_queued_for_single_writer(tmp_path):
    async def scenario():
        delays = []

        async def sleep(delay):
            delays.append(delay)
            if len(delays) > 1:
                await asyncio.Future()

        runtime = AgentRuntime(make_config(tmp_path), sleep=sleep, clock=lambda: 55.0)
        runtime._outbound_ready = asyncio.Event()
        ws = FakeWebSocket()
        heartbeat_task = asyncio.create_task(runtime._heartbeat_loop())
        await wait_for(lambda: len(runtime.pending_messages) == 1)
        assert ws.sent == []

        writer_task = asyncio.create_task(runtime._writer_loop(ws))
        await wait_for(lambda: len(ws.sent) == 1)
        for task in (heartbeat_task, writer_task):
            task.cancel()
        await asyncio.gather(heartbeat_task, writer_task, return_exceptions=True)

        assert delays[0] == 30.0
        assert ws.sent[0] == {
            'type': 'heartbeat', 'seq': 1, 'ts': 55.0,
            'payload': {'busy': False, 'session_id': None},
        }
        assert runtime.pending_messages == ()

    asyncio.run(scenario())


def test_session_busy_execute_action_and_stop(tmp_path):
    async def scenario():
        browsers = []

        def browser_factory(**callbacks):
            browser = FakeBrowser(**callbacks)
            browsers.append(browser)
            return browser

        runtime = AgentRuntime(
            make_config(tmp_path), browser_factory=browser_factory, clock=lambda: 10.0)

        await runtime.handle_message(command('start_session', {
            'session_id': 11, 'config': {'host': 'https://example.test'},
        }, seq=101))
        await runtime.handle_message(command('start_session', {
            'session_id': 12, 'config': {},
        }, seq=102))
        await runtime.handle_message(command('execute_action', {
            'session_id': 11, 'action': {'type': 'click', 'selector': '#save'},
        }, seq=103))
        await runtime.handle_message(command(
            'stop_session', {'session_id': 11}, seq=104))

        messages = [message for message in runtime.pending_messages]
        assert [message['type'] for message in messages] == [
            'session_ready', 'agent_busy', 'action_result', 'session_closed',
        ]
        assert [message['seq'] for message in messages] == [1, 2, 3, 4]
        assert [message['payload']['request_seq'] for message in messages] == [
            101, 102, 103, 104,
        ]
        assert all(message['ts'] == 10.0 for message in messages)
        assert messages[0]['payload']['session_id'] == 11
        assert messages[1]['payload']['active_session_id'] == 11
        assert messages[2]['payload']['action']['selector'] == '#save'
        assert not runtime.is_busy
        assert len(browsers) == 1
        assert browsers[0].start_calls == [(11, {'host': 'https://example.test'})]
        assert browsers[0].execute_calls == [(
            {'type': 'click', 'selector': '#save'}, 15.0,
        )]
        assert browsers[0].stop_calls == [10.0]

    asyncio.run(scenario())


def test_receiver_reports_protocol_error_and_continues(tmp_path, caplog):
    async def scenario():
        browsers = []

        def browser_factory(**callbacks):
            browser = FakeBrowser(**callbacks)
            browsers.append(browser)
            return browser

        runtime = AgentRuntime(make_config(tmp_path), browser_factory=browser_factory)
        ws = FakeWebSocket()
        ws.incoming.put_nowait('{bad-json')
        ws.incoming.put_nowait(encode_message(command('start_session', {
            'session_id': 'invalid', 'password': 'do-not-expose',
        }, seq=41)))
        ws.incoming.put_nowait(encode_message(command('start_session', {
            'session_id': 42, 'config': {},
        }, seq=42)))

        with caplog.at_level(logging.DEBUG):
            task = asyncio.create_task(runtime._receiver_loop(ws))
            await wait_for(lambda: len(runtime.pending_messages) == 3)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        messages = runtime.pending_messages
        assert [message['type'] for message in messages] == [
            'protocol_error', 'protocol_error', 'session_ready',
        ]
        assert messages[0]['payload']['request_seq'] is None
        assert messages[1]['payload']['request_seq'] == 41
        assert messages[2]['payload']['request_seq'] == 42
        assert 'do-not-expose' not in str(messages[:2])
        assert 'do-not-expose' not in caplog.text
        assert not ws.closed

    asyncio.run(scenario())


@pytest.mark.parametrize('start_result', [
    {'ok': False, 'code': 'launch_failed', 'error': 'launch failed'},
    {'code': 'missing_ok'},
])
def test_start_failure_emits_session_error_and_releases_busy(tmp_path, start_result):
    async def scenario():
        browsers = []
        current_result = start_result

        def browser_factory(**callbacks):
            browser = FakeBrowser(**callbacks)
            browser.start_result = dict(current_result)
            browsers.append(browser)
            return browser

        runtime = AgentRuntime(make_config(tmp_path), browser_factory=browser_factory)
        await runtime.handle_message(command('start_session', {
            'session_id': 51, 'config': {},
        }, seq=51))

        assert [message['type'] for message in runtime.pending_messages] == ['session_error']
        assert runtime.pending_messages[0]['payload']['request_seq'] == 51
        assert not runtime.is_busy
        assert browsers[0].stop_calls == [10.0]

        current_result = {'ok': True}
        await runtime.handle_message(command('start_session', {
            'session_id': 52, 'config': {},
        }, seq=52))
        assert runtime.pending_messages[-1]['type'] == 'session_ready'
        assert runtime.pending_messages[-1]['payload']['request_seq'] == 52
        assert len(browsers) == 2

    asyncio.run(scenario())


def test_steps_emitted_during_start_are_replayed_after_session_ready(tmp_path):
    async def scenario():
        browsers = []
        seen_buffer = []

        class RecordingBrowser(FakeBrowser):
            steps = (
                {'action': 'click', 'selector': '#one'},
                {'action': 'fill', 'selector': '#two'},
            )

            def start(self, session_id, config):
                self.start_calls.append((session_id, config))
                for step in self.steps:
                    self.on_step(session_id, step)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    buffer = runtime._step_buffer
                    if buffer is not None and len(buffer) >= len(self.steps):
                        break
                    time.sleep(0.005)
                seen_buffer.append(list(runtime._step_buffer or ()))
                self.active = True
                return {'ok': True}

        def browser_factory(**callbacks):
            browser = RecordingBrowser(**callbacks)
            browsers.append(browser)
            return browser

        runtime = AgentRuntime(make_config(tmp_path), browser_factory=browser_factory)
        runtime._loop = asyncio.get_running_loop()
        runtime._browser_executor = ThreadPoolExecutor(max_workers=1)
        try:
            await runtime.handle_message(command('start_session', {
                'session_id': 61, 'config': {},
            }, seq=61))
        finally:
            runtime._browser_executor.shutdown(wait=True)
            runtime._browser_executor = None

        assert seen_buffer == [[
            (61, {'action': 'click', 'selector': '#one'}),
            (61, {'action': 'fill', 'selector': '#two'}),
        ]]
        messages = runtime.pending_messages
        assert [message['type'] for message in messages] == [
            'session_ready', 'session_step', 'session_step',
        ]
        assert messages[0]['payload']['request_seq'] == 61
        assert [
            message['payload']['step']['selector'] for message in messages[1:]
        ] == ['#one', '#two']
        assert runtime._step_buffer is None

    asyncio.run(scenario())


def test_start_failure_discards_steps_buffered_during_start(tmp_path):
    async def scenario():
        class FailingBrowser(FakeBrowser):
            def start(self, session_id, config):
                self.start_calls.append((session_id, config))
                self.on_step(session_id, {'action': 'click', 'selector': '#one'})
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    buffer = runtime._step_buffer
                    if buffer:
                        break
                    time.sleep(0.005)
                return {'ok': False, 'code': 'launch_failed', 'error': 'launch failed'}

        runtime = AgentRuntime(
            make_config(tmp_path),
            browser_factory=lambda **callbacks: FailingBrowser(**callbacks),
        )
        runtime._loop = asyncio.get_running_loop()
        runtime._browser_executor = ThreadPoolExecutor(max_workers=1)
        try:
            await runtime.handle_message(command('start_session', {
                'session_id': 62, 'config': {},
            }, seq=62))
        finally:
            runtime._browser_executor.shutdown(wait=True)
            runtime._browser_executor = None

        assert [message['type'] for message in runtime.pending_messages] == [
            'session_error',
        ]
        assert runtime.pending_messages[0]['payload']['request_seq'] == 62
        assert runtime.pending_messages[0]['payload']['code'] == 'launch_failed'
        assert runtime._step_buffer is None
        assert not runtime.is_busy

    asyncio.run(scenario())


def test_stop_session_discards_steps_buffered_during_start(tmp_path):
    async def scenario():
        browser = FakeBrowser(
            on_step=lambda *_: None,
            on_error=lambda *_: None,
            on_stop_requested=lambda *_: None,
        )
        runtime = AgentRuntime(make_config(tmp_path))
        runtime._session_id = 41
        runtime._browser = browser
        runtime._step_buffer = [(41, {'action': 'click', 'selector': '#buffered'})]

        await runtime._stop_session(41, request_seq=42)

        assert runtime._step_buffer is None
        assert [message['type'] for message in runtime.pending_messages] == [
            'session_closed',
        ]
        assert runtime.pending_messages[0]['payload']['request_seq'] == 42
        assert not runtime.is_busy

    asyncio.run(scenario())


def test_idle_connection_reports_empty_session_state(tmp_path):
    """D2：新进程/无会话时连上也要声明空现场（服务端据此对账旧会话）。"""
    async def scenario():
        ws = FakeWebSocket()
        ws.push('auth_ok')
        state_sent = asyncio.Event()

        def on_send(message):
            if message['type'] == 'session_state':
                state_sent.set()
        ws.on_send = on_send

        async def sleep(_delay):
            await asyncio.Future()

        runtime = AgentRuntime(
            make_config(tmp_path),
            ws_factory=lambda url: ws,
            sleep=sleep,
        )
        save_identity(runtime)
        task = asyncio.create_task(runtime.run())
        await asyncio.wait_for(state_sent.wait(), 2)
        runtime.stop()
        await asyncio.wait_for(task, 2)

        assert ws.sent[0]['type'] == 'auth'
        assert [message['type'] for message in ws.sent[1:]] == ['session_state']
        assert ws.sent[-1]['payload'] == {'session_id': None, 'active': False}

    asyncio.run(scenario())


def test_disconnected_outbound_buffer_flushes_and_reports_session_state(tmp_path):
    async def scenario():
        browsers = []

        def browser_factory(**callbacks):
            browser = FakeBrowser(**callbacks)
            browsers.append(browser)
            return browser

        ws = FakeWebSocket()
        ws.push('auth_ok')
        state_sent = asyncio.Event()

        def on_send(message):
            if message['type'] == 'session_state':
                state_sent.set()
        ws.on_send = on_send

        async def sleep(_delay):
            await asyncio.Future()

        runtime = AgentRuntime(
            make_config(tmp_path),
            ws_factory=lambda url: ws,
            browser_factory=browser_factory,
            sleep=sleep,
        )
        save_identity(runtime)
        await runtime.handle_message(command('start_session', {
            'session_id': 21, 'config': {},
        }))
        browsers[0].on_step(21, {'action': 'click', 'selector': '#record'})
        assert not ws.sent

        task = asyncio.create_task(runtime.run())
        await asyncio.wait_for(state_sent.wait(), 2)
        runtime.stop()
        await asyncio.wait_for(task, 2)

        assert ws.sent[0]['type'] == 'auth'
        assert [message['type'] for message in ws.sent[1:]] == [
            'session_ready', 'session_step', 'session_state',
        ]
        assert ws.sent[-1]['payload'] == {'session_id': 21, 'active': True}
        assert ws.closed
        assert browsers[0].stop_calls == [10.0]

    asyncio.run(scenario())


def test_outbound_buffer_is_bounded(tmp_path):
    runtime = AgentRuntime(make_config(tmp_path, outbound_buffer_size=2))

    runtime._emit('session_step', {'session_id': 1, 'step': {'seq': 1}})
    runtime._emit('session_step', {'session_id': 1, 'step': {'seq': 2}})
    runtime._emit('session_step', {'session_id': 1, 'step': {'seq': 3}})

    assert len(runtime.pending_messages) == 2
    assert [message['payload']['step']['seq'] for message in runtime.pending_messages] == [2, 3]


def test_outbound_buffer_protects_critical_responses(tmp_path, caplog):
    runtime = AgentRuntime(make_config(tmp_path, outbound_buffer_size=3))
    with caplog.at_level(logging.WARNING):
        runtime._emit('session_step', {'session_id': 1, 'step': {'seq': 1}})
        runtime._emit('heartbeat', {})
        runtime._emit('session_step', {'session_id': 1, 'step': {'seq': 2}})
        runtime._emit('session_closed', {'session_id': 1})

    assert [message['type'] for message in runtime.pending_messages] == [
        'heartbeat', 'session_step', 'session_closed',
    ]
    assert runtime.pending_messages[1]['payload']['step']['seq'] == 2
    assert 'session_step' in caplog.text

    critical_only = AgentRuntime(make_config(tmp_path, outbound_buffer_size=2))
    critical_only._emit('session_ready', {'session_id': 1})
    critical_only._emit('action_result', {'session_id': 1})
    critical_only._emit('heartbeat', {})
    critical_only._emit('session_step', {'session_id': 1, 'step': {}})
    assert [message['type'] for message in critical_only.pending_messages] == [
        'session_ready', 'action_result',
    ]


@pytest.mark.parametrize('code,expected_type', [
    ('browser_crashed', 'browser_crashed'),
    ('session_error', 'session_error'),
])
def test_browser_error_callback_cleans_up_once_and_allows_restart(
        tmp_path, code, expected_type):
    async def scenario():
        browsers = []

        def browser_factory(**callbacks):
            browser = FakeBrowser(**callbacks)
            browsers.append(browser)
            return browser

        runtime = AgentRuntime(make_config(tmp_path), browser_factory=browser_factory)
        await runtime.handle_message(command('start_session', {
            'session_id': 31, 'config': {},
        }))

        browsers[0].on_error(31, code, 'browser exited')
        await wait_for(lambda: browsers[0].stop_calls == [10.0])

        assert runtime.pending_messages[-1]['type'] == expected_type
        assert runtime.pending_messages[-1]['payload']['code'] == code
        assert not runtime.is_busy
        assert runtime._browser is None

        browsers[0].on_error(31, code, 'duplicate')
        await asyncio.sleep(0.01)
        assert browsers[0].stop_calls == [10.0]
        assert sum(
            message['type'] == expected_type for message in runtime.pending_messages) == 1

        await runtime.handle_message(command('start_session', {
            'session_id': 32, 'config': {},
        }, seq=32))
        assert len(browsers) == 2
        assert runtime.pending_messages[-1]['type'] == 'session_ready'
        assert runtime.pending_messages[-1]['payload']['request_seq'] == 32

    asyncio.run(scenario())


@pytest.mark.parametrize('reconnect_max,expected', [
    (60.0, [1.0, 2.0, 4.0]),
    (3.0, [1.0, 2.0, 3.0]),
])
def test_registration_failure_backoff_escalates_and_is_capped(
        tmp_path, reconnect_max, expected):
    async def scenario():
        delays = []
        attempts = []

        def ws_factory(url):
            raise AssertionError('注册成功前不应建立 WS 连接')

        def register(config):
            attempts.append(config.server_url)
            raise RegistrationError('register unavailable')

        async def sleep(delay):
            delays.append(delay)
            if len(delays) == len(expected):
                runtime.stop()

        runtime = AgentRuntime(
            make_config(
                tmp_path, reconnect_max=reconnect_max, bind_code='bind-code'),
            ws_factory=ws_factory, register_client=register, sleep=sleep)

        await asyncio.wait_for(runtime.run(), 2)

        assert attempts == ['http://platform.test'] * len(expected)
        assert delays == expected

    asyncio.run(scenario())


def test_authenticated_fast_disconnect_keeps_backoff_progression(tmp_path):
    async def scenario():
        delays = []
        clock = [0.0]

        def ws_factory(url):
            return AuthThenFailWebSocket(fail_after(clock, 5.0, transport_closed))

        async def sleep(delay):
            if delay == runtime.config.heartbeat_interval:
                await asyncio.Future()
            delays.append(delay)
            if len(delays) == 3:
                runtime.stop()

        runtime = AgentRuntime(
            make_config(tmp_path, heartbeat_interval=1000.0),
            ws_factory=ws_factory, sleep=sleep, clock=lambda: clock[0])
        save_identity(runtime)

        await asyncio.wait_for(runtime.run(), 2)

        assert delays == [1.0, 2.0, 4.0]
        assert clock[0] == 15.0

    asyncio.run(scenario())


def test_stable_connection_resets_backoff_to_initial(tmp_path):
    async def scenario():
        delays = []
        clock = [0.0]
        behaviors = iter(['offline', 'offline', 'stable', 'quick'])

        def ws_factory(url):
            behavior = next(behaviors)
            if behavior == 'offline':
                raise OSError('offline')
            seconds = 35.0 if behavior == 'stable' else 5.0
            return AuthThenFailWebSocket(fail_after(clock, seconds, transport_closed))

        async def sleep(delay):
            if delay == runtime.config.heartbeat_interval:
                await asyncio.Future()
            delays.append(delay)
            if len(delays) == 4:
                runtime.stop()

        runtime = AgentRuntime(
            make_config(tmp_path, heartbeat_interval=1000.0),
            ws_factory=ws_factory, sleep=sleep, clock=lambda: clock[0])
        save_identity(runtime)

        await asyncio.wait_for(runtime.run(), 2)

        assert delays == [1.0, 2.0, 1.0, 2.0]

    asyncio.run(scenario())


def test_stable_connection_before_disconnect_resets_reconnect_delay(tmp_path):
    async def scenario():
        delays = []
        clock = [0.0]
        behaviors = iter(['offline', 'offline', 'stable', 'offline'])

        def ws_factory(url):
            behavior = next(behaviors)
            if behavior == 'offline':
                raise OSError('offline')
            seconds = 35.0 if behavior == 'stable' else 5.0
            return AuthThenFailWebSocket(fail_after(clock, seconds, transport_closed))

        async def sleep(delay):
            if delay == runtime.config.heartbeat_interval:
                await asyncio.Future()
            delays.append(delay)
            if len(delays) == 4:
                runtime.stop()

        runtime = AgentRuntime(
            make_config(tmp_path, heartbeat_interval=1000.0),
            ws_factory=ws_factory, sleep=sleep, clock=lambda: clock[0])
        save_identity(runtime)

        await asyncio.wait_for(runtime.run(), 2)

        assert delays == [1.0, 2.0, 1.0, 2.0]
        assert clock[0] == 35.0

    asyncio.run(scenario())


@pytest.mark.parametrize('close_code', [401, 4401])
def test_authenticated_close_with_auth_code_requires_rebinding(
        tmp_path, close_code):
    async def scenario():
        connections = []
        registrations = []

        def ws_factory(url):
            ws = AuthThenFailWebSocket(lambda: FakeConnectionClosed(close_code))
            connections.append(ws)
            return ws

        def register(config):
            registrations.append(config.server_url)
            return {'agent_id': 7, 'client_token': 'fresh-token'}

        runtime = AgentRuntime(
            make_config(tmp_path),
            ws_factory=ws_factory, register_client=register)
        save_identity(runtime, token='stale-token')

        with pytest.raises(BindingRequired, match='请到平台重新生成绑定命令'):
            await asyncio.wait_for(runtime.run(), 2)

        assert len(connections) == 1
        assert connections[0].sent[0]['payload']['token'] == 'stale-token'
        assert registrations == []
        assert runtime.token_store.load(runtime.config.server_url) is None
        assert not (tmp_path / 'agent_token').exists()

    asyncio.run(scenario())


def test_superseded_close_4009_exits_without_rebinding(tmp_path, caplog):
    """P3：被同 Agent 的其它进程顶掉（4009）→ 正常退出，不重连、不清令牌"""
    async def scenario():
        connections = []
        delays = []

        def ws_factory(url):
            ws = AuthThenFailWebSocket(lambda: FakeConnectionClosed(4009))
            connections.append(ws)
            return ws

        async def sleep(delay):
            if delay == runtime.config.heartbeat_interval:
                await asyncio.Future()
            delays.append(delay)
            runtime.stop()

        runtime = AgentRuntime(
            make_config(tmp_path), ws_factory=ws_factory, sleep=sleep)
        save_identity(runtime, token='still-valid-token')

        with caplog.at_level(logging.WARNING):
            await asyncio.wait_for(runtime.run(), 2)

        assert len(connections) == 1
        assert connections[0].sent[0]['payload']['token'] == 'still-valid-token'
        assert delays == []
        assert runtime._identity is not None
        assert not runtime._running
        assert runtime.token_store.load(runtime.config.server_url)['client_token'] == (
            'still-valid-token')
        assert (tmp_path / 'agent_token').exists()
        assert '已在别处' in caplog.text
        assert 'still-valid-token' not in caplog.text

    asyncio.run(scenario())


def test_cancelled_start_session_releases_browser_and_busy_state(tmp_path):
    async def scenario():
        started = threading.Event()
        release = threading.Event()
        browsers = []

        class SlowBrowser(FakeBrowser):
            def start(self, session_id, config):
                self.start_calls.append((session_id, config))
                started.set()
                release.wait(2)
                self.active = True
                return {'ok': True}

        def browser_factory(**callbacks):
            browser = SlowBrowser(**callbacks)
            browsers.append(browser)
            return browser

        runtime = AgentRuntime(make_config(tmp_path), browser_factory=browser_factory)
        runtime._browser_executor = ThreadPoolExecutor(max_workers=1)
        try:
            task = asyncio.create_task(runtime._start_session(
                {'session_id': 61, 'config': {}}, 61))
            await asyncio.to_thread(started.wait, 2)
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
        finally:
            release.set()
            runtime._browser_executor.shutdown(wait=True)
            runtime._browser_executor = None

        assert browsers[0].start_calls == [(61, {})]
        assert browsers[0].stop_calls == [10.0]
        assert runtime._session_id is None
        assert runtime._browser is None
        assert runtime.pending_messages == ()

    asyncio.run(scenario())


def test_cancelled_stop_session_releases_busy_and_emits_closed_once(tmp_path):
    async def scenario():
        entered = threading.Event()
        release = threading.Event()

        class BlockingBrowser(FakeBrowser):
            def stop(self, timeout=10):
                self.stop_calls.append(timeout)
                entered.set()
                release.wait(2)
                self.active = False

        browser = BlockingBrowser(
            on_step=lambda *_: None,
            on_error=lambda *_: None,
            on_stop_requested=lambda *_: None,
        )
        runtime = AgentRuntime(make_config(tmp_path))
        runtime._session_id = 71
        runtime._browser = browser
        runtime._step_buffer = [(71, {'action': 'click', 'selector': '#buffered'})]
        runtime._browser_executor = ThreadPoolExecutor(max_workers=1)
        task = asyncio.create_task(runtime._stop_session(71, request_seq=72))
        try:
            await asyncio.to_thread(entered.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
        finally:
            release.set()
            runtime._browser_executor.shutdown(wait=True)
            runtime._browser_executor = None

        assert browser.stop_calls == [10.0]
        assert not runtime.is_busy
        assert runtime._browser is None
        assert runtime._step_buffer is None
        assert [message['type'] for message in runtime.pending_messages] == [
            'session_closed',
        ]
        closed = runtime.pending_messages[0]['payload']
        assert closed['request_seq'] == 72
        assert closed['reason'] == 'cancelled'
        assert 'code' not in closed

    asyncio.run(scenario())


def test_cancelled_execute_action_emits_single_cancelled_result(tmp_path):
    async def scenario():
        entered = threading.Event()
        release = threading.Event()

        class BlockingBrowser(FakeBrowser):
            def execute(self, action, timeout=15):
                self.execute_calls.append((action, timeout))
                entered.set()
                release.wait(2)
                return {'ok': True, 'late': True}

        browser = BlockingBrowser(
            on_step=lambda *_: None,
            on_error=lambda *_: None,
            on_stop_requested=lambda *_: None,
        )
        runtime = AgentRuntime(make_config(tmp_path))
        runtime._session_id = 81
        runtime._browser = browser
        runtime._browser_executor = ThreadPoolExecutor(max_workers=1)
        task = asyncio.create_task(runtime._execute_action(
            {'session_id': 81, 'action': {'type': 'click', 'selector': '#slow'}}, 82))
        try:
            await asyncio.to_thread(entered.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
            release.set()
            await asyncio.sleep(0.05)
        finally:
            release.set()
            runtime._browser_executor.shutdown(wait=True)
            runtime._browser_executor = None

        assert browser.execute_calls == [
            ({'type': 'click', 'selector': '#slow'}, 15.0),
        ]
        results = [
            message for message in runtime.pending_messages
            if message['type'] == 'action_result'
        ]
        assert len(results) == 1
        assert results[0]['payload'] == {
            'session_id': 81,
            'request_seq': 82,
            'ok': False,
            'code': 'cancelled',
            'message': '动作执行已取消',
        }
        assert [message['type'] for message in runtime.pending_messages] == [
            'action_result',
        ]

    asyncio.run(scenario())


@pytest.mark.parametrize('requested,expected', [
    (None, 7.5), (0, 7.5), (-3, 7.5), ('invalid', 7.5), (True, 7.5),
    (3, 3.0), (2.5, 2.5),
])
def test_invalid_execute_action_timeout_falls_back_to_config(
        tmp_path, requested, expected):
    async def scenario():
        browsers = []

        def browser_factory(**callbacks):
            browser = FakeBrowser(**callbacks)
            browsers.append(browser)
            return browser

        runtime = AgentRuntime(
            make_config(tmp_path, action_timeout=7.5),
            browser_factory=browser_factory)
        await runtime.handle_message(command('start_session', {
            'session_id': 91, 'config': {},
        }))
        await runtime.handle_message(command('execute_action', {
            'session_id': 91, 'action': {'type': 'click'}, 'timeout': requested,
        }, seq=92))

        assert browsers[0].execute_calls == [({'type': 'click'}, expected)]

    asyncio.run(scenario())


def test_session_state_survives_full_outbound_buffer(tmp_path):
    runtime = AgentRuntime(make_config(tmp_path, outbound_buffer_size=2))
    runtime._emit('session_step', {'session_id': 1, 'step': {'seq': 1}})
    runtime._emit('heartbeat', {})
    runtime._emit('session_state', {'session_id': 1, 'active': True})

    assert [message['type'] for message in runtime.pending_messages] == [
        'heartbeat', 'session_state',
    ]

    critical_only = AgentRuntime(make_config(tmp_path, outbound_buffer_size=1))
    critical_only._emit('session_ready', {'session_id': 1})
    critical_only._emit('session_state', {'session_id': 1, 'active': True})
    assert [message['type'] for message in critical_only.pending_messages] == [
        'session_state',
    ]


def test_auth_storage_state_secrets_are_redacted_from_errors_and_logs(
        tmp_path, caplog):
    async def scenario():
        cookie_secret = 'cookie-secret-value-9384'
        storage_secret = 'localstorage-secret-7382'
        storage_state = {
            'cookies': [{
                'name': 'sessionid', 'value': cookie_secret,
                'domain': 'example.test', 'path': '/',
            }],
            'origins': [{
                'origin': 'https://example.test',
                'localStorage': [{'name': 'token', 'value': storage_secret}],
            }],
        }

        class FailingBrowser(FakeBrowser):
            def start(self, session_id, config):
                self.start_calls.append((session_id, config))
                raise RuntimeError(
                    f'launch failed with {cookie_secret} and {storage_secret}')

            def stop(self, timeout=10):
                raise RuntimeError(f'cleanup failed with {cookie_secret}')

        runtime = AgentRuntime(
            make_config(tmp_path),
            browser_factory=lambda **callbacks: FailingBrowser(**callbacks))

        with caplog.at_level(logging.DEBUG):
            await runtime.handle_message(command('start_session', {
                'session_id': 101,
                'config': {'auth_storage_state': storage_state},
            }, seq=101))

        message = runtime.pending_messages[0]
        assert message['type'] == 'session_error'
        assert message['payload']['request_seq'] == 101
        assert 'launch failed with *** and ***' == message['payload']['message']
        assert cookie_secret not in str(message)
        assert storage_secret not in str(message)
        assert 'cleanup failed with ***' in caplog.text
        assert cookie_secret not in caplog.text
        assert storage_secret not in caplog.text
        assert runtime._redact(cookie_secret) == '***'
        assert runtime._redact(storage_secret) == '***'
        assert not runtime.is_busy

    asyncio.run(scenario())


def test_auth_storage_state_json_string_secrets_are_tracked(tmp_path):
    storage_secret = 'json-storage-secret-5521'
    runtime = AgentRuntime(make_config(tmp_path))
    runtime._track_storage_state_secrets(json.dumps({
        'cookies': [{'name': 'sid', 'value': 'json-cookie-secret-1187'}],
        'origins': [{
            'origin': 'https://example.test',
            'localStorage': [{'name': 'token', 'value': storage_secret}],
        }],
    }))

    assert runtime._redact(f'token={storage_secret}') == 'token=***'
    assert runtime._redact('sid=json-cookie-secret-1187') == 'sid=***'


def test_auth_storage_state_invalid_shapes_are_ignored(tmp_path):
    runtime = AgentRuntime(make_config(tmp_path))

    runtime._track_storage_state_secrets('not-json')
    runtime._track_storage_state_secrets({'cookies': 'oops', 'origins': [None, {}]})
    runtime._track_storage_state_secrets({'origins': [{'localStorage': 'bad'}]})

    assert runtime._secret_tokens == set()


# ---- US-SUITE-03 E：pick 会话（批量拾取上行） ----


def _fake_browser_stack(monkeypatch):
    """假 playwright 栈：断言注入脚本与绑定，不起真实 Chromium。"""
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from agent_runtime import browser as browser_module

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
    manager = MagicMock(name='manager')
    manager.start.return_value = playwright
    monkeypatch.setattr(
        browser_module, 'sync_playwright', MagicMock(return_value=manager))
    monkeypatch.setattr(
        browser_module.psutil, 'process_iter', MagicMock(return_value=[]))
    return SimpleNamespace(page=page, context=context, browser=browser)


def _make_browser_session(on_pick_result=None):
    from agent_runtime.browser import BrowserSession

    session = BrowserSession(
        lambda session_id, step: None,
        lambda session_id, code, message: None,
        lambda session_id: None,
    )
    if on_pick_result is not None:
        session.bind_pick_result(on_pick_result)
    return session


def _init_scripts(context):
    return [entry.args[0] for entry in context.add_init_script.call_args_list]


def _binding_handlers(context):
    return {
        entry.args[0]: entry.args[1]
        for entry in context.expose_binding.call_args_list
    }


def test_pick_session_injects_picker_scripts_and_forwards_picked_payload(monkeypatch):
    stack = _fake_browser_stack(monkeypatch)
    picked = []
    session = _make_browser_session(
        on_pick_result=lambda session_id, payload: picked.append((session_id, payload)))
    try:
        result = session.start(
            'session-pick-1', {'kind': 'pick', 'host': 'https://example.test'})
        assert result == {'ok': True}
        stack.page.goto.assert_called_once_with(
            'https://example.test', wait_until='networkidle')

        scripts = _init_scripts(stack.context)
        assert not any('__recorderInjected' in script for script in scripts)
        chain_at = next(
            index for index, script in enumerate(scripts)
            if '__selectorChainInjected' in script)
        picker_at = next(
            index for index, script in enumerate(scripts)
            if '__repickerInjected' in script)
        assert chain_at < picker_at

        handlers = _binding_handlers(stack.context)
        assert set(handlers) == {'__repickPicked'}
        payload = {
            'method': 'css selector', 'value': '#save', 'elem_index': 0,
            'locators': [{'method': 'xpath', 'value': '//*[@id="save"]'}],
            'tag_html': '<button id="save">保存</button>',
        }
        handlers['__repickPicked']({'page': stack.page}, json.dumps(payload))
        handlers['__repickPicked']({}, '{bad-json')
        handlers['__repickPicked']({}, json.dumps(['not-a-dict']))

        assert picked == [('session-pick-1', payload)]
        assert session.is_active is True
    finally:
        session.stop(timeout=1)


@pytest.mark.parametrize('config', ({}, {'kind': 'record'}))
def test_record_session_keeps_recorder_injection_and_save_step(monkeypatch, config):
    stack = _fake_browser_stack(monkeypatch)
    session = _make_browser_session()
    try:
        assert session.start('session-record-1', dict(config)) == {'ok': True}
        scripts = _init_scripts(stack.context)
        assert any('__recorderInjected' in script for script in scripts)
        assert not any('__repickerInjected' in script for script in scripts)
        assert set(_binding_handlers(stack.context)) == {'saveStep'}
        assert {
            entry.args[0] for entry in stack.context.expose_function.call_args_list
        } == {'logInfo', '__notifyStop'}
    finally:
        session.stop(timeout=1)


def test_pick_result_is_forwarded_upstream_and_stale_session_dropped(tmp_path):
    async def scenario():
        browsers = []

        class PickBrowser(FakeBrowser):
            def __init__(self, on_step, on_error, on_stop_requested,
                         file_channel=None):
                super().__init__(on_step, on_error, on_stop_requested, file_channel)
                self.pick_callback = None

            def bind_pick_result(self, callback):
                self.pick_callback = callback

        def browser_factory(**callbacks):
            browser = PickBrowser(**callbacks)
            browsers.append(browser)
            return browser

        runtime = AgentRuntime(make_config(tmp_path), browser_factory=browser_factory)
        await runtime.handle_message(command('start_session', {
            'session_id': 71,
            'config': {'kind': 'pick', 'host': 'https://example.test'},
        }, seq=71))

        assert browsers[0].start_calls == [
            (71, {'kind': 'pick', 'host': 'https://example.test'}),
        ]
        picked = {'method': 'css selector', 'value': '#save'}
        browsers[0].pick_callback(71, picked)
        browsers[0].pick_callback(99, {'method': 'css selector', 'value': '#stale'})

        assert [message['type'] for message in runtime.pending_messages] == [
            'session_ready', 'pick_result',
        ]
        assert runtime.pending_messages[1]['payload'] == {
            'session_id': 71, 'picked': picked,
        }

    asyncio.run(scenario())


def test_pick_result_is_treated_as_critical_for_outbound_buffer(tmp_path):
    runtime = AgentRuntime(make_config(tmp_path, outbound_buffer_size=2))
    picked = {'method': 'css selector', 'value': '#save'}

    runtime._emit('session_step', {'session_id': 1, 'step': {'seq': 1}})
    runtime._emit('heartbeat', {})
    runtime._emit('pick_result', {'session_id': 1, 'picked': picked})

    assert [message['type'] for message in runtime.pending_messages] == [
        'heartbeat', 'pick_result',
    ]
    assert runtime.pending_messages[1]['payload']['picked'] == picked


@pytest.mark.parametrize('config', ({}, {'kind': 'pick'}))
def test_execute_action_goto_still_navigates(monkeypatch, config):
    from unittest.mock import call

    stack = _fake_browser_stack(monkeypatch)
    session = _make_browser_session()
    try:
        assert session.start('session-goto', dict(config)) == {'ok': True}

        assert session.execute({'action': 'goto', 'url': 'https://next.test'}) == {'ok': True}
        assert session.execute({
            'action': 'goto', 'url': 'https://next.test/2',
            'wait_until': 'domcontentloaded',
        }) == {'ok': True}

        stack.page.goto.assert_has_calls([
            call('https://next.test'),
            call('https://next.test/2', wait_until='domcontentloaded'),
        ])
        assert session.is_active is True
    finally:
        session.stop(timeout=1)


# ---- #100：capture 会话（远程人工登录捕获） ----


def test_capture_session_uses_clean_context_and_exports_storage_state(monkeypatch):
    """kind=capture：干净 context（零注入脚本/零业务 binding）+ capture_storage_state 导出。"""
    stack = _fake_browser_stack(monkeypatch)
    storage_state = {'cookies': [{'name': 'sid', 'value': 'v1'}], 'origins': []}
    stack.page.context.storage_state.return_value = storage_state
    session = _make_browser_session()
    try:
        assert session.start(
            'session-capture-1',
            {'kind': 'capture', 'host': 'https://example.test'}) == {'ok': True}
        stack.page.goto.assert_called_once_with(
            'https://example.test', wait_until='networkidle')
        assert _init_scripts(stack.context) == []  # 不注入 recorder/picker 任何脚本
        assert _binding_handlers(stack.context) == {}  # 无 saveStep/__repickPicked
        assert {
            entry.args[0] for entry in stack.context.expose_function.call_args_list
        } == {'logInfo', '__notifyStop'}
        assert session.capture_storage_state() == {
            'ok': True, 'storage_state': storage_state}
    finally:
        session.stop(timeout=1)


def test_capture_storage_state_failure_returns_error(monkeypatch):
    """导出异常 → ok=False（action_failed），不向调用方抛异常。"""
    stack = _fake_browser_stack(monkeypatch)
    stack.page.context.storage_state.side_effect = RuntimeError('context closed')
    session = _make_browser_session()
    try:
        assert session.start(
            'session-capture-2', {'kind': 'capture'}) == {'ok': True}
        result = session.capture_storage_state()
        assert result['ok'] is False
        assert result['code'] == 'action_failed'
        assert 'context closed' in result['error']
    finally:
        session.stop(timeout=1)


class CaptureBrowser(FakeBrowser):
    """带 capture_storage_state 的假浏览器（#100 capture_command 通路）。"""

    def __init__(self, *args, capture_result=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.capture_calls = 0
        self.capture_result = capture_result or {
            'ok': True,
            'storage_state': {'cookies': [{'name': 'sid', 'value': 'cookie-secret-1'}],
                              'origins': []},
        }

    def capture_storage_state(self, timeout=30):
        self.capture_calls += 1
        return dict(self.capture_result)


def _capture_runtime(tmp_path, capture_result=None):
    browsers = []

    def browser_factory(**callbacks):
        browser = CaptureBrowser(capture_result=capture_result, **callbacks)
        browsers.append(browser)
        return browser

    runtime = AgentRuntime(make_config(tmp_path), browser_factory=browser_factory)
    return runtime, browsers


async def _start_capture_session(runtime, session_id=81):
    await runtime.handle_message(command('start_session', {
        'session_id': session_id,
        'config': {'kind': 'capture', 'host': 'https://example.test'},
    }, seq=session_id))


def test_capture_command_complete_emits_result_then_closes(tmp_path):
    async def scenario():
        runtime, browsers = _capture_runtime(tmp_path)
        await _start_capture_session(runtime)
        assert browsers[0].file_channel is None  # capture 会话不建 FileChannel

        await runtime.handle_message(command('capture_command', {
            'session_id': 81, 'action': 'complete',
        }, seq=82))

        types = [m['type'] for m in runtime.pending_messages]
        assert types == ['session_ready', 'capture_result', 'session_closed']
        result = runtime.pending_messages[1]['payload']
        assert result['ok'] is True
        assert result['storage_state']['cookies'][0]['value'] == 'cookie-secret-1'
        assert result['request_seq'] == 82
        closed = runtime.pending_messages[2]['payload']
        assert closed['session_id'] == 81
        assert closed.get('reason') == 'capture_complete'
        # 敏感值上行前已登记：后续错误/日志文本会被脱敏
        assert 'cookie-secret-1' in runtime._secret_tokens

    asyncio.run(scenario())


def test_capture_command_export_failure_emits_error_then_closes(tmp_path):
    async def scenario():
        runtime, browsers = _capture_runtime(
            tmp_path, capture_result={'ok': False, 'error': '导出失败'})
        await _start_capture_session(runtime)
        await runtime.handle_message(command('capture_command', {
            'session_id': 81, 'action': 'complete',
        }, seq=82))

        types = [m['type'] for m in runtime.pending_messages]
        assert types == ['session_ready', 'capture_result', 'session_closed']
        result = runtime.pending_messages[1]['payload']
        assert result['ok'] is False
        assert result['error'] == '导出失败'
        assert 'storage_state' not in result
        assert browsers[0].capture_calls == 1

    asyncio.run(scenario())


def test_capture_command_error_is_redacted_before_emit(tmp_path):
    """浏览器层原始异常可能带敏感值：上行 capture_result 的 error 必须过 _redact。"""
    async def scenario():
        secret = 'cookie-secret-9'
        runtime, _ = _capture_runtime(
            tmp_path, capture_result={'ok': False, 'error': f'driver boom: sid={secret}'})
        runtime._track_secret(secret)  # 已登记敏感值（如登录态/Token）
        await _start_capture_session(runtime)
        await runtime.handle_message(command('capture_command', {
            'session_id': 81, 'action': 'complete',
        }, seq=82))

        result = runtime.pending_messages[1]['payload']
        assert result['ok'] is False
        assert result['error'] == 'driver boom: sid=***'
        assert secret not in str(runtime.pending_messages)

    asyncio.run(scenario())


def test_capture_command_cancel_closes_without_capture_result(tmp_path):
    async def scenario():
        runtime, browsers = _capture_runtime(tmp_path)
        await _start_capture_session(runtime)
        await runtime.handle_message(command('capture_command', {
            'session_id': 81, 'action': 'cancel',
        }, seq=83))

        types = [m['type'] for m in runtime.pending_messages]
        assert types == ['session_ready', 'session_closed']
        closed = runtime.pending_messages[1]['payload']
        assert closed.get('reason') == 'capture_cancel'
        assert browsers[0].capture_calls == 0  # 取消不触发导出

    asyncio.run(scenario())


def test_capture_command_unknown_action_emits_error_and_stays(tmp_path):
    async def scenario():
        runtime, browsers = _capture_runtime(tmp_path)
        await _start_capture_session(runtime)
        await runtime.handle_message(command('capture_command', {
            'session_id': 81, 'action': 'bogus',
        }, seq=84))

        types = [m['type'] for m in runtime.pending_messages]
        assert types == ['session_ready', 'capture_result']
        result = runtime.pending_messages[1]['payload']
        assert result['ok'] is False
        assert result['error'] == '未知的捕获指令'
        assert runtime._session_id == 81  # 会话保持活跃

    asyncio.run(scenario())


def test_capture_command_for_unknown_session_emits_not_found(tmp_path):
    async def scenario():
        runtime, _ = _capture_runtime(tmp_path)
        await _start_capture_session(runtime)
        await runtime.handle_message(command('capture_command', {
            'session_id': 999, 'action': 'complete',
        }, seq=85))

        result = runtime.pending_messages[-1]
        assert result['type'] == 'capture_result'
        assert result['payload']['ok'] is False
        assert result['payload']['error'] == '会话不存在或已关闭'

    asyncio.run(scenario())


def test_capture_result_is_treated_as_critical_for_outbound_buffer(tmp_path):
    """缓冲满时 capture_result 按关键消息保护（挤掉旧 session_step）。"""
    runtime = AgentRuntime(make_config(tmp_path, outbound_buffer_size=2))
    runtime._emit('session_step', {'session_id': 1, 'step': {'seq': 1}})
    runtime._emit('heartbeat', {})
    runtime._emit('capture_result', {'session_id': 1, 'ok': True})

    assert [m['type'] for m in runtime.pending_messages] == [
        'heartbeat', 'capture_result',
    ]
