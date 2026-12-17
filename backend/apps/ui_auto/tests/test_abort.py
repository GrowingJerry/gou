"""#50 执行中断/取消：queued 中止置 failed + Token 吊销 + worker 跳过不执行；
running 中止强杀进程树（SIGTERM → SIGKILL）+ running_tasks 摘除；终态 409；
非成员 403；run_pid 缺失/进程已不在兜底仍置 failed。

worker 线程与编排测试同口径（test_run_orchestration_async.py）：同步驱动循环体，
不起真线程，规避 TestCase 事务内数据的跨连接可见性问题。
"""
import threading
from queue import Empty, Queue
from unittest.mock import MagicMock, patch

import psutil
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import ApiToken, PlatformAccount, Project
from apps.core.token_service import generate_token, verify_token
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import ExecutionQueue, executor

HOST = 'https://example.com'


class AbortRunApiTest(TestCase):
    """POST /api/v1/ui/reports/<run_id>/abort/ 端点行为。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='C1', created_by=self.user)
        self.client.force_authenticate(user=self.user)
        self.addCleanup(executor.running_tasks.clear)

    def _url(self, run_id):
        return f'/api/v1/ui/reports/{run_id}/abort/'

    def _make_queued(self, with_token=True):
        report = ExecutionService.create_run(self.case.id, HOST, created_by=self.user)
        raw = None
        if with_token:
            raw = generate_token(self.project.id, subsystem='ui',
                                 deactivate_existing=False, run_id=report.id)
        return report, raw

    def _make_running(self, run_pid=12345):
        report, raw = self._make_queued()
        ExecutionService.transition_status(report.id, 'running', run_pid=run_pid)
        return report, raw

    def test_abort_queued_sets_failed_and_revokes_token(self):
        """queued 中止：200 + 状态机置 failed（finished_at 落库）+ run 绑定 Token 吊销"""
        report, raw = self._make_queued()
        res = self.client.post(self._url(report.id))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['data']['status'], 'failed')
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')
        self.assertIsNotNone(report.finished_at)
        self.assertIsNone(verify_token(raw))
        self.assertFalse(ApiToken.objects.get(run_id=report.id).is_active)

    @patch('apps.ui_auto.views.psutil')
    def test_abort_running_kills_process_tree(self, mock_psutil):
        """running 中止：优先用 running_tasks 的 Popen 句柄定位（poll()=None 仍在跑）
        → psutil 进程树 SIGTERM（children recursive + 父进程），3s 内全退 → 不补 SIGKILL；
        running_tasks 摘除；状态收口 failed + Token 吊销 + aborted 标记落库"""
        report, raw = self._make_running(run_pid=12345)
        proc, child = MagicMock(), MagicMock()
        proc.pid = 12345
        proc.poll.return_value = None  # 仍在运行（句柄有效）
        proc.children.return_value = [child]
        mock_psutil.Process.return_value = proc
        mock_psutil.wait_procs.return_value = ([], [])  # 全部在 3s 内退出
        executor.running_tasks[report.id] = {
            'process': proc, 'started_at': timezone.now(), 'case_id': self.case.id,
        }

        res = self.client.post(self._url(report.id))

        self.assertEqual(res.status_code, 200)
        mock_psutil.Process.assert_called_once_with(12345)
        proc.children.assert_called_once_with(recursive=True)
        child.terminate.assert_called_once()
        proc.terminate.assert_called_once()
        mock_psutil.wait_procs.assert_called_once()
        proc.kill.assert_not_called()
        child.kill.assert_not_called()
        self.assertNotIn(report.id, executor.running_tasks)
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')
        self.assertTrue(report.aborted)  # 审核 P7：用户终止标记落库
        self.assertIsNone(verify_token(raw))

    @patch('apps.ui_auto.views.psutil')
    def test_abort_running_escalates_to_kill(self, mock_psutil):
        """SIGTERM 后仍有存活 → 存活进程补 SIGKILL，报告仍收口 failed"""
        report, _ = self._make_running(run_pid=12345)
        proc, child = MagicMock(), MagicMock()
        proc.pid = 12345
        proc.poll.return_value = None
        proc.children.return_value = [child]
        mock_psutil.Process.return_value = proc
        mock_psutil.wait_procs.return_value = ([], [child, proc])  # 均未退
        executor.running_tasks[report.id] = {
            'process': proc, 'started_at': timezone.now(), 'case_id': self.case.id,
        }

        res = self.client.post(self._url(report.id))

        self.assertEqual(res.status_code, 200)
        child.kill.assert_called_once()
        proc.kill.assert_called_once()
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')

    @patch('apps.ui_auto.views.psutil')
    def test_abort_running_without_run_pid_falls_back(self, mock_psutil):
        """running 但 run_pid 缺失（重启收割前窗口等）：跳过强杀，兜底仍置 failed"""
        report = ExecutionService.create_run(self.case.id, HOST, created_by=self.user)
        ExecutionService.transition_status(report.id, 'running')  # 不写 run_pid

        res = self.client.post(self._url(report.id))

        self.assertEqual(res.status_code, 200)
        mock_psutil.Process.assert_not_called()
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')

    @patch('apps.ui_auto.views.psutil')
    def test_abort_running_process_already_gone(self, mock_psutil):
        """run_pid 有值但进程已不在：NoSuchProcess 吞掉，兜底仍置 failed（不抛 500）"""
        report, _ = self._make_running(run_pid=12345)
        mock_psutil.Process.side_effect = psutil.NoSuchProcess(12345)

        res = self.client.post(self._url(report.id))

        self.assertEqual(res.status_code, 200)
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')

    @patch('apps.ui_auto.views.psutil')
    def test_abort_running_terminate_raises_still_failed(self, mock_psutil):
        """进程树杀不死（terminate 抛异常）：异常吞掉，兜底仍置 failed（不抛 500）"""
        report, _ = self._make_running(run_pid=12345)
        proc = MagicMock()
        proc.children.return_value = []
        proc.terminate.side_effect = psutil.AccessDenied(12345)
        # 无 running_tasks 句柄 → 走 run_pid 兜底校验路径；create_time 置当前时间放行
        proc.create_time.return_value = timezone.now().timestamp()
        mock_psutil.Process.return_value = proc
        mock_psutil.wait_procs.return_value = ([], [proc])
        proc.kill.side_effect = psutil.AccessDenied(12345)

        res = self.client.post(self._url(report.id))

        self.assertEqual(res.status_code, 200)
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')

    def test_abort_terminal_returns_409(self):
        """已终态（success/failed/timeout/blocked）→ 409「已结束，无需终止」"""
        report, _ = self._make_queued()
        ExecutionService.transition_status(report.id, 'running', run_pid=1)
        ExecutionService.transition_status(report.id, 'success')
        res = self.client.post(self._url(report.id))
        self.assertEqual(res.status_code, 409)
        self.assertIn('已结束', res.data['message'])
        report.refresh_from_db()
        self.assertEqual(report.status, 'success')  # 不被翻动

    def test_abort_nonexistent_run_returns_404(self):
        res = self.client.post(self._url(99999))
        self.assertEqual(res.status_code, 404)

    def test_abort_non_member_forbidden(self):
        """非项目成员（非 staff）→ 403"""
        outsider = User.objects.create_user(username='outsider', password='12345')
        self.client.force_authenticate(user=outsider)
        report, _ = self._make_queued()
        res = self.client.post(self._url(report.id))
        self.assertEqual(res.status_code, 403)
        report.refresh_from_db()
        self.assertEqual(report.status, 'queued')  # 未被翻动

    def test_legacy_staff_does_not_get_global_abort_access(self):
        staff = User.objects.create_user(username='admin', password='12345', is_staff=True)
        self.client.force_authenticate(user=staff)
        report, _ = self._make_queued()
        res = self.client.post(self._url(report.id))
        self.assertEqual(res.status_code, 403)
        report.refresh_from_db()
        self.assertEqual(report.status, 'queued')

    def test_supervisor_can_abort_across_projects(self):
        supervisor = User.objects.create_user(username='abort-supervisor', password='12345')
        PlatformAccount.objects.create(user=supervisor, role=PlatformAccount.Role.SUPERVISOR)
        self.client.force_authenticate(user=supervisor)
        report, _ = self._make_queued()
        res = self.client.post(self._url(report.id))
        self.assertEqual(res.status_code, 200)
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')


class AbortedTaskWorkerSkipTest(TestCase):
    """已中止（非 queued）的任务留在内存队列时：worker 出队状态校验跳过，不拉起子进程。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='C1', created_by=self.user)
        self.client.force_authenticate(user=self.user)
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

    def _drive_worker(self, task):
        """同步驱动 worker：第一次 get 交出任务，随后置停止位退出循环（不起线程）。"""
        delivered = []

        def fake_get(timeout=None):
            if not delivered:
                delivered.append(task)
                return task
            self.q._stop_event.set()
            raise Empty

        with patch.object(self.q.queue, 'get', side_effect=fake_get):
            self.q._worker_loop()

    def _task(self, report):
        return {'run_id': report.id, 'case_id': self.case.id, 'host': HOST,
                'retry_count': 1, 'token': 't'}

    def test_aborted_queued_task_skipped_by_worker(self):
        """queued 中止后任务仍在队列：worker 取到时状态非 queued → 跳过，_execute_task 未调"""
        report = ExecutionService.create_run(self.case.id, HOST, created_by=self.user)
        res = self.client.post(f'/api/v1/ui/reports/{report.id}/abort/')
        self.assertEqual(res.status_code, 200)

        with patch.object(ExecutionQueue, '_execute_task') as mock_execute:
            self._drive_worker(self._task(report))
        mock_execute.assert_not_called()

    def test_alive_queued_task_still_executed(self):
        """对照组：未中止的 queued 任务 worker 正常拉起（防中止逻辑误伤正常派发）"""
        report = ExecutionService.create_run(self.case.id, HOST, created_by=self.user)
        task = self._task(report)
        with patch.object(ExecutionQueue, '_execute_task') as mock_execute:
            self._drive_worker(task)
        mock_execute.assert_called_once_with(task)


