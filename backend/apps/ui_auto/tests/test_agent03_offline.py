"""US-AGENT-03 PBI-04：Agent 心跳超时离线检测（L-2）与调度任务注册。"""
import shutil
import tempfile
import time
from datetime import timedelta
from unittest.mock import patch

import fakeredis
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.core.models import Project
from apps.ui_auto import scheduler as scheduler_module
from apps.ui_auto.models import Agent, RecordSession
from apps.ui_auto.scheduler import scan_offline_agents_job
from apps.ui_auto.services import agent_channel, agent_service, redis_runtime
from apps.ui_auto.services.recorder_service import RecordSessionService

_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_agent03_offline_')
IN_MEMORY_LAYER = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}}


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT, CHANNEL_LAYERS=IN_MEMORY_LAYER)
class AgentOfflineScanTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='scanuser', password='12345')
        self.project = Project.objects.create(
            name='扫描项目', owner=self.user, created_by=self.user)

    def create_agent(self, name, status='online', heartbeat_ago_seconds=10):
        return Agent.objects.create(
            project=self.project, user=self.user, name=name, status=status,
            last_heartbeat_at=(timezone.now() - timedelta(seconds=heartbeat_ago_seconds)
                               if heartbeat_ago_seconds is not None else None))

    def test_stale_online_and_busy_agents_marked_offline_and_broadcast(self):
        """L-2：心跳停 90s+ 的 online/busy Agent 置 offline 并广播 agents.{project_id}"""
        stale_online = self.create_agent('Stale-Online', 'online', heartbeat_ago_seconds=91)
        stale_busy = self.create_agent('Stale-Busy', 'busy', heartbeat_ago_seconds=600)

        with patch.object(agent_service.agent_channel, 'broadcast',
                          return_value=True) as broadcast:
            offline_ids = agent_service.scan_offline_agents()

        self.assertEqual(sorted(offline_ids), sorted([stale_online.id, stale_busy.id]))
        self.assertEqual(Agent.objects.filter(status='offline').count(), 2)
        groups = [call.args[0] for call in broadcast.call_args_list]
        self.assertEqual(groups, [f'agents.{self.project.id}'] * 2)
        for call in broadcast.call_args_list:
            self.assertEqual(call.args[1], 'agent_status')
            self.assertEqual(call.args[2]['status'], 'offline')

    def test_fresh_heartbeat_and_offline_agents_untouched(self):
        fresh = self.create_agent('Fresh', 'online', heartbeat_ago_seconds=30)
        already_offline = self.create_agent('Old', 'offline', heartbeat_ago_seconds=600)

        with patch.object(agent_service.agent_channel, 'broadcast',
                          return_value=True) as broadcast:
            offline_ids = agent_service.scan_offline_agents()

        self.assertEqual(offline_ids, [])
        broadcast.assert_not_called()
        fresh.refresh_from_db()
        already_offline.refresh_from_db()
        self.assertEqual(fresh.status, 'online')
        self.assertEqual(already_offline.status, 'offline')

    def test_agent_without_heartbeat_never_connected_is_ignored(self):
        never = self.create_agent('Never', 'offline', heartbeat_ago_seconds=None)

        with patch.object(agent_service.agent_channel, 'broadcast', return_value=True):
            offline_ids = agent_service.scan_offline_agents()

        self.assertEqual(offline_ids, [])
        never.refresh_from_db()
        self.assertEqual(never.status, 'offline')

    def test_job_wrapper_returns_ids_and_swallows_errors(self):
        stale = self.create_agent('Stale', 'online', heartbeat_ago_seconds=120)
        with patch.object(agent_service.agent_channel, 'broadcast', return_value=True):
            self.assertEqual(scan_offline_agents_job(), [stale.id])

        with patch.object(agent_service, 'scan_offline_agents',
                          side_effect=RuntimeError('db down')):
            self.assertEqual(scan_offline_agents_job(), [])


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT, CHANNEL_LAYERS=IN_MEMORY_LAYER)
class AgentRedisTestBase(TestCase):
    """运行态键走 fakeredis、组广播走补丁（不触真实 Redis / Channel layer）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='agent03redis', password='12345')
        self.project = Project.objects.create(
            name='运行态项目', owner=self.user, created_by=self.user)
        self.redis = fakeredis.FakeStrictRedis(
            server=fakeredis.FakeServer(), decode_responses=True)
        self._patches = [
            patch.object(redis_runtime, 'get_client', return_value=self.redis),
            patch.object(redis_runtime, 'is_available', return_value=True),
        ]
        self._broadcast_patch = patch.object(
            agent_service.agent_channel, 'broadcast', return_value=True)
        self.broadcast = self._broadcast_patch.start()
        for p in self._patches:
            p.start()

    def tearDown(self):
        self._broadcast_patch.stop()
        for p in self._patches:
            p.stop()

    def create_agent(self, name='Agent-1', status='online', heartbeat_ago_seconds=10):
        return Agent.objects.create(
            project=self.project, user=self.user, name=name, status=status,
            token_hash=agent_service.hash_secret(f'token-{name}'),
            token_expires_at=timezone.now() + timedelta(days=90),
            last_heartbeat_at=timezone.now() - timedelta(seconds=heartbeat_ago_seconds))

    def create_session(self, name='Agent 会话', agent=None, status='recording'):
        return RecordSession.objects.create(
            project=self.project, name=name, status=status,
            host='https://example.com', created_by=self.user, agent=agent)

    def closed_events(self):
        return [call for call in self.broadcast.call_args_list
                if call.args[1] == 'session_closed']


class AgentOfflineSessionClosureTest(AgentRedisTestBase):
    def test_offline_agent_recording_session_closed_status_stays_offline(self):
        """P1：心跳超时收口占用会话——广播 agent_offline，且不把 Agent 翻回 online"""
        agent = self.create_agent('Stale', 'busy', heartbeat_ago_seconds=120)
        session = self.create_session('占用的会话', agent=agent)
        agent_channel.acquire_session_map(agent.id, session.id)

        offline_ids = agent_service.scan_offline_agents()

        self.assertEqual(offline_ids, [agent.id])
        session.refresh_from_db()
        self.assertEqual(session.status, 'stopped')
        events = self.closed_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].args[0], f'record.{session.id}')
        self.assertEqual(events[0].args[2],
                         {'session_id': session.id, 'reason': 'agent_offline'})
        agent.refresh_from_db()
        self.assertEqual(agent.status, 'offline')
        self.assertIsNone(self.redis.get(f'agent:{agent.id}:session'))
        self.assertIsNone(self.redis.get(f'session:{session.id}'))


class AgentStuckDispatchTest(AgentRedisTestBase):
    def test_stuck_dispatch_closed_with_agent_no_ready_and_marker_cleared(self):
        """P1：派发标记超 AGENT_READY_TIMEOUT → 收口 + agent_no_ready + 标记清除"""
        agent = self.create_agent('Busy', 'busy')
        session = self.create_session(agent=agent)
        self.redis.set(f'session:{session.id}:dispatching', str(int(time.time()) - 31))

        closed_ids = agent_service.scan_stuck_dispatches()

        self.assertEqual(closed_ids, [session.id])
        session.refresh_from_db()
        self.assertEqual(session.status, 'stopped')
        events = self.closed_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].args[0], f'record.{session.id}')
        self.assertEqual(events[0].args[2],
                         {'session_id': session.id, 'reason': 'agent_no_ready'})
        self.assertIsNone(agent_channel.read_dispatch_pending(session.id))
        agent.refresh_from_db()
        self.assertEqual(agent.status, 'busy')  # 状态以心跳为准，不被会话收口改写

    def test_fresh_dispatch_marker_keeps_session_recording(self):
        agent = self.create_agent('Busy', 'busy')
        session = self.create_session(agent=agent)
        self.redis.set(f'session:{session.id}:dispatching', str(int(time.time()) - 5))

        self.assertEqual(agent_service.scan_stuck_dispatches(), [])

        session.refresh_from_db()
        self.assertEqual(session.status, 'recording')
        self.assertIsNotNone(agent_channel.read_dispatch_pending(session.id))
        self.assertEqual(self.closed_events(), [])

    def test_mark_session_ready_clears_dispatch_marker(self):
        agent = self.create_agent('Busy', 'busy')
        session = self.create_session(agent=agent)
        agent_channel.acquire_session_map(agent.id, session.id)
        agent_channel.mark_dispatch_pending(session.id)
        self.assertIsNotNone(agent_channel.read_dispatch_pending(session.id))

        agent_service.mark_session_ready(agent, session.id, notify=False)

        self.assertIsNone(agent_channel.read_dispatch_pending(session.id))
        agent.refresh_from_db()
        self.assertEqual(agent.status, 'busy')


class AgentSessionStopDelegationTest(AgentRedisTestBase):
    def test_stop_session_delegates_agent_session_to_agent_service(self):
        """P2-5：Agent 会话经 stop_session 收口——下发 stop_session 命令 + 置 stopped"""
        agent = self.create_agent('Busy', 'busy')
        session = self.create_session(agent=agent)
        agent_channel.acquire_session_map(agent.id, session.id)
        service = RecordSessionService()

        with patch.object(agent_channel, 'send_command', return_value=8) as send_command, \
                patch.object(service, '_kill_stale_processes') as kill_stale:
            result = service.stop_session(session.id)

        self.assertTrue(result)
        session.refresh_from_db()
        self.assertEqual(session.status, 'stopped')
        self.assertEqual(send_command.call_args.args[1], 'stop_session')
        self.assertEqual(send_command.call_args.args[2]['session_id'], session.id)
        self.assertIsNone(self.redis.get(f'agent:{agent.id}:session'))
        self.assertIsNone(self.redis.get(f'session:{session.id}'))
        kill_stale.assert_not_called()  # 委托路径不走本地浏览器/进程清理


class AgentIdleReconcileTest(AgentRedisTestBase):
    """D2：Agent 进程重启后心跳正常（离线看门狗不触发）时旧会话必须收口。"""

    def _age(self, session, seconds=60):
        RecordSession.objects.filter(id=session.id).update(
            created_at=timezone.now() - timedelta(seconds=seconds))
        session.refresh_from_db()

    def test_idle_declaration_closes_stale_recording_session(self):
        """新进程声明无现场 → 旧 recording 收口为 browser_lost（不伪称用户停止）。"""
        agent = self.create_agent('Busy', 'busy')
        session = self.create_session(agent=agent)
        self._age(session)
        agent_channel.acquire_session_map(agent.id, session.id)

        closed = agent_service.reconcile_idle_agent_sessions(agent)

        self.assertEqual(closed, [session.id])
        session.refresh_from_db()
        self.assertEqual(session.status, 'stopped')
        events = self.closed_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].args[0], f'record.{session.id}')
        self.assertEqual(events[0].args[2],
                         {'session_id': session.id, 'reason': 'browser_lost'})
        self.assertIsNone(self.redis.get(f'agent:{agent.id}:session'))
        self.assertIsNone(self.redis.get(f'session:{session.id}'))
        self.assertIsNone(agent_channel.read_dispatch_pending(session.id))
        agent.refresh_from_db()
        self.assertEqual(agent.status, 'online')  # 心跳仍是权威，只释放占用

    def test_idle_declaration_skips_session_being_dispatched(self):
        agent = self.create_agent('Busy', 'busy')
        session = self.create_session(agent=agent)
        self._age(session)
        agent_channel.acquire_session_map(agent.id, session.id)
        agent_channel.mark_dispatch_pending(session.id)

        self.assertEqual(agent_service.reconcile_idle_agent_sessions(agent), [])
        session.refresh_from_db()
        self.assertEqual(session.status, 'recording')

    def test_idle_declaration_keeps_other_agents_sessions(self):
        agent = self.create_agent('Busy', 'busy')
        other = self.create_agent('Other', 'busy')
        session = self.create_session(agent=other)
        self._age(session)
        agent_channel.acquire_session_map(other.id, session.id)

        self.assertEqual(agent_service.reconcile_idle_agent_sessions(agent), [])
        session.refresh_from_db()
        self.assertEqual(session.status, 'recording')
        self.assertEqual(self.redis.get(f'session:{session.id}'), str(other.id))

    def test_idle_declaration_leaves_stopped_sessions_alone(self):
        agent = self.create_agent('Busy', 'busy')
        session = self.create_session(agent=agent, status='stopped')
        self._age(session)

        self.assertEqual(agent_service.reconcile_idle_agent_sessions(agent), [])
        self.assertEqual(self.closed_events(), [])


class AgentOfflineScanScheduleTest(SimpleTestCase):
    @patch('apps.ui_auto.scheduler.sync_jobs')
    @patch('apps.ui_auto.scheduler.scheduler')
    def test_offline_scan_registered_every_30_seconds(self, mock_scheduler, mock_sync_jobs):
        mock_scheduler.running = False
        with patch(
                'apps.ui_auto.services.process_manager.cleanup_stale_client_processes',
                return_value={'killed': 0, 'pids': []}):
            scheduler_module.start_scheduler()

        offline_calls = [call for call in mock_scheduler.add_job.call_args_list
                         if call.kwargs.get('id') == 'agent_offline_scan']
        self.assertEqual(len(offline_calls), 1)
        args, kwargs = offline_calls[0]
        self.assertIs(args[0], scan_offline_agents_job)
        self.assertEqual(args[1], 'interval')
        self.assertEqual(kwargs['seconds'], 30)
        self.assertTrue(kwargs['replace_existing'])
