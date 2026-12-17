"""US-AGENT-03 PBI-04：WS 四路由、认证/关闭码、协议契约、步骤缓冲与 request_seq 去重。

隔离口径：Channel layer 覆盖为 InMemoryChannelLayer（不触真实 Redis），运行态键走
fakeredis；跨线程 DB 访问用 TransactionTestCase（数据提交后对 Consumer 线程可见）。
"""
import asyncio
import json
import shutil
import sys
import tempfile
import time
from datetime import timedelta
from unittest.mock import patch

import fakeredis
from channels.db import database_sync_to_async
from channels.layers import InMemoryChannelLayer
from channels.testing import WebsocketCommunicator
from django.contrib.auth.models import User
from django.contrib.sessions.backends.db import SessionStore
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.core.models import Project
from apps.ui_auto.apps import _restore_windows_event_loop_policy
from apps.ui_auto.models import Agent, RecordSession, RecordStep
from apps.ui_auto.services import agent_channel, agent_service, redis_runtime
from config.asgi import application

# channels.testing 会连带导入 daphne，其 __init__ 在 Windows 把全局策略切到
# WindowsSelectorEventLoopPolicy；Selector 不支持子进程传输，会让同进程后续
# 依赖 asyncio 子进程的用例（locator_probe 等）直接 NotImplementedError。
_restore_windows_event_loop_policy()

IN_MEMORY_LAYER = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}}
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_agent03_ws_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


def _session_cookie(user):
    session = SessionStore()
    session['_auth_user_id'] = str(user.id)
    session['_auth_user_backend'] = 'django.contrib.auth.backends.ModelBackend'
    session['_auth_user_hash'] = user.get_session_auth_hash()
    session.save()
    return session.session_key


def _now_ms():
    return int(time.time() * 1000)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT, CHANNEL_LAYERS=IN_MEMORY_LAYER)
