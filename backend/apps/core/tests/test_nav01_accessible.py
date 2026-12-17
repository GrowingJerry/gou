"""US-NAV-01 B1：项目列表 scope=accessible 分支（导航栈项目切换器数据源）。"""
from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.tests.factories import create_supervisor
from apps.core.models import Project
from apps.ui_auto.models import TestCase as UiCase
from apps.ui_auto.models import TestReport

LIST_URL = '/api/v1/ui/projects/'

# 默认分支（无 scope）逐字段口径固定：含 env_vars，不含 role/can_manage/can_download
DEFAULT_FIELDS = {
    'id', 'name', 'environments', 'env_vars', 'ignore_https_errors', 'owner_username',
    'created_at', 'env_count', 'case_count', 'last_run_status', 'last_run_at',
}
# scope=accessible 行 = 九字段白名单 + 卡片墙聚合四字段
NAV_FIELDS = {
    'id', 'name', 'environments', 'created_at', 'owner_username', 'ignore_https_errors',
    'role', 'can_manage', 'can_download',
    'env_count', 'case_count', 'last_run_status', 'last_run_at',
}


class AccessibleProjectListTest(TestCase):
    """owner/member 双身份、staff 全量、keyword+分页与未认证口径。"""

    def setUp(self):
        self.owner = create_supervisor(username='nav_owner', password='12345')
        self.member = User.objects.create_user(username='nav_member', password='12345')
        self.staff = create_supervisor(username='nav_staff', password='12345')
        self.client = APIClient()

    def _get(self, user, **params):
        self.client.force_login(user)
        return self.client.get(LIST_URL, params)

    def test_default_branch_fields_unchanged(self):
        """无 scope 时仍走 _project_dict：含 env_vars 且聚合三字段照旧生效。"""
        project = Project.objects.create(
            name='默认口径', environments=['https://a.test'],
            env_vars={'https://a.test': {'k': 'v'}}, owner=self.owner)
        UiCase.objects.create(project=project, name='正式用例')
        UiCase.objects.create(project=project, name='_dryrun_s1', is_temp=True)
        TestReport.objects.create(
            project=project, status='success', finished_at=timezone.now())

        response = self._get(self.owner)

        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertEqual(data['total'], 1)
        row = data['results'][0]
        self.assertEqual(set(row), DEFAULT_FIELDS)
        self.assertEqual(row['env_vars'], {'https://a.test': {'k': 'v'}})
        self.assertEqual(row['env_count'], 1)
        self.assertEqual(row['case_count'], 1)  # 试跑临时用例不计
        self.assertEqual(row['last_run_status'], 'success')
        self.assertIsNotNone(row['last_run_at'])

    def test_default_branch_for_ordinary_user_includes_member_projects(self):
        """普通用户默认分支包含拥有与加入的项目。"""
        mine = Project.objects.create(name='我的', owner=self.member)
        joined = Project.objects.create(name='我加入的', owner=self.owner)
        joined.members.add(self.member)

        data = self._get(self.member).json()['data']

        self.assertCountEqual([r['id'] for r in data['results']], [mine.id, joined.id])
        self.assertEqual(data['total'], 2)

    def test_accessible_owner_and_member_rows(self):
        """主管看全部项目：owner/member/非成员均出角色，主管均可管理；行内无 env_vars。"""
        owned = Project.objects.create(
            name='我拥有', environments=['https://own.test'],
            env_vars={'https://own.test': {'k': 'v'}}, owner=self.owner)
        UiCase.objects.create(project=owned, name='正式用例')
        UiCase.objects.create(project=owned, name='_dryrun_s2', is_temp=True)
        joined = Project.objects.create(name='我加入', owner=self.member)
        joined.members.add(self.owner)
        other = Project.objects.create(name='与我无关', owner=self.member)

        data = self._get(self.owner, scope='accessible').json()['data']

        self.assertEqual(data['total'], 3)
        rows = {r['id']: r for r in data['results']}
        self.assertEqual(set(rows), {owned.id, joined.id, other.id})
        self.assertEqual(rows[owned.id]['role'], 'owner')
        self.assertTrue(rows[owned.id]['can_manage'])
        self.assertEqual(rows[owned.id]['case_count'], 1)
        self.assertEqual(rows[owned.id]['env_count'], 1)
        self.assertEqual(rows[joined.id]['role'], 'supervisor')
        self.assertTrue(rows[joined.id]['can_manage'])
        self.assertEqual(rows[other.id]['role'], 'supervisor')
        self.assertTrue(rows[other.id]['can_manage'])
        for row in rows.values():
            self.assertEqual(set(row), NAV_FIELDS)
            self.assertNotIn('env_vars', row)
            self.assertTrue(row['can_download'])

    def test_accessible_dedupes_owner_also_member(self):
        """owner 同时被加入 members 时只出一行，角色按 owner 优先。"""
        shared = Project.objects.create(name='双身份', owner=self.owner)
        shared.members.add(self.owner)

        data = self._get(self.owner, scope='accessible').json()['data']

        self.assertEqual(data['total'], 1)
        self.assertEqual([r['id'] for r in data['results']], [shared.id])
        self.assertEqual(data['results'][0]['role'], 'owner')

    def test_accessible_staff_sees_all(self):
        """显式主管全量可见且可管理。"""
        mine = Project.objects.create(name='A', owner=self.owner)
        other = Project.objects.create(name='B', owner=self.member)

        data = self._get(self.staff, scope='accessible').json()['data']

        self.assertEqual(data['total'], 2)
        self.assertEqual({r['id'] for r in data['results']}, {mine.id, other.id})
        self.assertEqual({r['role'] for r in data['results']}, {'supervisor'})
        self.assertTrue(all(r['can_manage'] for r in data['results']))

    def test_accessible_keyword_and_paging(self):
        """keyword 过滤 + 分页切片在 accessible 分支同样生效。"""
        for index in range(3):
            Project.objects.create(name=f'导航项目{index}', owner=self.owner)
        Project.objects.create(name='别的名称', owner=self.owner)

        filtered = self._get(self.owner, scope='accessible', keyword='导航').json()['data']
        self.assertEqual(filtered['total'], 3)

        page1 = self._get(
            self.owner, scope='accessible', keyword='导航', page=1, page_size=2
        ).json()['data']
        page2 = self._get(
            self.owner, scope='accessible', keyword='导航', page=2, page_size=2
        ).json()['data']
        self.assertEqual(len(page1['results']), 2)
        self.assertEqual(page1['total'], 3)
        self.assertEqual(len(page2['results']), 1)
        first_ids = {r['id'] for r in page1['results']}
        second_ids = {r['id'] for r in page2['results']}
        self.assertEqual(first_ids & second_ids, set())
        self.assertEqual(len(first_ids | second_ids), 3)

    def test_unauthenticated_returns_403(self):
        """未认证 → 403（与 _auth_required 口径一致）。"""
        response = APIClient().get(LIST_URL, {'scope': 'accessible'})
        self.assertEqual(response.status_code, 403)


