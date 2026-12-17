"""US-NAV-01 B1：项目导航元数据端点（九字段白名单，永不含 env_vars）。"""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.tests.factories import create_supervisor
from apps.core.models import Project

META_FIELDS = {
    'id', 'name', 'environments', 'created_at', 'owner_username',
    'ignore_https_errors', 'role', 'can_manage', 'can_download',
}


class ProjectMetaViewTest(TestCase):
    """三角色读取、非成员 403、不存在 404、方法 405，且不影响既有详情端点口径。"""

    def setUp(self):
        self.owner = create_supervisor(username='meta_owner', password='12345')
        self.member = User.objects.create_user(username='meta_member', password='12345')
        self.outsider = User.objects.create_user(username='meta_outsider', password='12345')
        self.staff = create_supervisor(username='meta_staff', password='12345')
        self.project = Project.objects.create(
            name='元数据项目', environments=['https://a.test', 'https://b.test'],
            env_vars={'https://a.test': {'k': 'v'}}, owner=self.owner,
            ignore_https_errors=True)
        self.project.members.add(self.member)
        self.client = APIClient()

    def _get(self, user):
        self.client.force_login(user)
        return self.client.get(f'/api/v1/ui/projects/{self.project.id}/meta/')

    def _assert_payload(self, response, role, can_manage, can_download):
        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertEqual(set(data), META_FIELDS)
        self.assertNotIn('env_vars', data)
        self.assertEqual(data['id'], self.project.id)
        self.assertEqual(data['name'], '元数据项目')
        self.assertEqual(data['environments'], ['https://a.test', 'https://b.test'])
        self.assertEqual(data['owner_username'], 'meta_owner')
        self.assertTrue(data['ignore_https_errors'])
        self.assertIsNotNone(data['created_at'])
        self.assertEqual(data['role'], role)
        self.assertEqual(data['can_manage'], can_manage)
        self.assertEqual(data['can_download'], can_download)

    def test_owner_can_manage(self):
        self._assert_payload(self._get(self.owner), 'owner', True, True)

    def test_member_can_read_not_manage(self):
        self._assert_payload(self._get(self.member), 'member', True, False)

    def test_staff_sees_staff_role(self):
        self._assert_payload(self._get(self.staff), 'supervisor', True, True)

    def test_supervisor_who_also_joined_keeps_supervisor_role(self):
        self.project.members.add(self.staff)
        self._assert_payload(self._get(self.staff), 'supervisor', True, True)

    def test_outsider_returns_403(self):
        response = self._get(self.outsider)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['message'], '无权访问该项目')

    def test_missing_project_returns_404(self):
        self.client.force_login(self.owner)
        response = self.client.get('/api/v1/ui/projects/999999/meta/')
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()['message'], '项目不存在')

    def test_unauthenticated_returns_403(self):
        response = APIClient().get(f'/api/v1/ui/projects/{self.project.id}/meta/')
        self.assertEqual(response.status_code, 403)

    def test_post_returns_405(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            f'/api/v1/ui/projects/{self.project.id}/meta/', {}, format='json')
        self.assertEqual(response.status_code, 405)

    def test_member_can_manage_business_but_cannot_change_access_configuration(self):
        """参与者可维护项目业务，环境接入配置仍由主管管理。"""
        self.client.force_login(self.member)
        detail_url = f'/api/v1/ui/projects/{self.project.id}/'
        self.assertEqual(self.client.get(detail_url).status_code, 200)
        self.assertEqual(
            self.client.put(detail_url, {'name': '改名'}, format='json').status_code, 200)
        self.assertEqual(self.client.put(detail_url, {
            'name': '再次改名', 'environments': ['https://evil.test'],
        }, format='json').status_code, 403)
        self.assertEqual(Project.objects.get(id=self.project.id).name, '改名')
        self.assertEqual(self.client.delete(detail_url).status_code, 200)
        self.assertFalse(Project.objects.filter(id=self.project.id).exists())
