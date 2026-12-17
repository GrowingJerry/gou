"""US-ENV-02 回放视口执行侧测试。

契约：TestCase.viewport（JSONField null=True）={'width': int, 'height': int}；
NULL → 客户端默认 1920x1080（存量零回归）。
传递链：enqueue 参数 → 任务 dict → CLI --viewport 1280x720 → tools.py create_page。

覆盖：enqueue 任务 dict 携带 viewport；_execute_task cmd 含/不含 --viewport
（含非法值跳过回退）；run_case/run_batch API 级透传（mock executor）；编排路径透传。
"""
import threading
from queue import Queue
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import ExecutionQueue, executor

HOST = 'https://example.com'
VIEWPORT = {'width': 1280, 'height': 720}
_MISSING = object()  # 任务 dict 无 viewport 键（旧形态任务）哨兵


def _make_queue():
    """独立实例（不触碰全局单例），ensure_started 打桩防 worker 线程消费队列。"""
    q = object.__new__(ExecutionQueue)
    q._initialized = False
    q.__init__()
    q.max_concurrent = 2
    q._startup_repaired = True
    q._use_redis = lambda: False  # task dict 断言固定走内存队列，不受本机 Redis 影响
    q.ensure_started = lambda: None
    return q


class Env02EnqueueTaskDictTest(TestCase):
    """enqueue 任务 dict 携带 viewport（任务下发参数形态，R-1）。"""

    def setUp(self):
        self.q = _make_queue()

    def test_enqueue_task_dict_with_viewport(self):
        self.q.enqueue(1, 2, HOST, retry_count=1, token='t', viewport=VIEWPORT)
        self.assertEqual(self.q.queue.get_nowait()['viewport'], VIEWPORT)

    def test_enqueue_task_dict_default_none(self):
        """零回归：缺省 viewport=None 入队（客户端回退 1920x1080）"""
        self.q.enqueue(1, 2, HOST, retry_count=1, token='t')
        self.assertIsNone(self.q.queue.get_nowait()['viewport'])


class Env02CmdBuildTest(TestCase):
    """_execute_task cmd 构建：viewport 非空 → --viewport WxH；缺失/非法 → 不带不阻断。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.q = _make_queue()

    def _run_task(self, viewport=_MISSING):
        # 每调用独立用例：前次 _execute_task 已把 run 推进 running，同用例再建会 409
        case = UiTestCase.objects.create(
            project=self.project, name='C', created_by=self.user)
        report = ExecutionService.create_run(case.id, HOST)
        task = {'run_id': report.id, 'case_id': case.id, 'host': HOST,
                'retry_count': 1, 'token': 't'}
        if viewport is not _MISSING:
            task['viewport'] = viewport
        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen') as mock_popen:
            mock_popen.return_value.pid = 12345
            mock_popen.return_value.poll.return_value = None
            self.q._execute_task(task)
        return mock_popen.call_args[0][0]

    def test_cmd_contains_viewport(self):
        cmd = self._run_task(VIEWPORT)
        self.assertIn('--viewport', cmd)
        self.assertEqual(cmd[cmd.index('--viewport') + 1], '1280x720')

    def test_cmd_viewport_int_coercion(self):
        """宽/高强转 int（JSON 反序列化浮点/字符串形态容错）"""
        cmd = self._run_task({'width': '1280', 'height': 720.0})
        self.assertEqual(cmd[cmd.index('--viewport') + 1], '1280x720')

    def test_cmd_without_viewport_none(self):
        """零回归：viewport=None → cmd 不带该参（执行端现状）"""
        self.assertNotIn('--viewport', self._run_task(None))

    def test_cmd_without_viewport_key_missing(self):
        """零回归：任务 dict 无 viewport 键（旧形态任务）→ cmd 不带该参"""
        self.assertNotIn('--viewport', self._run_task())

    def test_cmd_invalid_viewport_skipped(self):
        """宽/高强转失败 → 跳过不带，不阻断执行（story 边界 4）"""
        self.assertNotIn('--viewport', self._run_task({'width': 'abc', 'height': 720}))
        self.assertNotIn('--viewport', self._run_task({'width': 1280}))  # 缺键
        self.assertNotIn('--viewport', self._run_task('1280x720'))  # 非 dict


class Env02RunCaseAPITest(TestCase):
    """run_case：enqueue 透传 case.viewport（mock executor 断言任务参数）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.client.force_authenticate(user=self.user)

    def _post(self, case):
        return self.client.post(f'/api/v1/ui/cases/{case.id}/run/',
                                {'host': HOST}, format='json')

    @patch.object(executor, 'enqueue')
    def test_run_case_viewport_passed(self, mock_enqueue):
        case = UiTestCase.objects.create(
            project=self.project, name='C', created_by=self.user, viewport=VIEWPORT)
        response = self._post(case)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(mock_enqueue.call_args.kwargs['viewport'], VIEWPORT)

    @patch.object(executor, 'enqueue')
    def test_run_case_viewport_null_passed_as_none(self, mock_enqueue):
        """零回归：viewport NULL → enqueue 收到 None（客户端回退 1920x1080）"""
        case = UiTestCase.objects.create(
            project=self.project, name='C', created_by=self.user)
        response = self._post(case)
        self.assertEqual(response.status_code, 202)
        self.assertIsNone(mock_enqueue.call_args.kwargs['viewport'])


