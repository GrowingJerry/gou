"""WP4：Agent 元素通道外部 API（Agent Token）。

前置链绑定元素库的步骤在 Agent 本机执行，元素读取/自愈回写必须走 Agent 自己的令牌，
不能与 ``X-Client-Token``（ZIP 客户端执行通道）混用。本模块用真实
``AgentTokenAuthentication``（不 force_authenticate）验证：鉴权载体、项目边界（跨项目按
不存在 404，不泄露存在性）、停用态透出、自愈回写复用 client 实现（审计 + 版本自增）。
"""
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import Agent, Element, ElementChangeLog
from apps.ui_auto.services import agent_service


class AgentElementApiTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='elem_owner', password='12345')
        self.foreign = User.objects.create_user(username='elem_foreign', password='12345')
        self.project = Project.objects.create(
            name='元素项目', owner=self.user, created_by=self.user)
        self.other_project = Project.objects.create(
            name='外部项目', owner=self.foreign, created_by=self.foreign)
        self.agent, self.token = self._create_agent('Agent-Elem', self.project, self.user)
        self.element = Element.objects.create(
            project=self.project, name='登录按钮', page='登录页',
            method='css selector', value='#login', elem_index=0,
            tag_html='<button id="login">', locators=[{'method': 'xpath', 'value': '//button'}])
        self.foreign_element = Element.objects.create(
            project=self.other_project, name='外部元素', page='外部',
            method='css selector', value='#foreign')
        self.client = APIClient()

    @staticmethod
    def _create_agent(name, project, user, token=None):
        token = token or f'raw-token-{name}'
        agent = Agent.objects.create(
            project=project, user=user, name=name, status='online',
            token_hash=agent_service.hash_secret(token),
            token_expires_at=timezone.now() + timedelta(days=1))
        return agent, token

    def _auth(self, token=None):
        return {'HTTP_AUTHORIZATION': f'Bearer {token or self.token}'}

    def _detail(self, element_id, token=None):
        return self.client.get(f'/api/agent/elements/{element_id}/', **self._auth(token))

    def _self_heal(self, element_id, payload=None, token=None):
        body = {'method': 'css selector', 'value': '#login-v2', 'confidence': 0.92}
        if payload is not None:
            body = payload
        return self.client.post(f'/api/agent/elements/{element_id}/self-heal/',
                                body, format='json', **self._auth(token))

    def test_detail_returns_locator_payload_for_own_project(self):
        response = self._detail(self.element.id)
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['name'], '登录按钮')
        self.assertEqual(data['method'], 'css selector')
        self.assertEqual(data['value'], '#login')
        self.assertEqual(data['elem_index'], 0)
        self.assertEqual(data['frame_chain'], [])
        self.assertEqual(data['locators'][0]['method'], 'xpath')
        self.assertFalse(data['disabled'])

    def test_detail_reports_disabled_element(self):
        Element.objects.filter(pk=self.element.pk).update(disabled=True)
        data = self._detail(self.element.id).data['data']
        self.assertTrue(data['disabled'])

    def test_detail_requires_agent_token(self):
        self.assertEqual(self.client.get(
            f'/api/agent/elements/{self.element.id}/').status_code, 401)
        self.assertEqual(self._detail(self.element.id, token='wrong-token').status_code, 401)

    def test_detail_hides_foreign_project_element(self):
        response = self._detail(self.foreign_element.id)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data['code'], 404)

    def test_detail_404_for_missing_element(self):
        self.assertEqual(self._detail(999999).status_code, 404)

    def test_detail_deleted_between_check_and_fetch_returns_404(self):
        """存在检查与取行是两条查询：窗口内元素被删按不存在 404，不 500。"""
        real_qs = Element.objects.filter(
            id=self.element.id, project_id=self.project.id)
        with mock.patch.object(Element.objects, 'filter',
                               side_effect=[real_qs, Element.objects.none()]):
            response = self._detail(self.element.id)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data['code'], 404)

    def test_self_heal_updates_element_and_keeps_audit_trail(self):
        version = self.element.locators_version or 0
        response = self._self_heal(self.element.id)
        self.assertEqual(response.status_code, 200)

        self.element.refresh_from_db()
        self.assertEqual(self.element.method, 'css selector')
        self.assertEqual(self.element.value, '#login-v2')
        self.assertEqual(self.element.locators_version, version + 1)
        log = ElementChangeLog.objects.filter(element=self.element).latest('id')
        self.assertEqual(log.action, 'update')
        self.assertEqual(log.old_value, '#login')
        self.assertEqual(log.new_value, '#login-v2')
        self.assertIsNone(log.run_id)  # 前置无正式 run，不伪造运行记录
        self.assertIsNone(log.created_by)

    def test_self_heal_rejects_foreign_project_element(self):
        response = self._self_heal(self.foreign_element.id, token=self.token)
        self.assertEqual(response.status_code, 404)
        self.foreign_element.refresh_from_db()
        self.assertEqual(self.foreign_element.value, '#foreign')

    def test_self_heal_locator_conflict_returns_409_without_writing(self):
        """D4：Agent 通道同口径——新定位与同项目既有元素重复时明确报冲突，不改库。"""
        Element.objects.create(project=self.project, name='重复定位',
                               method='css selector', value='#login-v2')
        response = self._self_heal(self.element.id)
        self.assertEqual(response.status_code, 409)
        self.assertIn('自愈回写未采纳', response.data['message'])
        self.element.refresh_from_db()
        self.assertEqual((self.element.method, self.element.value),
                         ('css selector', '#login'))
        self.assertEqual(self.element.locators_version, 0)
        self.assertFalse(ElementChangeLog.objects.filter(element=self.element).exists())

    def test_self_heal_validates_required_fields(self):
        response = self._self_heal(self.element.id, payload={'confidence': 0.5})
        self.assertEqual(response.status_code, 400)

    def test_self_heal_requires_agent_token(self):
        response = self.client.post(
            f'/api/agent/elements/{self.element.id}/self-heal/',
            {'method': 'css selector', 'value': '#x'}, format='json')
        self.assertEqual(response.status_code, 401)