class AgentWsTestBase(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='wsuser', password='12345')
        self.project = Project.objects.create(
            name='WS 项目', owner=self.user, created_by=self.user)
        self.foreign_user = User.objects.create_user(username='wsforeign', password='12345')
        self.foreign_project = Project.objects.create(
            name='WS 外部项目', owner=self.foreign_user, created_by=self.foreign_user)
        self.agent = Agent.objects.create(
            project=self.project, user=self.user, name='Agent-WS', status='offline',
            token_hash=agent_service.hash_secret('ws-token-1'),
            token_expires_at=timezone.now() + timedelta(days=90))
        self.session = RecordSession.objects.create(
            project=self.project, name='WS 会话', status='recording',
            host='https://example.com', created_by=self.user, agent=self.agent)
        self.redis = fakeredis.FakeStrictRedis(
            server=fakeredis.FakeServer(), decode_responses=True)
        self._patches = [
            patch.object(redis_runtime, 'get_client', return_value=self.redis),
            patch.object(redis_runtime, 'is_available', return_value=True),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()

    # ---- 连接辅助 ----

    def auth_message(self, token='ws-token-1', agent_id=None):
        return {'type': 'auth', 'seq': 1, 'ts': _now_ms(),
                'payload': {'agent_id': agent_id or self.agent.id, 'token': token}}

    async def connect_agent(self, agent_id=None):
        comm = WebsocketCommunicator(
            application, f'/ws/agent/{agent_id or self.agent.id}/')
        connected, _ = await comm.connect()
        self.assertTrue(connected)
        return comm

    async def connect_authed_agent(self, agent_id=None, token='ws-token-1'):
        comm = await self.connect_agent(agent_id=agent_id)
        await comm.send_json_to(self.auth_message(token=token, agent_id=agent_id))
        reply = await comm.receive_json_from(timeout=2)
        self.assertEqual(reply['type'], 'auth_ok')
        return comm

    async def connect_subscriber(self, path, user=None):
        cookie = await database_sync_to_async(_session_cookie)(user or self.user)
        comm = WebsocketCommunicator(
            application, path,
            headers=[(b'cookie', f'sessionid={cookie}'.encode())])
        connected, code = await comm.connect()
        return comm, connected, code

    async def refresh(self, obj):
        await database_sync_to_async(obj.refresh_from_db)()
        return obj


class AgentWsAuthTest(AgentWsTestBase):
    async def test_auth_ok_marks_online_and_broadcasts_status(self):
        """T-04-1：有效 token 建连置 online + 刷新心跳 + agents.{project} 广播"""
        status_ws, connected, _ = await self.connect_subscriber(
            f'/ws/agents/?project_id={self.project.id}')
        self.assertTrue(connected)
        try:
            comm = await self.connect_authed_agent()
            try:
                event = await status_ws.receive_json_from(timeout=2)
                self.assertEqual(event['type'], 'agent_status')
                self.assertEqual(event['payload']['agent_id'], self.agent.id)
                self.assertEqual(event['payload']['status'], 'online')
                self.assertIsInstance(event['seq'], int)
                self.assertIsInstance(event['ts'], int)

                await self.refresh(self.agent)
                self.assertEqual(self.agent.status, 'online')
                self.assertIsNotNone(self.agent.last_heartbeat_at)
                ttl = self.redis.ttl(f'agent:{self.agent.id}:heartbeat')
                self.assertTrue(0 < ttl <= 90, f'unexpected ttl {ttl}')
            finally:
                await comm.disconnect()
        finally:
            await status_ws.disconnect()

    async def test_invalid_token_closes_4401(self):
        """T-04-1：无效 token 关闭码 4401"""
        comm = await self.connect_agent()
        await comm.send_json_to(self.auth_message(token='bad-token'))

        output = await comm.receive_output(timeout=2)

        self.assertEqual(output['type'], 'websocket.close')
        self.assertEqual(output['code'], 4401)
        await self.refresh(self.agent)
        self.assertEqual(self.agent.status, 'offline')

    async def test_first_message_not_auth_closes_4401(self):
        comm = await self.connect_agent()
        await comm.send_json_to({'type': 'heartbeat', 'seq': 1, 'ts': _now_ms(),
                                 'payload': {}})

        output = await comm.receive_output(timeout=2)

        self.assertEqual(output['type'], 'websocket.close')
        self.assertEqual(output['code'], 4401)

    async def test_agent_id_mismatch_closes_4401(self):
        other = await database_sync_to_async(Agent.objects.create)(
            project=self.project, user=self.user, name='Agent-Other',
            token_hash=agent_service.hash_secret('other-token'),
            token_expires_at=timezone.now() + timedelta(days=90))
        comm = await self.connect_agent(agent_id=self.agent.id)
        await comm.send_json_to(self.auth_message(agent_id=other.id))

        output = await comm.receive_output(timeout=2)

        self.assertEqual(output['type'], 'websocket.close')
        self.assertEqual(output['code'], 4401)

    async def test_revoked_agent_token_closes_4401(self):
        agent = self.agent
        await database_sync_to_async(Agent.objects.filter(pk=agent.pk).update)(
            token_hash=None, token_expires_at=None)
        comm = await self.connect_agent()

        await comm.send_json_to(self.auth_message())

        output = await comm.receive_output(timeout=2)
        self.assertEqual(output['type'], 'websocket.close')
        self.assertEqual(output['code'], 4401)


class AgentWsProtocolTest(AgentWsTestBase):
    async def test_heartbeat_ack_with_server_time(self):
        """T-04-4：每次心跳回 heartbeat_ack（含 server_time）+ 状态/心跳刷新"""
        comm = await self.connect_authed_agent()
        try:
            await comm.send_json_to({'type': 'heartbeat', 'seq': 2, 'ts': _now_ms(),
                                     'payload': {'busy': True,
                                                 'session_id': self.session.id}})

            reply = await comm.receive_json_from(timeout=2)

            self.assertEqual(reply['type'], 'heartbeat_ack')
            self.assertIsInstance(reply['payload']['server_time'], int)
            await self.refresh(self.agent)
            self.assertEqual(self.agent.status, 'busy')
            self.assertIsNotNone(self.agent.last_heartbeat_at)
            self.assertTrue(self.redis.exists(f'agent:{self.agent.id}:heartbeat'))
        finally:
            await comm.disconnect()

    async def test_heartbeat_renews_session_map(self):
        """P2-2：心跳带 session_id 时续期会话映射；不带 session_id 不续期"""
        comm = await self.connect_authed_agent()
        try:
            with patch.object(agent_channel, 'touch_session_map') as touch:
                await comm.send_json_to({'type': 'heartbeat', 'seq': 2, 'ts': _now_ms(),
                                         'payload': {'busy': True,
                                                     'session_id': self.session.id}})

                reply = await comm.receive_json_from(timeout=2)

                self.assertEqual(reply['type'], 'heartbeat_ack')
                touch.assert_called_once_with(self.agent.id, self.session.id)

                await comm.send_json_to({'type': 'heartbeat', 'seq': 3, 'ts': _now_ms(),
                                         'payload': {'busy': False}})
                self.assertEqual(
                    (await comm.receive_json_from(timeout=2))['type'], 'heartbeat_ack')
                touch.assert_called_once_with(self.agent.id, self.session.id)
        finally:
            await comm.disconnect()

    async def test_start_session_command_envelope(self):
        """API-7 下发：信封 {type,seq,ts,payload}，seq 与 payload.request_seq 同值"""
        comm = await self.connect_authed_agent()
        try:
            seq = await agent_channel.asend_command(
                self.agent.id, 'start_session',
                {'session_id': self.session.id, 'config': {'host': 'https://example.com'}})

            message = await comm.receive_json_from(timeout=2)

            self.assertEqual(message['type'], 'start_session')
            self.assertEqual(message['seq'], seq)
            self.assertEqual(message['payload']['request_seq'], seq)
            self.assertEqual(message['payload']['session_id'], self.session.id)
            self.assertEqual(message['payload']['config']['host'], 'https://example.com')
        finally:
            await comm.disconnect()

    async def test_control_close_uses_4401(self):
        """吊销路径：服务端主动断开活跃连接（4401）"""
        comm = await self.connect_authed_agent()
        await agent_channel.aclose_agent(self.agent.id, code=4401)

        output = await comm.receive_output(timeout=2)

        self.assertEqual(output['type'], 'websocket.close')
        self.assertEqual(output['code'], 4401)

    async def test_duplicate_request_seq_is_dropped(self):
        """T-04-6：重复 request_seq 回执幂等丢弃（LRU 去重）"""
        debug_ws, connected, _ = await self.connect_subscriber(
            f'/ws/debug/{self.session.id}/')
        self.assertTrue(connected)
        comm = await self.connect_authed_agent()
        try:
            result = {'session_id': self.session.id, 'request_seq': 42, 'ok': True}
            await comm.send_json_to({'type': 'action_result', 'seq': 10,
                                     'ts': _now_ms(), 'payload': result})
            first = await debug_ws.receive_json_from(timeout=2)
            self.assertEqual(first['type'], 'action_result')
            self.assertEqual(first['payload']['request_seq'], 42)

            await comm.send_json_to({'type': 'action_result', 'seq': 10,
                                     'ts': _now_ms(), 'payload': result})
            self.assertTrue(await debug_ws.receive_nothing(timeout=0.2))
        finally:
            await comm.disconnect()
            await debug_ws.disconnect()

    async def test_step_highlight_broadcasts_to_debug_group(self):
        """F-4：step_highlight 只转发 debug 组，不落库、不带截图。"""
        debug_ws, connected, _ = await self.connect_subscriber(
            f'/ws/debug/{self.session.id}/')
        self.assertTrue(connected)
        comm = await self.connect_authed_agent()
        try:
            await comm.send_json_to({
                'type': 'step_highlight', 'seq': 11, 'ts': _now_ms(),
                'payload': {'session_id': self.session.id, 'step_seq': 9,
                            'status': 'running'},
            })
            event = await debug_ws.receive_json_from(timeout=2)
            self.assertEqual(event['type'], 'step_highlight')
            self.assertEqual(event['payload'], {
                'session_id': self.session.id, 'step_seq': 9, 'status': 'running',
            })
        finally:
            await comm.disconnect()
            await debug_ws.disconnect()

    async def test_session_closed_releases_mapping_and_stops_session(self):
        record_ws, connected, _ = await self.connect_subscriber(
            f'/ws/record/{self.session.id}/')
        self.assertTrue(connected)
        comm = await self.connect_authed_agent()
        try:
            await database_sync_to_async(agent_channel.acquire_session_map)(
                self.agent.id, self.session.id)
            await comm.send_json_to({
                'type': 'session_closed', 'seq': 5, 'ts': _now_ms(),
                'payload': {'session_id': self.session.id, 'request_seq': 3,
                            'reason': 'requested'}})

            event = await record_ws.receive_json_from(timeout=2)

            self.assertEqual(event['type'], 'session_closed')
            self.assertEqual(event['payload']['session_id'], self.session.id)
            await self.refresh(self.session)
            self.assertEqual(self.session.status, 'stopped')
            self.assertIsNone(self.redis.get(f'agent:{self.agent.id}:session'))
            self.assertIsNone(self.redis.get(f'session:{self.session.id}'))
        finally:
            await comm.disconnect()
            await record_ws.disconnect()

    async def test_browser_crashed_marks_session_stopped(self):
        record_ws, connected, _ = await self.connect_subscriber(
            f'/ws/record/{self.session.id}/')
        self.assertTrue(connected)
        comm = await self.connect_authed_agent()
        try:
            await database_sync_to_async(agent_channel.acquire_session_map)(
                self.agent.id, self.session.id)
            await comm.send_json_to({
                'type': 'browser_crashed', 'seq': 6, 'ts': _now_ms(),
                'payload': {'session_id': self.session.id,
                            'code': 'browser_crashed', 'message': 'crash'}})

            event = await record_ws.receive_json_from(timeout=2)

            self.assertEqual(event['type'], 'browser_crashed')
            await self.refresh(self.session)
            self.assertEqual(self.session.status, 'stopped')
            self.assertIsNone(self.redis.get(f'agent:{self.agent.id}:session'))
        finally:
            await comm.disconnect()
            await record_ws.disconnect()


class AgentWsSingleConnectionTest(AgentWsTestBase):
    async def test_second_connection_supersedes_first_with_4009(self):
        """P3：同 Agent 第二条连接认证成功 → 先顶掉旧连接（4009）再入组"""
        first = await self.connect_authed_agent()
        calls = []
        agent_group = agent_channel.agent_group(self.agent.id)
        original_group_add = InMemoryChannelLayer.group_add
        original_aclose = agent_channel.aclose_agent

        async def tracked_group_add(layer, group, channel):
            if group == agent_group:
                calls.append('group_add')
            return await original_group_add(layer, group, channel)

        async def tracked_aclose(agent_id, code=4401):
            calls.append(('aclose_agent', agent_id, code))
            return await original_aclose(agent_id, code=code)

        second = None
        try:
            with patch.object(InMemoryChannelLayer, 'group_add', tracked_group_add), \
                    patch.object(agent_channel, 'aclose_agent', tracked_aclose):
                second = await self.connect_authed_agent()

            output = await first.receive_output(timeout=2)
            self.assertEqual(output['type'], 'websocket.close')
            self.assertEqual(output['code'], 4009)
            self.assertEqual(
                calls, [('aclose_agent', self.agent.id, 4009), 'group_add'])
            # 新连接未被自己发出的 close 指令波及，仍可正常收发
            await second.send_json_to({'type': 'heartbeat', 'seq': 2, 'ts': _now_ms(),
                                       'payload': {'busy': False}})
            self.assertEqual(
                (await second.receive_json_from(timeout=2))['type'], 'heartbeat_ack')
        finally:
            if second is not None:
                await second.disconnect()


class AgentWsStepFlowTest(AgentWsTestBase):
    async def send_ready(self, comm, request_seq=100):
        await comm.send_json_to({
            'type': 'session_ready', 'seq': 2, 'ts': _now_ms(),
            'payload': {'session_id': self.session.id, 'request_seq': request_seq}})

    async def send_step(self, comm, value, seq=3):
        await comm.send_json_to({
            'type': 'session_step', 'seq': seq, 'ts': _now_ms(),
            'payload': {'session_id': self.session.id,
                        'step': {'action': 'click', 'method': 'css selector',
                                 'value': value}}})

    async def test_session_step_persisted_and_broadcast_in_seq_order(self):
        """T-04-2：按 seq 落库 RecordStep + record:{sid} 组收到同序事件"""
        record_ws, connected, _ = await self.connect_subscriber(
            f'/ws/record/{self.session.id}/')
        self.assertTrue(connected)
        comm = await self.connect_authed_agent()
        try:
            await self.send_ready(comm)
            self.assertEqual((await record_ws.receive_json_from(timeout=2))['type'],
                             'session_ready')

            await self.send_step(comm, '#first', seq=3)
            await self.send_step(comm, '#second', seq=4)

            first = await record_ws.receive_json_from(timeout=2)
            second = await record_ws.receive_json_from(timeout=2)

            self.assertEqual(first['type'], 'session_step')
            self.assertEqual(first['payload']['step']['value'], '#first')
            self.assertEqual(first['payload']['step_seq'], 1)
            self.assertEqual(second['payload']['step']['value'], '#second')
            self.assertEqual(second['payload']['step_seq'], 2)

            steps = await database_sync_to_async(
                lambda: list(RecordStep.objects.filter(session=self.session)
                             .order_by('seq').values_list('seq', 'action', 'value')))()
            self.assertEqual(steps, [(1, 'click', '#first'), (2, 'click', '#second')])
        finally:
            await comm.disconnect()
            await record_ws.disconnect()

    async def test_steps_before_ready_are_buffered_then_flushed(self):
        """T-04-3（L-1）：session_step 早于 session_ready 先缓冲，ready 后按序落库广播"""
        record_ws, connected, _ = await self.connect_subscriber(
            f'/ws/record/{self.session.id}/')
        self.assertTrue(connected)
        comm = await self.connect_authed_agent()
        try:
            await self.send_step(comm, '#a', seq=3)
            await self.send_step(comm, '#b', seq=4)
            await asyncio.sleep(0.1)
            count = await database_sync_to_async(
                lambda: RecordStep.objects.filter(session=self.session).count())()
            self.assertEqual(count, 0)

            await self.send_ready(comm)

            self.assertEqual((await record_ws.receive_json_from(timeout=2))['type'],
                             'session_ready')
            first = await record_ws.receive_json_from(timeout=2)
            second = await record_ws.receive_json_from(timeout=2)
            self.assertEqual(first['payload']['step']['value'], '#a')
            self.assertEqual(second['payload']['step']['value'], '#b')
            self.assertEqual(first['payload']['step_seq'], 1)
            self.assertEqual(second['payload']['step_seq'], 2)
        finally:
            await comm.disconnect()
            await record_ws.disconnect()

    async def test_buffer_overflow_emits_event_and_closes(self):
        """T-04-3：缓冲超 100 条 → session_buffer_overflow 事件 + 断连"""
        comm = await self.connect_authed_agent()
        for index in range(101):
            await self.send_step(comm, f'#overflow-{index}', seq=3)

        event_output = await comm.receive_output(timeout=5)
        self.assertEqual(event_output['type'], 'websocket.send')
        event = json.loads(event_output['text'])
        self.assertEqual(event['type'], 'session_buffer_overflow')
        self.assertEqual(event['payload']['limit'], 100)
        self.assertEqual(event['payload']['session_id'], self.session.id)

        close_output = await comm.receive_output(timeout=2)
        self.assertEqual(close_output['type'], 'websocket.close')
        self.assertEqual(close_output['code'], 4400)

    async def test_session_state_reconnect_restores_step_flow(self):
        """断线重连：session_state(active) 直接视为 ready，步骤照常落库"""
        comm = await self.connect_authed_agent()
        try:
            await comm.send_json_to({
                'type': 'session_state', 'seq': 2, 'ts': _now_ms(),
                'payload': {'session_id': self.session.id, 'active': True}})
            await self.send_step(comm, '#after-reconnect', seq=3)
            await asyncio.sleep(0.2)

            steps = await database_sync_to_async(
                lambda: list(RecordStep.objects.filter(session=self.session)
                             .values_list('seq', 'value')))()
            self.assertEqual(steps, [(1, '#after-reconnect')])
        finally:
            await comm.disconnect()

    async def test_session_step_for_foreign_session_is_not_persisted(self):
        """项目隔离：ready/step 指向非本 Agent 会话时不落库（仅本 Agent 会话可落）"""
        other_agent = await database_sync_to_async(Agent.objects.create)(
            project=self.project, user=self.user, name='Agent-B',
            token_hash=agent_service.hash_secret('ws-token-b'),
            token_expires_at=timezone.now() + timedelta(days=90))
        foreign_session = await database_sync_to_async(RecordSession.objects.create)(
            project=self.project, name='外部会话', status='recording',
            created_by=self.user, agent=other_agent)
        comm = await self.connect_authed_agent()
        try:
            await comm.send_json_to({
                'type': 'session_ready', 'seq': 2, 'ts': _now_ms(),
                'payload': {'session_id': foreign_session.id, 'request_seq': 1}})
            await comm.send_json_to({
                'type': 'session_step', 'seq': 3, 'ts': _now_ms(),
                'payload': {'session_id': foreign_session.id,
                            'step': {'action': 'click', 'value': '#nope'}}})
            await asyncio.sleep(0.2)
            count = await database_sync_to_async(
                lambda: RecordStep.objects.filter(session=foreign_session).count())()
            self.assertEqual(count, 0)
        finally:
            await comm.disconnect()


class AgentWsSubscriptionTest(AgentWsTestBase):
    async def test_record_ws_requires_cookie(self):
        """L-4：未登录前端通道以 4403 关闭（先 accept 再 close，浏览器可见关闭码）"""
        comm = WebsocketCommunicator(application, f'/ws/record/{self.session.id}/')
        connected, _ = await comm.connect()

        self.assertTrue(connected, '无权订阅也需先完成握手，否则浏览器只能看到 1006')
        message = await comm.receive_output(timeout=2)
        self.assertEqual(message['type'], 'websocket.close')
        self.assertEqual(message['code'], 4403)

    async def test_record_ws_forbids_foreign_project(self):
        comm, connected, _ = await self.connect_subscriber(
            f'/ws/record/{self.session.id}/', user=self.foreign_user)

        self.assertTrue(connected)
        message = await comm.receive_output(timeout=2)
        self.assertEqual(message['type'], 'websocket.close')
        self.assertEqual(message['code'], 4403)

    async def test_record_ws_accepts_project_member_and_streams(self):
        record_ws, connected, _ = await self.connect_subscriber(
            f'/ws/record/{self.session.id}/')
        self.assertTrue(connected)
        try:
            await agent_channel.abroadcast(
                agent_channel.record_group(self.session.id), 'session_step',
                {'session_id': self.session.id, 'step_seq': 9, 'step': {'seq': 9}})
            event = await record_ws.receive_json_from(timeout=2)
            self.assertEqual(event['type'], 'session_step')
            self.assertEqual(event['payload']['step_seq'], 9)
            self.assertEqual(event['seq'], 1)
        finally:
            await record_ws.disconnect()

    async def test_agents_ws_rejects_missing_or_foreign_project(self):
        comm, connected, _ = await self.connect_subscriber('/ws/agents/')
        self.assertTrue(connected)
        message = await comm.receive_output(timeout=2)
        self.assertEqual(message['type'], 'websocket.close')
        self.assertEqual(message['code'], 4403)

        comm2, connected2, _ = await self.connect_subscriber(
            f'/ws/agents/?project_id={self.foreign_project.id}')
        self.assertTrue(connected2)
        message2 = await comm2.receive_output(timeout=2)
        self.assertEqual(message2['type'], 'websocket.close')
        self.assertEqual(message2['code'], 4403)

    async def test_debug_ws_accepts_project_member(self):
        debug_ws, connected, _ = await self.connect_subscriber(
            f'/ws/debug/{self.session.id}/')
        self.assertTrue(connected)
        await debug_ws.disconnect()


class AgentWsLoopPolicyTest(SimpleTestCase):
    def test_windows_policy_stays_proactor_after_channels_testing_import(self):
        """回归：channels.testing 导入 daphne 会把策略切到 Selector，Selector 不支持
        子进程传输，会让同进程后续 locator_probe 等用例 NotImplementedError。"""
        if sys.platform != 'win32':
            self.skipTest('Windows 专属')
        self.assertIsInstance(
            asyncio.get_event_loop_policy(), asyncio.WindowsProactorEventLoopPolicy)


class BroadcastRunningLoopTest(SimpleTestCase):
    """#127：调用线程已有事件循环（Playwright 同步 API 的形态）时，广播仍能投递。

    历史口径：debug 工作线程执行步骤后调 agent_channel.broadcast，
    ``async_to_sync`` 与该线程的运行中事件循环冲突，报
    「You cannot use AsyncToSync in the same thread as an async event loop」，
    高亮事件被丢弃（前端靠轮询兜底）。
    """

    class _RecordingLayer:
        def __init__(self):
            self.received = []

        async def group_send(self, group, message):
            self.received.append((group, message))

    def test_broadcast_inside_running_loop_delivers(self):
        layer = self._RecordingLayer()

        async def _call_inside_loop():
            # 同步函数直接在协程内调用：此刻本线程有运行中的事件循环
            return agent_channel.broadcast(
                'debug.1', 'step_highlight', {'session_id': 1, 'step_seq': 2, 'status': 'passed'})

        with patch.object(agent_channel, 'get_channel_layer', return_value=layer):
            ok = asyncio.run(_call_inside_loop())

        self.assertTrue(ok)
        self.assertEqual(len(layer.received), 1)
        group, message = layer.received[0]
        self.assertEqual(group, 'debug.1')
        self.assertEqual(message['event'], 'step_highlight')
        self.assertEqual(message['payload']['step_seq'], 2)

    def test_broadcast_without_loop_still_delivers(self):
        layer = self._RecordingLayer()
        with patch.object(agent_channel, 'get_channel_layer', return_value=layer):
            self.assertTrue(agent_channel.broadcast('record.1', 'session_step', {'n': 1}))
        self.assertEqual(len(layer.received), 1)
        self.assertEqual(layer.received[0][1]['event'], 'session_step')