class Env02RunBatchAPITest(TestCase):
    """run_batch：每个并发用例 enqueue 透传 case.viewport。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.client.force_authenticate(user=self.user)

    def _post(self):
        return self.client.post(f'/api/v1/ui/projects/{self.project.id}/run-batch/',
                                {'host': HOST}, format='json')

    @patch.object(executor, 'enqueue')
    def test_run_batch_viewport_passed(self, mock_enqueue):
        UiTestCase.objects.create(
            project=self.project, name='C', join_concurrency=True,
            created_by=self.user, viewport=VIEWPORT)
        response = self._post()
        self.assertEqual(response.status_code, 202)
        mock_enqueue.assert_called_once()
        self.assertEqual(mock_enqueue.call_args.kwargs['viewport'], VIEWPORT)

    @patch.object(executor, 'enqueue')
    def test_run_batch_viewport_null_passed_as_none(self, mock_enqueue):
        """零回归：viewport NULL → enqueue 收到 None"""
        UiTestCase.objects.create(
            project=self.project, name='C', join_concurrency=True,
            created_by=self.user)
        response = self._post()
        self.assertEqual(response.status_code, 202)
        mock_enqueue.assert_called_once()
        self.assertIsNone(mock_enqueue.call_args.kwargs['viewport'])


class Env02OrchestrationTest(TestCase):
    """编排路径：前置全过后主用例入队同样携带 case.viewport。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)

    @patch.object(executor, 'enqueue')
    def test_orchestration_enqueue_viewport_passed(self, mock_enqueue):
        case = UiTestCase.objects.create(
            project=self.project, name='本用例', created_by=self.user, viewport=VIEWPORT)
        report = ExecutionService.create_run(case.id, HOST, created_by=self.user)
        executor._run_orchestration(report.id, case.id, HOST, user_id=self.user.id)
        mock_enqueue.assert_called_once()
        self.assertEqual(mock_enqueue.call_args.kwargs['viewport'], VIEWPORT)

    @patch.object(executor, 'enqueue')
    def test_orchestration_enqueue_viewport_null_as_none(self, mock_enqueue):
        """零回归：viewport NULL → 编排入队收到 None"""
        case = UiTestCase.objects.create(
            project=self.project, name='本用例', created_by=self.user)
        report = ExecutionService.create_run(case.id, HOST, created_by=self.user)
        executor._run_orchestration(report.id, case.id, HOST, user_id=self.user.id)
        mock_enqueue.assert_called_once()
        self.assertIsNone(mock_enqueue.call_args.kwargs['viewport'])


class Env02CaseSerializerViewportTest(TestCase):
    """用例创建/编辑序列化层接受 viewport（审核实证发现的丢失点）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_create_case_with_viewport_persisted(self):
        response = self.client.post(f'/api/v1/ui/projects/{self.project.id}/cases/', {
            'name': 'C', 'viewport': {'width': 800, 'height': 600},
        }, format='json')
        self.assertEqual(response.status_code, 201)
        case = UiTestCase.objects.get(id=response.data['data']['id'])
        self.assertEqual(case.viewport, {'width': 800, 'height': 600})

    def test_create_case_invalid_viewport_400(self):
        for bad in ({'width': 100, 'height': 600}, {'width': 800}, 'abc',
                    {'width': 'abc', 'height': 600}, {'width': 1280.5, 'height': 720}):
            response = self.client.post(f'/api/v1/ui/projects/{self.project.id}/cases/', {
                'name': 'C', 'viewport': bad,
            }, format='json')
            self.assertEqual(response.status_code, 400, f'应拒收: {bad}')

    def test_create_case_viewport_wxh_string_accepted(self):
        """口径归一（审核微项）：'WxH' 字符串与对象同效（与创建会话一致）"""
        response = self.client.post(f'/api/v1/ui/projects/{self.project.id}/cases/', {
            'name': 'C', 'viewport': '1280x720',
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(UiTestCase.objects.get(id=response.data['data']['id']).viewport,
                         {'width': 1280, 'height': 720})

    def test_case_viewport_null_default(self):
        """零回归：不带 viewport 创建 → NULL（执行端回退 1920x1080）"""
        response = self.client.post(f'/api/v1/ui/projects/{self.project.id}/cases/', {
            'name': 'C',
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(UiTestCase.objects.get(id=response.data['data']['id']).viewport)


class Env02SchedulerViewportTest(TestCase):
    """监控调度入队同口径携带 case.viewport（实测缺口回归）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)

    def test_scheduler_enqueue_carries_viewport(self):
        from apps.ui_auto.models import ProjectConfig
        from apps.ui_auto.scheduler import monitor_task
        config = ProjectConfig.objects.get(project=self.project)
        config.monitor_enabled = True
        config.monitor_host = HOST
        config.save(update_fields=['monitor_enabled', 'monitor_host'])
        UiTestCase.objects.create(project=self.project, name='监控用例', join_monitor=True,
                                  viewport=VIEWPORT, created_by=self.user)
        with patch.object(executor, 'enqueue') as mock_enqueue:
            monitor_task(self.project.id)
        mock_enqueue.assert_called_once()
        self.assertEqual(mock_enqueue.call_args.kwargs.get('viewport'), VIEWPORT)
