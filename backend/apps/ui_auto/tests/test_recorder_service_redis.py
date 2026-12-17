"""RecordSessionService Redis 登记（US-AGENT-01）：映射写删、TTL、无映射回收。"""
from datetime import timedelta
from unittest.mock import patch

import fakeredis
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from apps.core.models import Project
from apps.ui_auto.models import RecordSession, RecordStep
from apps.ui_auto.services import redis_runtime
from apps.ui_auto.services.recorder_service import SESSION_TTL_SECONDS, RecordSessionService


class RecordSessionRedisTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.service = RecordSessionService()
        self.server = fakeredis.FakeServer()
        self.client = fakeredis.FakeStrictRedis(server=self.server)
        self._patches = [
            patch.object(redis_runtime, 'get_client', return_value=self.client),
            patch.object(redis_runtime, 'is_available', return_value=True),
        ]
        for p in self._patches:
            p.start()
        self.session = RecordSession.objects.create(
            project=self.project, name='r1', host='https://example.com',
            status='recording', created_by=self.user, mode='manual')

    def tearDown(self):
        for p in self._patches:
            p.stop()

    def test_start_registers_mapping_with_ttl(self):
        """start_session：写 session:{id} 映射（TTL=3h）。"""
        def fake_worker(*args):
            args[4]['ok'] = True   # result 字典
            args[3].set()          # ready_event
        with patch.object(RecordSessionService, '_session_worker', side_effect=fake_worker):
            ok = self.service.start_session(self.session.id)
        self.assertTrue(ok)
        key = f'session:{self.session.id}'
        self.assertTrue(self.client.exists(key))
        self.assertGreater(self.client.ttl(key), SESSION_TTL_SECONDS - 60)
        self.assertLessEqual(self.client.ttl(key), SESSION_TTL_SECONDS)

    def test_stop_deletes_mapping(self):
        """stop_session：删除映射 + 状态 stopped，无本地 worker 时清理标签孤儿。"""
        self.client.set(f'session:{self.session.id}', 'local:1', ex=SESSION_TTL_SECONDS)
        with patch.object(self.service, '_kill_stale_processes') as mock_kill:
            self.service.stop_session(self.session.id)
        self.assertFalse(self.client.exists(f'session:{self.session.id}'))
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'stopped')
        mock_kill.assert_called_once_with(self.session.id)

    def test_save_step_refreshes_existing_mapping_ttl(self):
        """录制步骤活动把现存映射续期到 3h。"""
        key = f'session:{self.session.id}'
        self.client.set(key, 'local:1', ex=60)
        self.service._save_step(self.session.id, {'action': 'click', 'value': '//button'})
        self.assertGreater(self.client.ttl(key), SESSION_TTL_SECONDS - 60)
        self.assertLessEqual(self.client.ttl(key), SESSION_TTL_SECONDS)

    def test_save_step_does_not_recreate_missing_mapping(self):
        """活动续期不重建已过期映射，避免在 sweeper 前复活过期会话。"""
        key = f'session:{self.session.id}'
        self.service._save_step(self.session.id, {'action': 'click', 'value': '//button'})
        self.assertFalse(self.client.exists(key))

    def test_sweep_only_clears_stale_unmapped(self):
        """仅回收 3h 无活动且无映射会话；同龄有效映射不停止、不清进程。"""
        other = RecordSession.objects.create(
            project=self.project, name='r2', host='https://example.com',
            status='recording', created_by=self.user, mode='manual')
        stale_at = timezone.now() - timedelta(seconds=SESSION_TTL_SECONDS + 60)
        RecordSession.objects.filter(id__in=[self.session.id, other.id]).update(created_at=stale_at)
        self.client.set(f'session:{other.id}', 'local:1', ex=SESSION_TTL_SECONDS)
        with patch.object(self.service, '_kill_stale_processes') as mock_kill:
            count = self.service.sweep_redisless_recordings()
        self.assertEqual(count, 1)
        self.session.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(self.session.status, 'stopped')
        self.assertEqual(other.status, 'recording')
        mock_kill.assert_called_once_with(self.session.id)

    def test_sweep_after_redis_recovery_skips_recent_unmapped(self):
        """Redis 恢复后不立即误回收未写入映射的新会话。"""
        with patch.object(self.service, '_kill_stale_processes') as mock_kill:
            count = self.service.sweep_redisless_recordings()
        self.assertEqual(count, 0)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'recording')
        mock_kill.assert_not_called()

    def test_sweep_uses_latest_step_as_activity(self):
        """创建时间超过 3h 但最近步骤仍活跃的会话不被误回收。"""
        stale_at = timezone.now() - timedelta(seconds=SESSION_TTL_SECONDS + 60)
        RecordSession.objects.filter(id=self.session.id).update(created_at=stale_at)
        RecordStep.objects.create(
            session=self.session, seq=1, action='click', method='id', value='btn')
        with patch.object(self.service, '_kill_stale_processes') as mock_kill:
            count = self.service.sweep_redisless_recordings()
        self.assertEqual(count, 0)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'recording')
        mock_kill.assert_not_called()

    def test_sweep_returns_zero_when_redis_down(self):
        """Redis 不可用时 sweep 直接返回 0，不做 DB 状态或进程清理。"""
        with patch.object(redis_runtime, 'is_available', return_value=False), \
                patch.object(self.service, '_kill_stale_processes') as mock_kill:
            self.assertEqual(self.service.sweep_redisless_recordings(), 0)
        mock_kill.assert_not_called()
