"""AI 能力 API 单元测试（4 端点）。"""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.core.ai_service.models import AIGenerationTask, AIProviderConfig


class ProviderAPITest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.admin = User.objects.create_user(
            username='admin', password='12345', is_staff=True)
        self.list_url = '/api/v1/core/ai/providers/'
        self.switch_url = '/api/v1/core/ai/provider/'

    def test_provider_list_unauthenticated(self):
        """未登录返回 403"""
        resp = self.client.get(self.list_url)
        self.assertEqual(resp.status_code, 403)

    def test_provider_list_ok(self):
        """登录用户可获取 Provider 列表"""
        self.client.force_authenticate(user=self.user)
        resp = self.client.get(self.list_url)
        self.assertEqual(resp.status_code, 200)
        self.assertIn('providers', resp.data['data'])
        self.assertIn('current', resp.data['data'])
        names = [p['name'] for p in resp.data['data']['providers']]
        self.assertIn('ollama', names)
        self.assertIn('openai_compat', names)

    def test_provider_switch_non_admin_forbidden(self):
        """非管理员切换返回 403"""
        self.client.force_authenticate(user=self.user)
        resp = self.client.put(self.switch_url, {
            'current_provider': 'openai_compat',
        }, format='json')
        self.assertEqual(resp.status_code, 403)

    def test_provider_switch_admin_ok(self):
        """管理员切换成功"""
        self.client.force_authenticate(user=self.admin)
        resp = self.client.put(self.switch_url, {
            'current_provider': 'openai_compat',
            'model': 'deepseek-chat',
            'base_url': 'https://api.deepseek.com',
        }, format='json')
        self.assertEqual(resp.status_code, 200)
        conf = AIProviderConfig.get_solo()
        self.assertEqual(conf.current_provider, 'openai_compat')
        self.assertEqual(conf.model, 'deepseek-chat')
        # 恢复
        conf.current_provider = 'ollama'
        conf.model = ''
        conf.base_url = ''
        conf.save()

    def test_provider_switch_unknown_provider(self):
        """未知 Provider 返回 400"""
        self.client.force_authenticate(user=self.admin)
        resp = self.client.put(self.switch_url, {
            'current_provider': 'nonexistent',
        }, format='json')
        self.assertEqual(resp.status_code, 400)


