"""ExecutionQueue Redis 计数生命周期、热断连与多实例预算测试。"""
import json
import subprocess
import threading
import time
from datetime import timedelta
from unittest.mock import MagicMock, patch

import fakeredis
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TransactionTestCase
from django.utils import timezone
from redis.exceptions import WatchError

from apps.core.models import Project
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.services import redis_runtime
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import ExecutionQueue

HOST = 'https://example.com'


class _ControlledProcess:
    def __init__(self, pid=12345):
        self.pid = pid
        self.returncode = None
        self._exited = threading.Event()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if not self._exited.wait(timeout):
            raise subprocess.TimeoutExpired('controlled-process', timeout)
        return self.returncode

    def terminate(self):
        self.finish(0)

    def kill(self):
        self.finish(-9)

    def finish(self, returncode=0):
        self.returncode = returncode
        self._exited.set()


def _fresh_queue(max_concurrent=1):
    q = object.__new__(ExecutionQueue)
    q._initialized = False
    q.__init__()
    q.max_concurrent = max_concurrent
    return q


def _task(report):
    return {
        'run_id': report.id,
        'case_id': report.case_id,
        'host': report.host,
        'retry_count': 1,
        'token': 'test-token',
    }


class _SynchronizedPipelines:
    """让两个实例都在 WATCH 后继续，强制覆盖旧预算竞态窗口。"""

    def __init__(self, client):
        self.pipeline_factory = client.pipeline
        self.barrier = threading.Barrier(2)
        self.local = threading.local()

    def pipeline(self):
        real_pipe = self.pipeline_factory()
        outer = self

        class Pipe:
            def __enter__(self):
                self.pipe = real_pipe.__enter__()
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return real_pipe.__exit__(exc_type, exc_value, traceback)

            def __getattr__(self, name):
                return getattr(self.pipe, name)

            def watch(self, *keys):
                result = self.pipe.watch(*keys)
                if keys == ('exec:running',) and not getattr(outer.local, 'synced', False):
                    outer.local.synced = True
                    outer.barrier.wait(timeout=5)
                return result

        return Pipe()


class _FailFirstExecutePipelines:
    """第一次 EXEC 在服务端成功后模拟客户端响应丢失。"""

    def __init__(self, client):
        self.pipeline_factory = client.pipeline
        self.failed = False

    def pipeline(self):
        real_pipe = self.pipeline_factory()
        outer = self

        class Pipe:
            def __enter__(self):
                self.pipe = real_pipe.__enter__()
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return real_pipe.__exit__(exc_type, exc_value, traceback)

            def __getattr__(self, name):
                return getattr(self.pipe, name)

            def execute(self, *args, **kwargs):
                result = self.pipe.execute(*args, **kwargs)
                if not outer.failed:
                    outer.failed = True
                    raise ConnectionError('EXEC response lost')
                return result

        return Pipe()