class AccessibleQueryCountTest(TestCase):
    """scope=accessible 的角色判定查询预算与成员项目数无关（N+1 回归）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='nav_q_user', password='12345')
        self.peer = User.objects.create_user(username='nav_q_peer', password='12345')
        self.client = APIClient()
        self.client.force_login(self.user)

    def _rows(self):
        response = self.client.get(LIST_URL, {'scope': 'accessible', 'page_size': 50})
        self.assertEqual(response.status_code, 200)
        return response.json()['data']['results']

    def test_query_count_independent_of_member_projects(self):
        """1 个与 6 个成员项目查询数一致：成员关系一次取齐，不再逐行查 members。"""
        joined = Project.objects.create(name='我加入1', owner=self.peer)
        joined.members.add(self.user)
        # 列表本身、成员关系和会话装载均与项目数无关
        with CaptureQueriesContext(connection) as single:
            rows = self._rows()
        self.assertLessEqual(len(single), 9)
        self.assertEqual(len(rows), 1)

        for index in range(2, 7):
            joined = Project.objects.create(name=f'我加入{index}', owner=self.peer)
            joined.members.add(self.user)
        with self.assertNumQueries(len(single)):
            rows = self._rows()
        self.assertEqual(len(rows), 6)
        self.assertEqual({row['role'] for row in rows}, {'member'})