class TaskAPITest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.submit_url = '/api/v1/core/ai/tasks/'

    def test_submit_unauthenticated(self):
        """未登录返回 403"""
        resp = self.client.post(self.submit_url, {}, format='json')
        self.assertEqual(resp.status_code, 403)

    @patch('apps.core.ai_service.views.submit_generation_task')
    def test_submit_ok(self, mock_submit):
        """提交任务成功返回 202 + task_id"""
        mock_task = AIGenerationTask.objects.create(
            project=self.project, user=self.user, provider='ollama', status='queued')
        mock_submit.return_value = mock_task

        self.client.force_authenticate(user=self.user)
        resp = self.client.post(self.submit_url, {
            'project_id': self.project.id,
            'input_payload': {'steps': [{'action': 'click'}]},
        }, format='json')
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(resp.data['data']['task_id'], mock_task.id)

    def test_submit_missing_steps(self):
        """input_payload 缺 steps 返回 400"""
        self.client.force_authenticate(user=self.user)
        resp = self.client.post(self.submit_url, {
            'project_id': self.project.id,
            'input_payload': {},
        }, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_submit_non_member(self):
        """非项目成员返回 403"""
        self.client.force_authenticate(user=self.other)
        resp = self.client.post(self.submit_url, {
            'project_id': self.project.id,
            'input_payload': {'steps': []},
        }, format='json')
        self.assertEqual(resp.status_code, 403)

    def test_task_detail_ok(self):
        """查询任务详情"""
        task = AIGenerationTask.objects.create(
            project=self.project, user=self.user, provider='ollama',
            status='success', output_script='def run(page): return True')
        self.client.force_authenticate(user=self.user)
        resp = self.client.get(f'/api/v1/core/ai/tasks/{task.id}/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['data']['id'], task.id)
        self.assertEqual(resp.data['data']['status'], 'success')
        self.assertIn('def run', resp.data['data']['output_script'])

    def test_task_detail_non_member(self):
        """非成员查询返回 403"""
        task = AIGenerationTask.objects.create(
            project=self.project, user=self.user, provider='ollama')
        self.client.force_authenticate(user=self.other)
        resp = self.client.get(f'/api/v1/core/ai/tasks/{task.id}/')
        self.assertEqual(resp.status_code, 403)

    def test_task_detail_not_found(self):
        """任务不存在返回 404"""
        self.client.force_authenticate(user=self.user)
        resp = self.client.get('/api/v1/core/ai/tasks/99999/')
        self.assertEqual(resp.status_code, 404)


class TaskBySessionAPITest(TestCase):
    """by-session 端点（BUG-032：会话页重进恢复 AI 任务卡）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        from apps.ui_auto.models import RecordSession
        self.session = RecordSession.objects.create(
            project=self.project, name='S', mode='ai', created_by=self.user)
        self.url = '/api/v1/core/ai/tasks/by-session/'

    def test_match_latest_task(self):
        """返回 payload 首步 session 匹配的最近任务（兼容键）+ session_id 主键匹配"""
        AIGenerationTask.objects.create(
            project=self.project, user=self.user, provider='ollama',
            status='failed', input_payload={'steps': [{'session': self.session.id}]})
        latest = AIGenerationTask.objects.create(
            project=self.project, user=self.user, provider='ollama',
            status='success', output_script='def run(page): return True',
            input_payload={'session_id': self.session.id, 'steps': []})
        self.client.force_authenticate(user=self.user)
        resp = self.client.get(self.url, {'session_id': self.session.id})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['data']['id'], latest.id)
        self.assertEqual(resp.data['data']['status'], 'success')

    def test_no_match_returns_null(self):
        """无匹配任务返回 data=null（人工录制会话属正常）"""
        self.client.force_authenticate(user=self.user)
        resp = self.client.get(self.url, {'session_id': self.session.id})
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.data['data'])

    def test_non_member_403(self):
        """非项目成员返回 403"""
        self.client.force_authenticate(user=self.other)
        resp = self.client.get(self.url, {'session_id': self.session.id})
        self.assertEqual(resp.status_code, 403)

    def test_missing_session_id_400(self):
        """缺 session_id 返回 400"""
        self.client.force_authenticate(user=self.user)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 400)


class IntentToStepsAPITest(TestCase):
    """US-AI-01：intent_to_steps 提交（intent 校验 + 并发 429）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.submit_url = '/api/v1/core/ai/tasks/'
        self.client.force_authenticate(user=self.user)

    @patch('django_q.tasks.async_task')
    def test_submit_intent_ok(self, mock_async):
        """合法 intent_to_steps 提交返回 202"""
        resp = self.client.post(self.submit_url, {
            'project_id': self.project.id,
            'task_type': 'intent_to_steps',
            'input_payload': {'intent': '打开登录页并登录'},
        }, format='json')
        self.assertEqual(resp.status_code, 202)
        task = AIGenerationTask.objects.get(id=resp.data['data']['task_id'])
        self.assertEqual(task.task_type, 'intent_to_steps')

    def test_submit_missing_intent_400(self):
        """缺 intent 返回 400 中文提示"""
        resp = self.client.post(self.submit_url, {
            'project_id': self.project.id,
            'task_type': 'intent_to_steps',
            'input_payload': {},
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('意图', resp.data['message'])

    def test_submit_blank_intent_400(self):
        """空白 intent 返回 400"""
        resp = self.client.post(self.submit_url, {
            'project_id': self.project.id,
            'task_type': 'intent_to_steps',
            'input_payload': {'intent': '   '},
        }, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_submit_intent_too_long_400(self):
        """intent 超 2000 字符返回 400"""
        resp = self.client.post(self.submit_url, {
            'project_id': self.project.id,
            'task_type': 'intent_to_steps',
            'input_payload': {'intent': 'x' * 2001},
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('2000', resp.data['message'])

    def test_submit_invalid_task_type_400(self):
        """非法 task_type 返回 400"""
        resp = self.client.post(self.submit_url, {
            'project_id': self.project.id,
            'task_type': 'hack_me',
            'input_payload': {'steps': []},
        }, format='json')
        self.assertEqual(resp.status_code, 400)

    @patch('django_q.tasks.async_task')
    def test_concurrency_limit_429(self, mock_async):
        """已有 3 个 queued 同类型任务，第 4 个提交返回 429"""
        for _ in range(3):
            resp = self.client.post(self.submit_url, {
                'project_id': self.project.id,
                'task_type': 'intent_to_steps',
                'input_payload': {'intent': '登录'},
            }, format='json')
            self.assertEqual(resp.status_code, 202)
        resp = self.client.post(self.submit_url, {
            'project_id': self.project.id,
            'task_type': 'intent_to_steps',
            'input_payload': {'intent': '再来一个'},
        }, format='json')
        self.assertEqual(resp.status_code, 429)
        self.assertIn('排队中', resp.data['message'])