class ExecutionQueueRedisLifecycleTest(TransactionTestCase):
    def setUp(self):
        redis_runtime.reset_for_tests()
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
        for patcher in self._patches:
            patcher.start()

    def tearDown(self):
        self.q._stop_event.set()
        for thread in (self.q._worker_thread, self.q._monitor_thread):
            if thread and thread.is_alive():
                thread.join(timeout=2)
        for patcher in self._patches:
            patcher.stop()
        redis_runtime.reset_for_tests()

    def _new_report(self, case=None):
        return ExecutionService.create_run((case or self.case).id, HOST)

    def _enqueue_redis(self, report):
        self.client.lpush('exec:queue', json.dumps(_task(report)))

    def _start_with_controlled_process(self, report, proc, q=None):
        q = q or self.q
        self._enqueue_redis(report)
        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen', return_value=proc):
            q._worker_once()
        report.refresh_from_db()
        self.assertEqual(report.status, 'running')
        self.assertEqual(int(self.client.get('exec:running')), 1)
        self.assertEqual(self.client.llen('exec:processing'), 0)

    def test_counter_covers_process_runtime_and_releases_on_exit(self):
        report = self._new_report()
        proc = _ControlledProcess()
        self._start_with_controlled_process(report, proc)

        self.assertIsNone(proc.poll())
        self.assertEqual(int(self.client.get('exec:running')), 1)
        self.assertIn(report.id, self.q.running_tasks)

        proc.finish(0)
        self.q._monitor_once()

        self.assertEqual(int(self.client.get('exec:running')), 0)
        self.assertNotIn(report.id, self.q.running_tasks)
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')
        self.q._monitor_once()
        self.assertEqual(int(self.client.get('exec:running')), 0)

    def test_dispatch_early_return_releases_reservation(self):
        report = self._new_report()
        reservation = self.q._acquire_redis_slot(self.client)
        task = _task(report)
        task['_redis_reservation'] = reservation
        ExecutionService.transition_status(report.id, 'failed')

        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen') as popen:
            self.q._execute_reserved_task(task)

        popen.assert_not_called()
        self.assertEqual(int(self.client.get('exec:running')), 0)

    def test_popen_failure_releases_reservation(self):
        report = self._new_report()
        reservation = self.q._acquire_redis_slot(self.client)
        task = _task(report)
        task['_redis_reservation'] = reservation

        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen',
                   side_effect=RuntimeError('start failed')):
            self.q._execute_reserved_task(task)

        self.assertEqual(int(self.client.get('exec:running')), 0)
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')

    def test_status_race_releases_after_controlled_terminate(self):
        report = self._new_report()
        reservation = self.q._acquire_redis_slot(self.client)
        task = _task(report)
        task['_redis_reservation'] = reservation
        proc = _ControlledProcess()

        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen', return_value=proc), \
                patch.object(self.q, '_mark_claimed_run_pid',
                             side_effect=ValidationError('abort race')):
            self.q._execute_reserved_task(task)

        self.assertIsNotNone(proc.poll())
        self.assertEqual(int(self.client.get('exec:running')), 0)
        self.assertNotIn(report.id, self.q.running_tasks)

    def test_timeout_releases_reservation(self):
        report = self._new_report()
        proc = _ControlledProcess()
        self._start_with_controlled_process(report, proc)
        self.q.running_tasks[report.id]['started_at'] = timezone.now() - timedelta(minutes=31)

        self.q._monitor_once()

        report.refresh_from_db()
        self.assertEqual(report.status, 'timeout')
        self.assertEqual(int(self.client.get('exec:running')), 0)

    def test_abort_pop_holds_count_until_process_exit_and_releases_once(self):
        report = self._new_report()
        proc = _ControlledProcess()
        self._start_with_controlled_process(report, proc)
        reservation = self.q.running_tasks[report.id]['_redis_reservation']
        ExecutionService.transition_status(report.id, 'failed', aborted=True)

        self.q.running_tasks.pop(report.id, None)

        self.assertEqual(int(self.client.get('exec:running')), 1)
        proc.finish(0)
        self.q._monitor_once()
        self.assertEqual(int(self.client.get('exec:running')), 0)
        self.q._release_reservation(reservation)
        self.assertEqual(int(self.client.get('exec:running')), 0)

    def test_hot_lpush_failure_falls_back_and_memory_worker_finishes(self):
        report = self._new_report()
        proc = _ControlledProcess()
        with patch.object(self.q, 'ensure_started'), \
                patch.object(self.client, 'lpush', side_effect=ConnectionError('redis down')), \
                patch('apps.ui_auto.services.execution_queue.subprocess.Popen', return_value=proc):
            self.q.enqueue(report.id, self.case.id, HOST, token='test-token')
            self.assertEqual(report.status, 'queued')
            self.assertEqual(self.q.queue.qsize(), 1)
            self.assertFalse(self.q._use_redis())

            self.q._worker_once()

        report.refresh_from_db()
        self.assertEqual(report.status, 'running')
        ExecutionService.transition_status(report.id, 'success', total=1, passed=1)
        proc.finish(0)
        self.q._monitor_once()
        report.refresh_from_db()
        self.assertEqual(report.status, 'success')
        self.assertEqual(int(self.client.get('exec:running') or 0), 0)

    def test_worker_brpoplpush_failure_degrades_and_backs_off(self):
        with patch.object(self.client, 'brpoplpush', side_effect=ConnectionError('redis down')), \
                patch.object(self.q._stop_event, 'wait', return_value=False) as wait:
            self.q._worker_once()

        self.assertFalse(self.q._use_redis())
        wait.assert_called_once_with(1)

    def test_fifo_enqueue_and_consume_order(self):
        reports = []
        for index in range(3):
            case = UiTestCase.objects.create(
                project=self.project, name=f'FIFO Case {index}', created_by=self.user)
            reports.append(self._new_report(case))
        self.q.max_concurrent = 3
        with patch.object(self.q, 'ensure_started'):
            for report in reports:
                self.q.enqueue(report.id, report.case_id, HOST)

        started, procs = [], []

        def make_proc(cmd, **kwargs):
            started.append(int(cmd[cmd.index('--run-id') + 1]))
            proc = _ControlledProcess(pid=500 + len(procs))
            procs.append(proc)
            return proc

        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen', side_effect=make_proc):
            for _ in reports:
                self.q._worker_once()

        self.assertEqual(started, [report.id for report in reports])
        self.assertEqual(self.client.llen('exec:queue'), 0)
        self.assertEqual(self.client.llen('exec:processing'), 0)
        self.assertEqual(int(self.client.get('exec:running')), 3)
        for proc in procs:
            proc.finish(0)
        self.q._monitor_once()
        self.assertEqual(int(self.client.get('exec:running')), 0)

    def test_processing_recovery_restores_oldest_first(self):
        reports = []
        for index in range(4):
            case = UiTestCase.objects.create(
                project=self.project, name=f'Recovery Priority {index}', created_by=self.user)
            reports.append(self._new_report(case))
        with patch.object(self.q, 'ensure_started'):
            for report in reports[2:]:
                self.q.enqueue(report.id, report.case_id, HOST)
        # 模拟 A、B 已按顺序从右侧取出：processing 左侧为较新的 B。
        for report in reports[:2]:
            self.client.lpush('exec:processing', json.dumps(_task(report)))

        self.q._recover_processing_tasks()

        queued_ids = [json.loads(raw)['run_id']
                      for raw in self.client.lrange('exec:queue', 0, -1)]
        self.assertEqual(queued_ids, [reports[3].id, reports[2].id, reports[1].id, reports[0].id])
        self.assertEqual(self.client.llen('exec:processing'), 0)

        self.q.max_concurrent = 4
        started, procs = [], []

        def make_proc(cmd, **kwargs):
            started.append(int(cmd[cmd.index('--run-id') + 1]))
            proc = _ControlledProcess(pid=600 + len(procs))
            procs.append(proc)
            return proc

        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen', side_effect=make_proc):
            for _ in reports:
                self.q._worker_once()

        self.assertEqual(started, [report.id for report in reports])
        for proc in procs:
            proc.finish(0)
        self.q._monitor_once()
        self.assertEqual(int(self.client.get('exec:running')), 0)

    def test_worker_acquire_failure_preserves_task_in_memory(self):
        report = self._new_report()
        self._enqueue_redis(report)
        with patch.object(self.q, '_acquire_redis_slot', side_effect=ConnectionError('redis down')), \
                patch.object(self.q._stop_event, 'wait', return_value=False):
            self.q._worker_once()

        self.assertEqual(self.q.queue.qsize(), 1)
        self.assertFalse(self.q._use_redis())
        report.refresh_from_db()
        self.assertEqual(report.status, 'queued')

    def test_fresh_queue_instances_are_independent(self):
        q1, q2 = _fresh_queue(), _fresh_queue()
        marker = object()
        q1._execute_task = marker

        self.assertIsNot(q1, q2)
        self.assertIsNot(q1.queue, q2.queue)
        self.assertIsNot(q1.running_tasks, q2.running_tasks)
        self.assertIsNot(q1._pending_release_lock, q2._pending_release_lock)
        self.assertIs(q1._execute_task, marker)
        self.assertIsNot(q2._execute_task, marker)

    def test_reservation_diagnostics_ttl_and_reconcile(self):
        report = self._new_report()
        reservation = self.q._acquire_redis_slot(self.client, run_id=report.id)

        payload = json.loads(self.client.get(reservation))
        self.assertEqual(payload['run_id'], report.id)
        self.assertIsInstance(payload['pid'], int)
        self.assertIn('acquired_at', payload)
        self.assertGreater(self.client.ttl(reservation), 0)
        self.assertLessEqual(self.client.ttl(reservation), self.q._reservation_ttl())

        self.client.delete(reservation)  # 模拟 TTL 到期，旧 counter 仍在
        self.assertEqual(self.q._reconcile_redis_running(self.client), 0)
        self.assertEqual(int(self.client.get('exec:running')), 0)

    def test_acquire_response_lost_releases_created_reservation(self):
        report = self._new_report()
        pipelines = _FailFirstExecutePipelines(self.client)
        with patch.object(self.client, 'pipeline', side_effect=pipelines.pipeline), \
                patch.object(self.q, '_release_reservation',
                             wraps=self.q._release_reservation) as release:
            with self.assertRaises(ConnectionError):
                self.q._acquire_redis_slot(self.client, run_id=report.id)

        reservation = release.call_args.args[0]
        self.assertTrue(pipelines.failed)
        self.assertFalse(self.client.exists(reservation))
        self.assertEqual(int(self.client.get('exec:running')), 0)
        self.assertEqual(self.q._pending_releases, set())

    def test_watch_contention_retries_are_bounded(self):
        pipe = MagicMock()
        pipe.watch.side_effect = WatchError('contended')
        pipe.__enter__.return_value = pipe
        pipe.__exit__.return_value = False
        with patch.object(self.client, 'pipeline', return_value=pipe), \
                patch.object(self.q._stop_event, 'wait', return_value=False) as wait:
            with self.assertRaises(RuntimeError):
                self.q._acquire_redis_slot(self.client)

        # acquire 5 次 + acquire 异常后的 release 5 次，均退避且有界退出。
        self.assertEqual(pipe.watch.call_count, 10)
        self.assertEqual(wait.call_count, 10)
        self.assertEqual(len(self.q._pending_releases), 1)

    def test_memory_work_drains_before_redis_reactivation(self):
        case2 = UiTestCase.objects.create(
            project=self.project, name='Memory Case 2', created_by=self.user)
        case3 = UiTestCase.objects.create(
            project=self.project, name='Redis Case 3', created_by=self.user)
        first, second, third = (
            self._new_report(), self._new_report(case2), self._new_report(case3))
        self.q._redis_outage_until = time.monotonic() + 60
        with patch.object(self.q, 'ensure_started'):
            self.q.enqueue(first.id, self.case.id, HOST)
            self.q.enqueue(second.id, case2.id, HOST)

        proc1, proc2, proc3 = (_ControlledProcess(pid=301), _ControlledProcess(pid=302),
                               _ControlledProcess(pid=303))
        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen', return_value=proc1):
            self.q._worker_once()
        self.q._redis_outage_until = 0  # 模拟 Redis 恢复，但本地仍有一运行一排队

        with patch.object(self.client, 'brpoplpush') as brpoplpush, \
                patch.object(self.q._stop_event, 'wait', return_value=False):
            self.q._worker_once()
        brpoplpush.assert_not_called()

        proc1.finish(0)
        self.q._monitor_once()
        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen', return_value=proc2), \
                patch.object(self.client, 'brpoplpush') as brpoplpush:
            self.q._worker_once()
        brpoplpush.assert_not_called()
        second.refresh_from_db()
        self.assertEqual(second.status, 'running')

        proc2.finish(0)
        self.q._monitor_once()
        self._enqueue_redis(third)
        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen', return_value=proc3):
            self.q._worker_once()
        third.refresh_from_db()
        self.assertEqual(third.status, 'running')
        self.assertEqual(int(self.client.get('exec:running')), 1)
        proc3.finish(0)
        self.q._monitor_once()
        self.assertEqual(int(self.client.get('exec:running')), 0)

    def test_lpush_response_lost_cannot_duplicate_popen(self):
        report = self._new_report()
        other = _fresh_queue()
        original_lpush = self.client.lpush

        def lpush_then_lose_response(*args, **kwargs):
            original_lpush(*args, **kwargs)
            raise ConnectionError('LPUSH response lost')

        with patch.object(self.q, 'ensure_started'), \
                patch.object(self.client, 'lpush', side_effect=lpush_then_lose_response):
            self.q.enqueue(report.id, self.case.id, HOST)
        self.assertEqual(self.client.llen('exec:queue'), 1)
        self.assertEqual(self.q.queue.qsize(), 1)

        procs = []

        def make_proc(cmd, **kwargs):
            proc = _ControlledProcess(pid=400 + len(procs))
            procs.append(proc)
            return proc

        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen', side_effect=make_proc):
            other._worker_once()  # 消费服务端已写入的 Redis 副本
            self.q._worker_once()  # 内存副本必须被 DB 认领状态拦截
        self.assertEqual(len(procs), 1)
        self.assertEqual(int(self.client.get('exec:running')), 1)

        procs[0].finish(0)
        other._monitor_once()
        self.assertEqual(int(self.client.get('exec:running')), 0)

    def test_brpoplpush_response_lost_recovers_from_db(self):
        report = self._new_report()
        self._enqueue_redis(report)
        original_brpoplpush = self.client.brpoplpush

        def brpoplpush_then_lose_response(*args, **kwargs):
            original_brpoplpush(*args, **kwargs)
            raise ConnectionError('BRPOPLPUSH response lost')

        with patch.object(self.client, 'brpoplpush', side_effect=brpoplpush_then_lose_response), \
                patch.object(self.q._stop_event, 'wait', return_value=False):
            self.q._worker_once()
        self.assertEqual(self.client.llen('exec:queue'), 0)
        self.assertEqual(self.client.llen('exec:processing'), 1)
        self.assertEqual(self.q.queue.qsize(), 0)
        report.refresh_from_db()
        self.assertEqual(report.status, 'queued')

        self.q._redis_outage_until = 0
        self.q._recover_processing_tasks()
        self.assertEqual(self.client.llen('exec:queue'), 1)
        self.assertEqual(self.client.llen('exec:processing'), 0)

        proc = _ControlledProcess()
        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen', return_value=proc):
            self.q._worker_once()
        report.refresh_from_db()
        self.assertEqual(report.status, 'running')
        proc.finish(0)
        self.q._monitor_once()
        self.assertEqual(int(self.client.get('exec:running')), 0)

    def test_poll_unknown_defers_release_without_wait_or_thread(self):
        report = self._new_report()
        proc = _ControlledProcess()
        self._start_with_controlled_process(report, proc)

        with patch.object(proc, 'poll', side_effect=RuntimeError('status unknown')), \
                patch('apps.ui_auto.services.execution_queue.threading.Thread.start') as thread_start:
            self.q.running_tasks.pop(report.id, None)
            self.q._monitor_once()
            self.assertEqual(int(self.client.get('exec:running')), 1)
            thread_start.assert_not_called()

        with patch.object(proc, 'wait', side_effect=AssertionError('wait forbidden')) as wait:
            self.q._monitor_once()
            self.assertEqual(int(self.client.get('exec:running')), 1)
            proc.finish(0)
            self.q._monitor_once()
            wait.assert_not_called()
        self.assertEqual(int(self.client.get('exec:running')), 0)

    def test_two_instances_never_exceed_one_running_process(self):
        q1, q2 = self.q, _fresh_queue()
        self.assertIsNot(q1, q2)
        case2 = UiTestCase.objects.create(
            project=self.project, name='Login Test 2', created_by=self.user)
        reports = [self._new_report(), self._new_report(case2)]
        for report in reports:
            self._enqueue_redis(report)

        procs = []
        proc_lock = threading.Lock()

        def make_proc(cmd, **kwargs):
            with proc_lock:
                proc = _ControlledProcess(pid=20000 + len(procs))
                procs.append(proc)
                return proc

        sync = _SynchronizedPipelines(self.client)
        errors = []

        def run_worker(q):
            try:
                q._worker_once()
            except Exception as exc:
                errors.append(exc)

        with patch.object(self.client, 'pipeline', side_effect=sync.pipeline), \
                patch('apps.ui_auto.services.execution_queue.subprocess.Popen', side_effect=make_proc):
            threads = [threading.Thread(target=run_worker, args=(q,)) for q in (q1, q2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)

        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertEqual(len(procs), 1)
        self.assertEqual(int(self.client.get('exec:running')), 1)
        self.assertEqual(self.client.llen('exec:queue'), 1)
        self.assertEqual(sum(len(q.running_tasks) for q in (q1, q2)), 1)

        active_q = q1 if q1.running_tasks else q2
        waiting_q = q2 if active_q is q1 else q1
        procs[0].finish(0)
        active_q._monitor_once()
        self.assertEqual(int(self.client.get('exec:running')), 0)

        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen', side_effect=make_proc):
            waiting_q._worker_once()
        self.assertEqual(len(procs), 2)
        self.assertEqual(int(self.client.get('exec:running')), 1)
        procs[1].finish(0)
        waiting_q._monitor_once()
        self.assertEqual(int(self.client.get('exec:running')), 0)
        self.assertEqual(self.client.llen('exec:queue'), 0)