class AbortReviewFixesTest(TestCase):
    """W1 审核修订：P1 终态不可变 / P2 PID 复用防护 / P5 派发窗口 / P6 编排链尾 / P7 监控豁免。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='C1', created_by=self.user)
        self.client.force_authenticate(user=self.user)
        self.addCleanup(executor.running_tasks.clear)

    def test_p1_report_result_never_overrides_terminal(self):
        """P1：abort 后迟到的 report_result 回传——状态不被覆盖回 success。
        （run 绑定 token 在终态已吊销，HTTP 层已 401；此处直调视图验证数据层守卫）"""
        from rest_framework.test import APIRequestFactory
        from apps.ui_auto import client_api
        report = ExecutionService.create_run(self.case.id, HOST, created_by=self.user)
        ExecutionService.transition_status(report.id, 'running', run_pid=1)
        # 用户中止
        res = self.client.post(f'/api/v1/ui/reports/{report.id}/abort/')
        self.assertEqual(res.status_code, 200)
        # 迟到回传（直调视图，等价「abort 前已认证的在途请求落地」）
        req = APIRequestFactory().post('/x', {'total': 1, 'passed': 1, 'failed': 0},
                                       format='json')
        req.auth_project = self.project
        res2 = client_api.report_result(req, report.id)
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')  # 不复活为 success
        self.assertIn('终态', res2.data['message'])

    @patch('apps.ui_auto.views.psutil')
    def test_p2_stale_pid_reuse_refused(self, mock_psutil):
        """P2：无 Popen 句柄且目标进程创建时间早于 run 启动（PID 复用）→ 拒绝强杀，
        仍置 failed 兜底"""
        report = ExecutionService.create_run(self.case.id, HOST, created_by=self.user)
        ExecutionService.transition_status(report.id, 'running', run_pid=99999)
        proc = MagicMock()
        # 进程创建于 run 启动前一小时 → 明显是 PID 复用的别人进程
        proc.create_time.return_value = timezone.now().timestamp() - 3600
        mock_psutil.Process.return_value = proc

        res = self.client.post(f'/api/v1/ui/reports/{report.id}/abort/')
        self.assertEqual(res.status_code, 200)
        proc.children.assert_not_called()  # 未触碰进程树
        proc.terminate.assert_not_called()
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')

    @patch('apps.ui_auto.services.execution_queue.subprocess.Popen')
    def test_p5_dispatch_recheck_skips_aborted(self, mock_popen):
        """P5：出队校验后、拉起前的窗口内被 abort → _execute_task 复检非 queued 不拉起"""
        q = object.__new__(ExecutionQueue)
        q._initialized = False
        q.__init__()
        q.max_concurrent = 2
        report = ExecutionService.create_run(self.case.id, HOST, created_by=self.user)
        # 模拟 abort 先落地（状态已 failed）
        ExecutionService.transition_status(report.id, 'failed')
        q._execute_task({'run_id': report.id, 'case_id': self.case.id, 'host': HOST,
                         'retry_count': 1, 'token': 't'})
        mock_popen.assert_not_called()

    def test_p6_orchestration_tail_no_token_when_aborted(self):
        """P6：编排链尾主报告已终态（abort）→ 不铸 Token 不入队"""
        from apps.ui_auto.services.execution_queue import executor as global_executor
        main = ExecutionService.create_run(self.case.id, HOST, created_by=self.user)
        # 主报告直接被终止（编排线程尾的竞态场景）
        ExecutionService.transition_status(main.id, 'failed')
        with patch.object(global_executor, 'enqueue') as mock_enqueue, \
             patch('apps.core.token_service.generate_token') as mock_token:  # 函数内局部 import，打源模块
            global_executor._run_orchestration(main.id, self.case.id, HOST,
                                               user_id=self.user.id)
        mock_token.assert_not_called()
        mock_enqueue.assert_not_called()

    def test_p7_monitor_skips_aborted(self):
        """P7：监控调度 run 被用户中止 → 告警状态机不推进（连续失败计数不涨）"""
        from apps.ui_auto.models import ProjectConfig
        from apps.ui_auto.services.email_notifier import handle_run_finished
        config = ProjectConfig.objects.get(project=self.project)
        config.monitor_enabled = True
        config.monitor_host = HOST
        config.save(update_fields=['monitor_enabled', 'monitor_host'])
        self.case.join_monitor = True
        self.case.save(update_fields=['join_monitor'])
        report = ExecutionService.create_run(self.case.id, HOST, created_by=self.user,
                                             trigger_type='scheduler')
        ExecutionService.transition_status(report.id, 'running', run_pid=1)
        res = self.client.post(f'/api/v1/ui/reports/{report.id}/abort/')
        self.assertEqual(res.status_code, 200)
        report.refresh_from_db()
        self.assertTrue(report.aborted)
        handle_run_finished(report.id)  # 钩子手动驱动（on_commit 在测试事务里不触发）
        self.case.refresh_from_db()
        self.assertEqual(self.case.consecutive_failures, 0)  # 不计入连续失败
