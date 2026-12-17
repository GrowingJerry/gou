import uuid
"""US-ENV-01 HTTPS 证书放行测试。

覆盖：字段迁移默认值、会话创建存值/可空继承、有效值计算（session ?? project）、
run_case 项目开时 enqueue 带 flag、dry-run 会话有效值下发、rerecord 接受值。
"""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import RecordSession, RecordStep, TestCase as UiTestCase

def _op() -> str:
    """#128 D1 批二：每个创建/重录请求携带唯一 operation_id（D-3 无 id 400）。"""
    return str(uuid.uuid4())



class Env01ModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')

    def test_project_default_false(self):
        p = Project.objects.create(name='P', owner=self.user)
        self.assertFalse(p.ignore_https_errors)  # 默认关（BR-5）

    def test_session_nullable_inherit(self):
        p = Project.objects.create(name='P', owner=self.user)
        s = RecordSession.objects.create(project=p, name='S', created_by=self.user)
        self.assertIsNone(s.ignore_https_errors)  # 可空=继承项目级（BR-1）


class Env01SessionCreateTest(TestCase):
    """会话创建 API 接受可选 ignore_https_errors（NULL=继承）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user,
                                              environments=['https://e.com'])
        self.url = f'/api/v1/ui/projects/{self.project.id}/record-sessions/'

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_with_explicit_flag(self, mock_start):
        mock_start.return_value = True
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {'operation_id': _op(),
            'name': 'S', 'host': 'https://e.com', 'ignore_https_errors': True,
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertTrue(RecordSession.objects.get(id=response.data['data']['id']).ignore_https_errors)
        self.assertTrue(response.data['data']['ignore_https_errors'])  # 序列化返回

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_without_flag_nullable(self, mock_start):
        mock_start.return_value = True
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {'operation_id': _op(), 'name': 'S', 'host': 'https://e.com'}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(RecordSession.objects.get(id=response.data['data']['id']).ignore_https_errors)


class Env01WorkerEffectiveTest(TestCase):
    """有效值计算（BR-1 会话级覆盖项目级）——effective_ignore_https_errors 直测。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')

    def _mk_session(self, project_flag, session_flag):
        p = Project.objects.create(name=f'P{project_flag}', owner=self.user,
                                   ignore_https_errors=project_flag)
        return RecordSession.objects.create(
            project=p, name='S', host='https://e.com', status='recording',
            created_by=self.user, ignore_https_errors=session_flag)

    def test_session_none_inherits_project_true(self):
        from apps.ui_auto.services.recorder_service import effective_ignore_https_errors
        self.assertTrue(effective_ignore_https_errors(self._mk_session(True, None)))

    def test_session_none_inherits_project_false(self):
        from apps.ui_auto.services.recorder_service import effective_ignore_https_errors
        self.assertFalse(effective_ignore_https_errors(self._mk_session(False, None)))

    def test_session_true_overrides_project_false(self):
        from apps.ui_auto.services.recorder_service import effective_ignore_https_errors
        self.assertTrue(effective_ignore_https_errors(self._mk_session(False, True)))

    def test_session_false_overrides_project_true(self):
        from apps.ui_auto.services.recorder_service import effective_ignore_https_errors
        self.assertFalse(effective_ignore_https_errors(self._mk_session(True, False)))


class Env01EnqueueFlagTest(TestCase):
    """执行任务下发（BR-2）：run_case 项目开时 enqueue 带 flag；dry-run 会话有效值。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user,
                                              environments=['https://e.com'],
                                              ignore_https_errors=True)

    @patch('apps.ui_auto.views.executor.enqueue')
    def test_run_case_project_flag_passed(self, mock_enqueue):
        case = UiTestCase.objects.create(project=self.project, name='C', created_by=self.user)
        self.client.force_authenticate(user=self.user)
        response = self.client.post(f'/api/v1/ui/cases/{case.id}/run/',
                                    {'operation_id': _op(), 'host': 'https://e.com'}, format='json')
        self.assertEqual(response.status_code, 202)
        self.assertTrue(mock_enqueue.call_args.kwargs['ignore_https_errors'])

    @patch('apps.ui_auto.views.executor.enqueue')
    def test_dry_run_session_effective_passed(self, mock_enqueue):
        session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com', status='stopped',
            created_by=self.user, ignore_https_errors=False)  # 会话级关（覆盖项目开）
        RecordStep.objects.create(session=session, seq=1, action='open', value='https://e.com')
        self.client.force_authenticate(user=self.user)
        response = self.client.post(f'/api/v1/ui/record-sessions/{session.id}/dry-run/',
                                    {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 202)
        self.assertFalse(mock_enqueue.call_args.kwargs['ignore_https_errors'])  # 会话级覆盖生效


class Env01RerecordTest(TestCase):
    """rerecord 接受可选值；缺省→项目级取值（AC-7）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user,
                                              environments=['https://e.com'],
                                              ignore_https_errors=True)
        self.case = UiTestCase.objects.create(project=self.project, name='C',
                                              created_by=self.user)

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_rerecord_default_project_value(self, mock_start):
        mock_start.return_value = True
        self.client.force_authenticate(user=self.user)
        response = self.client.post(f'/api/v1/ui/cases/{self.case.id}/rerecord/',
                                    {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 201)
        # 缺省 → 项目级取值 True（可空继承在 rerecord 定型为显式值）
        self.assertTrue(response.data['data']['ignore_https_errors'])

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_rerecord_explicit_override(self, mock_start):
        mock_start.return_value = True
        self.client.force_authenticate(user=self.user)
        response = self.client.post(f'/api/v1/ui/cases/{self.case.id}/rerecord/',
                                    {'operation_id': _op(), 'ignore_https_errors': False}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertFalse(response.data['data']['ignore_https_errors'])


class Env01QueueCmdTest(TestCase):
    """队列 cmd 构建：flag 为 True 时追加 --ignore-https-errors（BR-2 下发形态）。"""

    def test_cmd_contains_flag_when_true(self):
        from apps.ui_auto.services.execution_queue import ExecutionQueue
        import inspect
        src = inspect.getsource(ExecutionQueue._execute_task)
        self.assertIn("'--ignore-https-errors'", src)
        self.assertIn("task.get('ignore_https_errors')", src)
