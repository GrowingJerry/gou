"""ExecutionQueue Redis 化（US-AGENT-01）：fakeredis 内存实现，无需真实 Redis。

覆盖：enqueue 写 List、BRPOPLPUSH 消费一次（多实例共享 server 模拟多 Worker）、
计数器 INCR/DECR 归零且不为负、Redis 断开回退内存、启动恢复去重 + 会话失效。
"""
import json
from unittest.mock import MagicMock, patch

import fakeredis
from django.contrib.auth.models import User
from django.test import TransactionTestCase

from apps.core.models import Project
from apps.ui_auto.models import RecordSession, TestReport
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.services import redis_runtime
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import ExecutionQueue


def _fresh_queue():
    q = object.__new__(ExecutionQueue)
    q._initialized = False
    q.__init__()
    q.max_concurrent = 2
    return q


class ExecutionQueueRedisTest(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='Login Test', created_by=self.user)
        self.server = fakeredis.FakeServer()
        self.client = fakeredis.FakeStrictRedis(server=self.server)
        self.q = _fresh_queue()
        self._patches = [
            patch.object(redis_runtime, 'get_client', return_value=self.client),
            patch.object(redis_runtime, 'is_available', return_value=True),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        self.q._stop_event.set()
        for thread in (self.q._worker_thread, self.q._monitor_thread):
            if thread and thread.is_alive():
                thread.join(timeout=2)
        for p in self._patches:
            p.stop()

    def test_enqueue_writes_list_and_two_workers_each_consume_once(self):
        """两个 Queue 实例共享 server：各自只消费到自己那份，不重复不遗漏（#49 根因修复）。"""
        r1 = ExecutionService.create_run(self.case.id, 'https://example.com')
        case2 = UiTestCase.objects.create(
            project=self.project, name='Login Test 2', created_by=self.user)
        r2 = ExecutionService.create_run(case2.id, 'https://example.com')
        q2 = _fresh_queue()
        seen = []
        for q in (self.q, q2):
            q._execute_task = MagicMock(side_effect=lambda task: seen.append(task['run_id']))
        with patch.object(self.q, 'ensure_started'), patch.object(q2, 'ensure_started'):
            self.q.enqueue(r1.id, self.case.id, 'https://example.com')
            q2.enqueue(r2.id, self.case.id, 'https://example.com')
        self.q._worker_once()
        q2._worker_once()
        self.assertEqual(sorted(seen), sorted([r1.id, r2.id]))
        self.assertEqual(self.client.llen('exec:queue'), 0)

    def test_counter_release_is_idempotent_and_never_negative(self):
        """生产释放路径：同一 reservation 重复释放也只 DECR 一次。"""
        reservation = self.q._acquire_redis_slot(self.client)
        self.assertEqual(int(self.client.get('exec:running')), 1)
        self.q._release_reservation(reservation)
        self.assertEqual(int(self.client.get('exec:running')), 0)
        self.q._release_reservation(reservation)
        self.assertEqual(int(self.client.get('exec:running')), 0)

    def test_redis_down_falls_back_to_memory(self):
        """Redis 不可用时回退进程内队列（零回归）。"""
        with patch.object(redis_runtime, 'is_available', return_value=False), \
                patch.object(self.q, 'ensure_started'):
            self.q.enqueue(999, self.case.id, 'https://example.com')
        self.assertEqual(self.q.queue.qsize(), 1)
        self.assertEqual(self.client.llen('exec:queue'), 0)

    def test_recover_on_startup_dedup_and_session_stop(self):
        """启动恢复：queued 重入队（二次执行不重复）+ recording 会话停止。"""
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        session = RecordSession.objects.create(
            project=self.project, name='r1', host='https://example.com',
            status='recording', created_by=self.user, mode='manual')
        with patch.object(self.q, 'ensure_started'):  # 只测恢复去重；线程启动由冷启动测试单独覆盖
            self.q.recover_on_startup()
            self.assertEqual(self.client.llen('exec:queue'), 1)
            self.q.recover_on_startup()  # 幂等：不重复入队
            self.assertEqual(self.client.llen('exec:queue'), 1)
        session.refresh_from_db()
        self.assertEqual(session.status, 'stopped')
        report.refresh_from_db()
        self.assertEqual(report.status, 'queued')

    def test_cold_start_existing_queue_starts_worker_without_enqueue(self):
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        self.client.lpush('exec:queue', json.dumps({
            'run_id': report.id, 'case_id': self.case.id, 'host': report.host,
        }))

        with patch.object(self.q, 'ensure_started') as start, \
                patch.object(self.q, 'enqueue') as enqueue:
            self.q.recover_on_startup()

        enqueue.assert_not_called()
        start.assert_called_once_with()
        self.assertEqual(self.client.llen('exec:queue'), 1)

    def test_cold_start_without_work_does_not_start_threads(self):
        with patch.object(self.q, 'ensure_started') as start:
            self.q.recover_on_startup()
        start.assert_not_called()
