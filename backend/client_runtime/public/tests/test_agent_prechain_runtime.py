"""WP4：Agent 本机前置执行（runtime 层）契约与回归测试。

覆盖任务书 4.1／4.3／4.4／4.5／4.6／4.7／4.8／4.9：

- 识别 ``config.pre_chain`` 并建当前 attempt 内存态；无前置仍走原 start→ready 路径；
- ``prep_started``／递增 ``prep_progress``／``prep_result`` 顺序与载荷；失败不上行部分变量；
- chain/extract 变量只在 attempt 内存，成功上行后本地清理；
- arm 幂等（重复 arm 不重复注入）与带 attempt 的 ``session_ready``；
- 有效 ``stop_session`` 只取消当前 attempt：停后续动作、发 ``prep_ack cleaned``、不发
  ``session_closed``（不得把 prep_failed 倒写成 stopped）；
- 计划校验（attempt／指纹／entries／deadline／能力）不过时不启动浏览器；
- 重连不重建、不重跑；跨 kind 互斥（preparing 期间 pick／capture 拒绝）；
- ``_CRITICAL_MESSAGE_TYPES`` 纳入 prep_result／prep_ack／session_ready；
  ``prep_progress`` 按最新状态压缩；秘密不入日志。
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

import pytest

from agent_runtime.config import AgentConfig
from agent_runtime.protocol import create_message, encode_message
from agent_runtime.runtime import (
    _CRITICAL_MESSAGE_TYPES, AgentRuntime, _default_file_channel_factory,
)

ATTEMPT_ID = 'attempt-1234abcd'
FINGERPRINT = 'a' * 64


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


def entry(case_id=21, steps=None, **extra):
    data = {
        'case_id': case_id, 'index': 0, 'name': f'前置{case_id}',
        'host': 'https://example.test', 'source_session_id': 5,
        'source_deleted': False,
        'steps': steps if steps is not None else [
            {'action': 'open', 'seq': 1, 'value': 'https://example.test/a'},
        ],
        'steps_fingerprint': 'b' * 64, 'storage_state': None, 'secrets': {},
        'error': None, 'last_duration_ms': 1000,
    }
    data.update(extra)
    return data


def pre_chain(entries=None, deadline_seconds=300, **extra):
    plan = {
        'attempt_id': ATTEMPT_ID,
        'plan_fingerprint': FINGERPRINT,
        'deadline_at': (datetime.now(timezone.utc)
                        + timedelta(seconds=deadline_seconds)).isoformat(),
        'entries': [entry()] if entries is None else entries,
        'host': 'https://example.test',
        'viewport': {'width': 800, 'height': 600},
        'ignore_https_errors': False,
        'estimated_ms': 1000,
        'timeout_seconds': 300,
    }
    plan.update(extra)
    return plan


class FakePrepBrowser:
    """runtime ↔ browser 契约替身：同步回调，测试里手动 emit 前置事件。"""

    def __init__(self, on_step, on_error, on_stop_requested, file_channel=None):
        self.on_step = on_step
        self.on_error = on_error
        self.on_stop_requested = on_stop_requested
        self.file_channel = file_channel
        self.active = False
        self.start_calls = []
        self.stop_calls = []
        self.arm_calls = []
        self.execute_calls = []
        self.start_result = {'ok': True, 'preparing': True}
        self.arm_result = {'ok': True, 'pages': 1}
        self.prep_events = None
        self.element_provider = None
        self.session_id = None

    @property
    def is_active(self):
        return self.active

    def bind_prep_events(self, callback):
        self.prep_events = callback

    def bind_element_provider(self, provider):
        self.element_provider = provider

    def start(self, session_id, config):
        self.start_calls.append((session_id, config))
        self.session_id = session_id
        self.active = self.start_result.get('ok', False)
        return dict(self.start_result)

    def emit(self, event, payload):
        assert self.prep_events is not None, '前置事件回调未绑定'
        self.prep_events(self.session_id, event, payload)

    def arm_recorder(self, timeout=30):
        self.arm_calls.append(timeout)
        return dict(self.arm_result)

    def execute(self, action, timeout=15):
        self.execute_calls.append((action, timeout))
        return {'ok': True}

    def stop(self, timeout=10):
        self.stop_calls.append(timeout)
        self.active = False


class FakeReceiverSocket:
    """receiver 循环用的最小 WS 替身（只推入站消息，记录出站）。"""

    def __init__(self):
        self.incoming = asyncio.Queue()
        self.sent = []

    async def send(self, raw):
        self.sent.append(raw)

    async def recv(self):
        return await self.incoming.get()

    async def close(self):
        return None


def build_runtime(tmp_path, **kwargs):
    browsers = []
    outbound_buffer_size = kwargs.pop('outbound_buffer_size', None)

    def browser_factory(**callbacks):
        browser = FakePrepBrowser(**callbacks)
        browsers.append(browser)
        return browser

    config_kwargs = {}
    if outbound_buffer_size is not None:
        config_kwargs['outbound_buffer_size'] = outbound_buffer_size
    runtime = AgentRuntime(make_config(tmp_path, **config_kwargs),
                           browser_factory=browser_factory,
                           element_provider_factory=lambda url, token: object(),
                           **kwargs)
    return runtime, browsers


def types_of(runtime):
    return [message['type'] for message in runtime.pending_messages]


def payloads_of(runtime, message_type):
    return [message['payload'] for message in runtime.pending_messages
            if message['type'] == message_type]


def start_prechain(runtime, pre=None, session_id=11, seq=101, **config_extra):
    config = {'host': 'https://example.test', 'pre_chain': pre or pre_chain()}
    config.update(config_extra)
    return runtime.handle_message(command('start_session', {
        'session_id': session_id, 'config': config,
    }, seq=seq))


def test_prechain_start_does_not_send_ready_and_binds_prep_events(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)

        assert runtime.is_busy
        assert browsers[0].start_calls[0][0] == 11
        assert browsers[0].prep_events is not None
        assert browsers[0].element_provider is not None
        assert types_of(runtime) == []  # 前置未完成：不得发普通 ready

        browsers[0].emit('started', {'total': 1})
        assert types_of(runtime) == ['prep_started']
        payload = runtime.pending_messages[0]['payload']
        assert payload == {
            'session_id': 11, 'attempt_id': ATTEMPT_ID,
            'plan_fingerprint': FINGERPRINT, 'request_seq': 101,
        }

    asyncio.run(scenario())


def test_prechain_without_pre_chain_keeps_original_ready_path(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await runtime.handle_message(command('start_session', {
            'session_id': 12, 'config': {'host': 'https://example.test'},
        }, seq=12))

        assert types_of(runtime) == ['session_ready']
        assert 'attempt_id' not in runtime.pending_messages[0]['payload']
        assert runtime._prep is None
        assert browsers[0].prep_events is None

    asyncio.run(scenario())


def test_arm_failure_does_not_enter_recording_and_acks_cleaned(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browser = browsers[0]
        browser.emit('result', {'ok': True})
        browser.arm_result = {'ok': False, 'code': 'arm_failed',
                              'error': '第 1 个页面注入录制脚本失败: TargetClosedError'}

        await runtime.handle_message(command('arm_recorder', {
            'session_id': 11, 'attempt_id': ATTEMPT_ID}, seq=102))

        types = types_of(runtime)
        assert 'session_ready' not in types
        assert types == ['prep_result', 'session_error', 'prep_ack']
        assert payloads_of(runtime, 'session_error')[0]['code'] == 'arm_failed'
        assert payloads_of(runtime, 'prep_ack')[0]['cleanup_state'] == 'cleaned'
        assert not runtime.is_busy

    asyncio.run(scenario())


def test_prep_progress_is_compressed_and_rejects_stale_sequence(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime, pre_chain(entries=[
            entry(case_id=21), entry(case_id=22, index=1),
        ]))
        browser = browsers[0]
        browser.emit('started', {})
        browser.emit('progress', {'progress_seq': 1, 'current_index': 0,
                                  'current_case_id': 21, 'completed': []})
        browser.emit('progress', {'progress_seq': 2, 'current_index': 1,
                                  'current_case_id': 22, 'completed': [21]})
        # 旧/重复序号不得回退本地进度，也不重新排队
        browser.emit('progress', {'progress_seq': 2, 'current_index': 0,
                                  'current_case_id': 21, 'completed': []})
        browser.emit('progress', {'progress_seq': 1, 'current_index': 0})

        progresses = payloads_of(runtime, 'prep_progress')
        # 进度非关键：同一 attempt 只保留最新一条待发（服务端只认递增序号）
        assert [item['progress_seq'] for item in progresses] == [2]
        assert progresses[0]['completed'] == [21]
        assert progresses[0]['current_case_id'] == 22
        assert progresses[0]['attempt_id'] == ATTEMPT_ID
        assert runtime._prep['progress_seq'] == 2

    asyncio.run(scenario())


def test_prep_result_carries_chain_vars_and_drops_local_copy(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browser = browsers[0]
        browser.emit('started', {})
        browser.emit('result', {'ok': True, 'chain_vars': {'order': 'A-1'}})

        assert payloads_of(runtime, 'prep_result') == [{
            'session_id': 11, 'attempt_id': ATTEMPT_ID,
            'plan_fingerprint': FINGERPRINT, 'ok': True,
            'request_seq': 101, 'chain_vars': {'order': 'A-1'},
        }]
        # 变量只活到上行：本地不再保留
        assert not runtime._prep.get('chain_vars')
        assert runtime._prep['phase'] == 'succeeded_pending_arm'

    asyncio.run(scenario())


def test_prep_result_failure_has_no_partial_vars_and_is_redacted(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        plan = pre_chain(entries=[entry(secrets={'PWD': 'S3cret-Value'})])
        await start_prechain(runtime, plan)
        browser = browsers[0]
        browser.emit('started', {})
        browser.emit('result', {
            'ok': False,
            'error': {'code': 'locator', 'category': 'locator',
                      'message': '定位失败：S3cret-Value 不可见',
                      'case_id': 21, 'step_seq': 3},
            'chain_vars': {'order': 'PARTIAL-SHOULD-NOT-LEAK'},
        })

        result = payloads_of(runtime, 'prep_result')[0]
        assert result['ok'] is False
        assert 'chain_vars' not in result
        assert 'S3cret-Value' not in str(runtime.pending_messages)
        assert result['error']['category'] == 'locator'
        assert result['error']['case_id'] == 21
        assert result['error']['step_seq'] == 3

    asyncio.run(scenario())


def test_prep_result_deadline_and_cancel_category_are_preserved(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browsers[0].emit('result', {'ok': False, 'error': {
            'code': 'prep_timeout', 'category': 'timeout', 'message': '前置链执行超时'}})
        result = payloads_of(runtime, 'prep_result')[0]
        assert result['error']['category'] == 'timeout'

    asyncio.run(scenario())


def test_arm_is_idempotent_and_ready_carries_attempt(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browser = browsers[0]
        browser.emit('started', {})
        browser.emit('result', {'ok': True, 'chain_vars': {}})

        await runtime.handle_message(command('arm_recorder', {
            'session_id': 11, 'attempt_id': ATTEMPT_ID}, seq=102))
        assert browser.arm_calls == [30]
        assert 'session_ready' not in types_of(runtime)  # arm 完成前不发 ready

        browser.emit('armed', {'pages': 1})
        ready = payloads_of(runtime, 'session_ready')
        assert ready == [{'session_id': 11, 'attempt_id': ATTEMPT_ID,
                          'request_seq': 101}]

        # 重复 arm（断线重连补发）：不再调用浏览器注入，只补发 ready（服务端按
        # 幂等/旧 attempt 处理），不重复绑定 recorder
        await runtime.handle_message(command('arm_recorder', {
            'session_id': 11, 'attempt_id': ATTEMPT_ID}, seq=103))
        assert browser.arm_calls == [30]
        assert types_of(runtime).count('session_ready') == 2
        assert payloads_of(runtime, 'session_ready')[1]['request_seq'] == 103

    asyncio.run(scenario())


def test_arm_with_wrong_or_cancelled_attempt_is_rejected(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browser = browsers[0]
        browser.emit('started', {})
        browser.emit('result', {'ok': True})

        await runtime.handle_message(command('arm_recorder', {
            'session_id': 11, 'attempt_id': 'attempt-deadbeef'}, seq=102))
        assert browser.arm_calls == []
        assert types_of(runtime) == ['prep_started', 'prep_result', 'protocol_error']

        await runtime.handle_message(command('arm_recorder', {
            'session_id': 99, 'attempt_id': ATTEMPT_ID}, seq=103))
        assert browser.arm_calls == []

    asyncio.run(scenario())


def test_stop_session_cancels_current_attempt_and_acks_cleaned(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browser = browsers[0]
        browser.emit('started', {})
        browser.emit('progress', {'progress_seq': 1, 'current_index': 0})

        await runtime.handle_message(command('stop_session', {
            'session_id': 11, 'attempt_id': ATTEMPT_ID, 'reason': 'cancelled',
        }, seq=104))
        browser.emit('cleanup', {'cleanup_state': 'cleaned', 'reason': 'cancelled'})

        assert types_of(runtime) == [
            'prep_started', 'prep_progress', 'prep_ack']
        ack = payloads_of(runtime, 'prep_ack')[0]
        assert ack['cleanup_state'] == 'cleaned'
        assert ack['attempt_id'] == ATTEMPT_ID
        assert browser.stop_calls == [10.0]
        assert not runtime.is_busy

        # 清理后服务端可能补发 stop_session（结果失败协调）：不得回 session_closed
        # （否则会把 prep_failed 倒写成 stopped）
        await runtime.handle_message(command('stop_session', {
            'session_id': 11, 'attempt_id': ATTEMPT_ID}, seq=105))
        assert types_of(runtime) == [
            'prep_started', 'prep_progress', 'prep_ack']
        assert browser.stop_calls == [10.0]

    asyncio.run(scenario())


def test_stop_session_without_prep_still_emits_session_closed(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await runtime.handle_message(command('start_session', {
            'session_id': 12, 'config': {},
        }, seq=12))
        await runtime.handle_message(command('stop_session', {
            'session_id': 12}, seq=13))
        assert types_of(runtime) == ['session_ready', 'session_closed']

    asyncio.run(scenario())


def test_old_attempt_stop_does_not_cancel_current_attempt(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browser = browsers[0]
        browser.emit('started', {})

        await runtime.handle_message(command('stop_session', {
            'session_id': 11, 'attempt_id': 'attempt-old00000',
            'reason': 'cancelled',
        }, seq=104))
        # 旧 attempt 的 stop 一律失效：不关浏览器、不回清理回执、仍占用
        assert browser.stop_calls == []
        assert types_of(runtime) == ['prep_started']
        assert runtime.is_busy

        await runtime.handle_message(command('stop_session', {
            'session_id': 11, 'attempt_id': ATTEMPT_ID,
            'reason': 'cancelled',
        }, seq=105))
        assert browser.stop_calls == [10.0]
        assert payloads_of(runtime, 'prep_ack')[0]['attempt_id'] == ATTEMPT_ID

    asyncio.run(scenario())


def test_cancel_without_browser_acks_cleaned_once(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browser = browsers[0]
        browser.emit('started', {})
        # 浏览器已失联（worker 退出但还没走 cleanup 事件）
        runtime._browser = None
        await runtime.handle_message(command('stop_session', {
            'session_id': 11, 'attempt_id': ATTEMPT_ID}, seq=105))
        acks = payloads_of(runtime, 'prep_ack')
        assert len(acks) == 1 and acks[0]['cleanup_state'] == 'cleaned'
        assert not runtime.is_busy

    asyncio.run(scenario())


def test_browser_error_during_prep_is_not_forwarded_as_crash(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browser = browsers[0]
        browser.emit('started', {})
        browser.on_error(11, 'browser_crashed', 'Target closed')
        assert 'browser_crashed' not in types_of(runtime)
        assert runtime.is_busy  # 由 worker 的 result/cleanup 收口，不在这里释放

    asyncio.run(scenario())


def test_prep_failure_then_cleanup_orders_result_before_ack(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browser = browsers[0]
        browser.emit('started', {})
        browser.emit('result', {'ok': False, 'error': {
            'code': 'browser_lost', 'category': 'browser_lost', 'message': '浏览器已断开'}})
        browser.emit('cleanup', {'cleanup_state': 'lost'})
        assert types_of(runtime) == ['prep_started', 'prep_result', 'prep_ack']
        assert payloads_of(runtime, 'prep_ack')[0]['cleanup_state'] == 'lost'
        assert not runtime.is_busy

    asyncio.run(scenario())


def test_session_state_reports_preparation_without_secrets(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        plan = pre_chain(entries=[entry(secrets={'PWD': 'S3cret-Value'})])
        await start_prechain(runtime, plan)
        browser = browsers[0]
        browser.emit('started', {})
        browser.emit('progress', {'progress_seq': 3, 'current_index': 0})

        runtime._emit_session_state()
        state = payloads_of(runtime, 'session_state')[-1]
        assert state['session_id'] == 11
        assert state['preparation'] == {
            'attempt_id': ATTEMPT_ID, 'plan_fingerprint': FINGERPRINT,
            'phase': 'running', 'progress_seq': 3, 'result_pending': False,
        }
        assert 'S3cret-Value' not in str(state)

    asyncio.run(scenario())


def test_session_state_after_ready_has_no_preparation(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browser = browsers[0]
        browser.emit('result', {'ok': True})
        await runtime.handle_message(command('arm_recorder', {
            'session_id': 11, 'attempt_id': ATTEMPT_ID}, seq=102))
        browser.emit('armed', {'pages': 1})

        runtime._emit_session_state()
        state = payloads_of(runtime, 'session_state')[-1]
        assert 'preparation' not in state  # 已 recording：不得按前置对账重跑
        assert state['active'] is True

    asyncio.run(scenario())


def test_duplicate_start_same_attempt_does_not_rerun(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browsers[0].emit('started', {})
        browsers[0].emit('progress', {'progress_seq': 2, 'current_index': 0})

        # 断线重连后服务端若重复下发同一 attempt：不重建浏览器、不重跑前置
        await start_prechain(runtime, seq=201)
        assert len(browsers) == 1
        assert len(browsers[0].start_calls) == 1
        assert 'agent_busy' not in types_of(runtime)
        state = payloads_of(runtime, 'session_state')[-1]
        assert state['preparation']['progress_seq'] == 2

    asyncio.run(scenario())


def test_new_attempt_for_same_session_is_rejected_while_running(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browsers[0].emit('started', {})
        # 同会话换新 attempt（不应在旧前置仍持有浏览器时抢占）：按占用拒绝
        await start_prechain(runtime, pre_chain(attempt_id='attempt-9999cafe'), seq=202)
        assert len(browsers) == 1
        busy = payloads_of(runtime, 'agent_busy')
        assert busy and busy[-1]['active_session_id'] == 11
        assert 'attempt-1234abcd' in busy[-1]['message']

    asyncio.run(scenario())


def test_preparing_session_rejects_capture_and_pick(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browsers[0].emit('started', {})

        await runtime.handle_message(command('start_session', {
            'session_id': -3, 'config': {'kind': 'pick'},
        }, seq=301))
        await runtime.handle_message(command('start_session', {
            'session_id': -4, 'config': {'kind': 'capture'},
        }, seq=302))
        busy = payloads_of(runtime, 'agent_busy')
        assert len(busy) == 2
        assert all(item['active_session_id'] == 11 for item in busy)
        assert len(browsers) == 1

    asyncio.run(scenario())


def test_prep_started_is_compressible_when_buffer_full(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path, outbound_buffer_size=2)
        await start_prechain(runtime)
        browser = browsers[0]
        browser.emit('started', {})
        browser.emit('result', {'ok': True})
        # 缓冲已满：session_step 先挤掉同类旧步，再挤掉非关键（prep_started 可压缩）
        runtime._emit('session_step', {'session_id': 11, 'step': {'seq': 1}})
        runtime._emit('session_step', {'session_id': 11, 'step': {'seq': 2}})
        messages = types_of(runtime)
        assert 'prep_result' in messages
        assert 'prep_started' not in messages

    asyncio.run(scenario())


def test_prep_messages_are_critical_and_progress_is_compressed(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(
            tmp_path, outbound_buffer_size=4)
        await start_prechain(runtime)
        browser = browsers[0]
        browser.emit('started', {})
        for seq in range(1, 11):
            browser.emit('progress', {'progress_seq': seq, 'current_index': 0})
        browser.emit('result', {'ok': True, 'chain_vars': {}})

        assert {'prep_result', 'prep_ack', 'session_ready'} <= \
            set(_CRITICAL_MESSAGE_TYPES)
        messages = types_of(runtime)
        # 进度只保留最新一条（按最新状态压缩），关键结果不被丢弃
        assert messages.count('prep_progress') == 1
        assert payloads_of(runtime, 'prep_progress')[0]['progress_seq'] == 10
        assert 'prep_result' in messages
        assert len(runtime.pending_messages) <= 4

    asyncio.run(scenario())


@pytest.mark.parametrize('mutate,code,transport', [
    (lambda plan: plan.update({'attempt_id': 'bad id'}), 'invalid_pre_chain',
     'session_error'),
    (lambda plan: plan.update({'plan_fingerprint': 'zz'}), 'invalid_pre_chain',
     'session_error'),
    (lambda plan: plan.update({'entries': 'nope'}), 'invalid_pre_chain', 'prep'),
    (lambda plan: plan.update({'deadline_at': 'not-a-date'}), 'invalid_pre_chain',
     'prep'),
    (lambda plan: plan.update({'entries': [entry(steps=[
        {'action': 'evaluate', 'value': '1+1'}])]}), 'unsupported_action', 'prep'),
    (lambda plan: plan.update({'entries': [entry(steps=[
        {'action': 'click', 'element_id': 5}])]}),
     'element_provider_unavailable', 'prep'),
    (lambda plan: plan.update({'entries': [entry(steps=[
        {'action': 'upload', 'extra': {'filenames': ['a.txt']}}])]}),
     'file_channel_unavailable', 'prep'),
])
def test_invalid_plan_is_blocked_without_starting_browser(tmp_path, mutate, code,
                                                          transport):
    async def scenario():
        browsers = []

        def browser_factory(**callbacks):
            browser = FakePrepBrowser(**callbacks)
            browsers.append(browser)
            return browser

        provider_factory = (lambda url, token: None) \
            if code == 'element_provider_unavailable' else (lambda url, token: object())
        file_factory = (lambda url, token: None) \
            if code == 'file_channel_unavailable' else _default_file_channel_factory
        runtime = AgentRuntime(make_config(tmp_path), browser_factory=browser_factory,
                               element_provider_factory=provider_factory,
                               file_channel_factory=file_factory)
        plan = pre_chain()
        mutate(plan)
        await start_prechain(runtime, plan)

        assert browsers == []  # 能力/计划不过时不启动浏览器
        assert not runtime.is_busy
        if transport == 'prep':
            # attempt／指纹可用 → 走前置失败结果 + 清理回执，让服务端留痕后释放
            result = payloads_of(runtime, 'prep_result')[0]
            assert result['ok'] is False
            assert result['error']['code'] == code
            assert result['attempt_id'] == ATTEMPT_ID
            assert payloads_of(runtime, 'prep_ack')[0]['cleanup_state'] == 'cleaned'
        else:
            # attempt／指纹本身不合法：无法绑定 attempt，只能按会话拒绝上报
            error = payloads_of(runtime, 'session_error')[0]
            assert error['code'] == code
            assert not payloads_of(runtime, 'prep_result')

    asyncio.run(scenario())


def test_expired_deadline_does_not_start_browser(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime, pre_chain(deadline_seconds=-5))
        assert browsers == []
        result = payloads_of(runtime, 'prep_result')[0]
        assert result['ok'] is False
        assert result['error']['category'] == 'timeout'
        assert payloads_of(runtime, 'prep_ack')[0]['cleanup_state'] == 'cleaned'
        assert not runtime.is_busy

    asyncio.run(scenario())


def test_browser_start_failure_marks_prep_failed_and_acks(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        browsers_holder = browsers

        def failing_factory(**callbacks):
            browser = FakePrepBrowser(**callbacks)
            browser.start_result = {'ok': False, 'code': 'launch_failed',
                                    'error': 'launch failed'}
            browsers_holder.append(browser)
            return browser

        runtime.browser_factory = failing_factory
        await start_prechain(runtime)

        assert types_of(runtime) == ['prep_result', 'prep_ack']
        assert payloads_of(runtime, 'prep_result')[0]['ok'] is False
        assert payloads_of(runtime, 'prep_ack')[0]['cleanup_state'] == 'cleaned'
        assert not runtime.is_busy

    asyncio.run(scenario())


def test_prep_secrets_are_redacted_and_cleared_after_ready(tmp_path, caplog):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        save_identity(runtime)
        runtime._identity = {'agent_id': 7, 'client_token': 'saved-token'}
        runtime._track_secret('saved-token')
        plan = pre_chain(entries=[entry(secrets={'PWD': 'S3cret-Value'})],
                         secrets={'PWD': 'S3cret-Value'})
        await start_prechain(runtime, plan)
        browser = browsers[0]
        browser.emit('started', {})
        browser.emit('result', {'ok': True})
        await runtime.handle_message(command('arm_recorder', {
            'session_id': 11, 'attempt_id': ATTEMPT_ID}, seq=102))
        browser.emit('armed', {'pages': 1})

        assert 'S3cret-Value' not in runtime._secret_tokens
        assert 'saved-token' in runtime._secret_tokens

    with caplog.at_level(logging.DEBUG):
        asyncio.run(scenario())
    assert 'S3cret-Value' not in caplog.text


def test_step_buffer_is_discarded_when_prep_fails(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browser = browsers[0]
        browser.on_step(11, {'seq': 1, 'action': 'click'})
        browser.emit('started', {})
        browser.emit('result', {'ok': False, 'error': {
            'code': 'locator', 'category': 'locator', 'message': '定位失败'}})
        browser.emit('cleanup', {'cleanup_state': 'cleaned'})
        assert 'session_step' not in types_of(runtime)

    asyncio.run(scenario())


def test_steps_after_arm_are_forwarded_immediately(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browser = browsers[0]
        browser.emit('result', {'ok': True})
        await runtime.handle_message(command('arm_recorder', {
            'session_id': 11, 'attempt_id': ATTEMPT_ID}, seq=102))
        browser.emit('armed', {'pages': 1})
        browser.on_step(11, {'seq': 1, 'action': 'click'})

        assert types_of(runtime) == ['prep_result', 'session_ready', 'session_step']
        assert payloads_of(runtime, 'session_step')[0]['step']['action'] == 'click'

    asyncio.run(scenario())


def test_execute_action_during_preparing_returns_not_found(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        await start_prechain(runtime)
        browsers[0].emit('started', {})
        await runtime.handle_message(command('execute_action', {
            'session_id': 11, 'action': {'type': 'click'}}, seq=303))
        result = payloads_of(runtime, 'action_result')[0]
        assert result['ok'] is False
        assert result['code'] == 'session_preparing'
        assert browsers[0].execute_calls == []

    asyncio.run(scenario())


def test_receiver_threads_arm_recorder_into_prep_state(tmp_path):
    async def scenario():
        runtime, browsers = build_runtime(tmp_path)
        save_identity(runtime)
        runtime._identity = {'agent_id': 7, 'client_token': 'saved-token'}
        ws = FakeReceiverSocket()
        await runtime.handle_message(command('start_session', {
            'session_id': 11, 'config': {'pre_chain': pre_chain()},
        }, seq=101))
        browsers[0].emit('result', {'ok': True})
        ws.incoming.put_nowait(encode_message(command('arm_recorder', {
            'session_id': 11, 'attempt_id': ATTEMPT_ID}, seq=102)))

        task = asyncio.create_task(runtime._receiver_loop(ws))
        for _ in range(200):
            if browsers[0].arm_calls:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert browsers[0].arm_calls == [30]

    asyncio.run(scenario())
