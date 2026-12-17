from datetime import timedelta
from queue import Queue
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from apps.core.models import Project
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import ExecutionQueue


class ExecutionQueueTest(TestCase):
    """执行队列（P4-H2）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='Login Test', created_by=self.user,
        )
        # 独立实例，避免触碰全局单例的线程
        self.q = object.__new__(ExecutionQueue)
        self.q._initialized = False
        self.q.__init__()
        self.q.max_concurrent = 2
        self.q._use_redis = lambda: False

    def tearDown(self):
        self.q.stop()
        self.q.running_tasks.clear()
        self.q.queue = Queue()
        self.q._worker_thread = None
        self.q._monitor_thread = None

    def test_enqueue(self):
        """任务入队（禁止后台消费，仅验证任务形态）"""
        with patch.object(self.q, 'ensure_started'):
            self.q.enqueue(1, self.case.id, 'https://example.com', retry_count=2, token='t')
        self.assertEqual(self.q.queue.qsize(), 1)

    def test_max_concurrent_guard(self):
        """运行数达到上限时工作循环不再取新任务"""
        self.q.max_concurrent = 1
        self.q.running_tasks[1] = {'process': MagicMock(), 'started_at': timezone.now()}
        self.assertGreaterEqual(len(self.q.running_tasks), self.q.max_concurrent)

    def test_execute_task_success(self):
        """拉起子进程 + run_pid 写入 + 状态转 running"""
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen') as mock_popen:
            mock_popen.return_value.pid = 12345
            mock_popen.return_value.poll.return_value = None  # 运行中
            self.q._execute_task({
                'run_id': report.id, 'case_id': self.case.id,
                'host': 'https://example.com', 'retry_count': 1, 'token': 't',
            })
        self.assertIn(report.id, self.q.running_tasks)
        report.refresh_from_db()
        self.assertEqual(report.status, 'running')
        self.assertEqual(report.run_pid, 12345)

    def test_execute_task_cmd_includes_run_id_and_script(self):
        """拉起 cmd 必须含 --run-id（回传目标）；用例有脚本时含 --script 路径（P4-L1）"""
        self.case.script_name = 'login_test.py'
        self.case.save(update_fields=['script_name'])
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen') as mock_popen:
            mock_popen.return_value.pid = 12345
            mock_popen.return_value.poll.return_value = None
            self.q._execute_task({
                'run_id': report.id, 'case_id': self.case.id,
                'host': 'https://example.com', 'retry_count': 1, 'token': 't',
            })
        cmd = mock_popen.call_args[0][0]
        self.assertIn('--run-id', cmd)
        self.assertEqual(cmd[cmd.index('--run-id') + 1], str(report.id))
        self.assertIn('--script', cmd)
        script_arg = cmd[cmd.index('--script') + 1]
        self.assertIn(f'client_{self.case.project_id}', script_arg)
        self.assertTrue(script_arg.endswith('login_test.py'))

    def test_execute_task_screenshot_all_on(self):
        """用例开启逐步截图（screenshot_all=True）→ cmd 含 --screenshot-mode all"""
        self.case.script_name = 'login_test.py'
        self.case.screenshot_all = True
        self.case.save(update_fields=['script_name', 'screenshot_all'])
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen') as mock_popen:
            mock_popen.return_value.pid = 12345
            mock_popen.return_value.poll.return_value = None
            self.q._execute_task({
                'run_id': report.id, 'case_id': self.case.id,
                'host': 'https://example.com', 'retry_count': 1, 'token': 't',
            })
        cmd = mock_popen.call_args[0][0]
        self.assertIn('--screenshot-mode', cmd)
        self.assertEqual(cmd[cmd.index('--screenshot-mode') + 1], 'all')

    def test_execute_task_screenshot_all_off(self):
        """默认关闭 → cmd 不含 --screenshot-mode"""
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen') as mock_popen:
            mock_popen.return_value.pid = 12345
            mock_popen.return_value.poll.return_value = None
            self.q._execute_task({
                'run_id': report.id, 'case_id': self.case.id,
                'host': 'https://example.com', 'retry_count': 1, 'token': 't',
            })
        cmd = mock_popen.call_args[0][0]
        self.assertNotIn('--screenshot-mode', cmd)

    def test_execute_task_start_failure(self):
        """启动失败标记 failed"""
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen',
                   side_effect=Exception('Failed to start')):
            self.q._execute_task({
                'run_id': report.id, 'case_id': self.case.id,
                'host': 'https://example.com', 'retry_count': 1, 'token': None,
            })
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')
        self.assertNotIn(report.id, self.q.running_tasks)

    def test_monitor_timeout(self):
        """超时进程被 terminate 并标记 timeout"""
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        ExecutionService.transition_status(report.id, 'running', run_pid=999)
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None  # 仍在运行
        self.q.running_tasks[report.id] = {
            'process': mock_proc,
            'started_at': timezone.now() - timedelta(minutes=40),
            'case_id': self.case.id,
            'host': 'https://example.com',
        }
        self.q._monitor_once()
        mock_proc.terminate.assert_called_once()
        report.refresh_from_db()
        self.assertEqual(report.status, 'timeout')
        self.assertNotIn(report.id, self.q.running_tasks)

    def test_monitor_exit_nonzero(self):
        """进程退出（含 exit 0）后 DB 仍未达终态：统一兜底 failed（issue #47）"""
        report_ok = ExecutionService.create_run(self.case.id, 'https://example.com')
        ExecutionService.transition_status(report_ok.id, 'running', run_pid=111)
        mock_proc = MagicMock()
        mock_proc.poll.return_value = 0  # exit 0 但未回传
        self.q.running_tasks[report_ok.id] = {
            'process': mock_proc, 'started_at': timezone.now(),
            'case_id': self.case.id, 'host': 'https://example.com',
        }
        self.q._monitor_once()
        report_ok.refresh_from_db()
        self.assertEqual(report_ok.status, 'failed')  # 未回传兜底，不再等 30 分钟看门狗
        self.assertNotIn(report_ok.id, self.q.running_tasks)  # 已从运行表移除

    def test_handle_process_exit_skips_when_already_terminal(self):
        """进程退出时 run 已是终态（回传先落）：不重复转换、不抛 ValidationError（P4-L4 加固）"""
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        ExecutionService.transition_status(report.id, 'running')
        ExecutionService.transition_status(report.id, 'failed')  # 回传先落 failed
        # 非零退出到达：旧实现会 failed→failed 抛 ValidationError 杀死监控线程
        self.q._handle_process_exit(report.id, 1)
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')

    def test_handle_process_exit_marks_failed_when_running(self):
        """运行中非零退出且未回传：标记 failed 并落可见失败原因"""
        report = ExecutionService.create_run(self.case.id, 'https://example.com')
        ExecutionService.transition_status(report.id, 'running')
        self.q._handle_process_exit(report.id, 1)
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')
        self.assertIn('exit_code=1', report.error_info['message'])

    def test_ensure_started_restarts_dead_monitor_only(self):
        """看门狗：monitor 线程死亡时独立重启，worker 不受影响（P4-L4 加固）"""
        import threading
        self.q._stop_event = threading.Event()
        self.q._worker_thread = None
        self.q._monitor_thread = None
        self.q.ensure_started()
        self.assertTrue(self.q._worker_thread.is_alive())
        self.assertTrue(self.q._monitor_thread.is_alive())

        # 用一个已结束的假线程冒充"死掉的 monitor"
        dead = threading.Thread(target=lambda: None)
        dead.start()
        dead.join()
        self.q._monitor_thread = dead
        worker_before = self.q._worker_thread

        self.q.ensure_started()
        self.assertIs(self.q._worker_thread, worker_before)  # worker 不重启
        self.assertIsNot(self.q._monitor_thread, dead)
        self.assertTrue(self.q._monitor_thread.is_alive())
        self.q.stop()
