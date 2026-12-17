"""core 项目视图单元测试（P4-L2 安全验收补：方法语义先于对象查询）。"""
from datetime import timedelta

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.test import APIClient

from apps.core.tests.factories import create_supervisor
from apps.core.models import PlatformAccount, Project


class ProjectViewMethodTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P1', owner=self.user)
        self.client = APIClient()
        # 注意：core 项目视图是 Django 原生函数视图，request.user 走 session，
        # DRF force_authenticate 对其无效，必须 force_login（测试客户端不强制 CSRF）
        self.client.force_login(self.user)

    def test_detail_patch_returns_405_before_lookup(self):
        """PATCH 非法方法 → 405（即使对象不存在，不得先 404）"""
        response = self.client.patch(f'/api/v1/ui/projects/999999/', {}, format='json')
        self.assertEqual(response.status_code, 405)
        # 存在的对象同样 405
        response = self.client.patch(f'/api/v1/ui/projects/{self.project.id}/', {}, format='json')
        self.assertEqual(response.status_code, 405)

    def test_detail_put_not_found_returns_404(self):
        """PUT 是合法方法（A2 编辑补回）：对象不存在 → 404"""
        response = self.client.put('/api/v1/ui/projects/999999/', {'name': 'x'}, format='json')
        self.assertEqual(response.status_code, 404)

    def test_detail_get_404_when_not_exists(self):
        """GET 不存在对象 → 404（方法合法才走到查询）"""
        response = self.client.get('/api/v1/ui/projects/999999/')
        self.assertEqual(response.status_code, 404)

    def test_list_put_returns_405(self):
        """PUT /projects/ → 405"""
        response = self.client.put('/api/v1/ui/projects/', {}, format='json')
        self.assertEqual(response.status_code, 405)

    def test_detail_unauthenticated_returns_403(self):
        """未登录 → 403（DRF 口径一致）"""
        client = APIClient()
        response = client.get(f'/api/v1/ui/projects/{self.project.id}/')
        self.assertEqual(response.status_code, 403)


class LoginViewTest(TestCase):
    """登录视图分类错误提示（A1 优化：账号不存在 / 密码错误 区分）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.client = APIClient()
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = '/api/v1/auth/login/'

    def test_login_user_not_exists(self):
        """账号不存在 → 400 + 账号不存在"""
        response = self.client.post(self.url, {'username': 'nobody', 'password': 'x'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['message'], '账号不存在')

    def test_login_wrong_password(self):
        """密码错误 → 400 + 密码错误"""
        response = self.client.post(self.url, {'username': 'testuser', 'password': 'wrong'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['message'], '密码错误')

    def test_login_success(self):
        """正常登录 → 200 + 用户信息"""
        response = self.client.post(self.url, {'username': 'testuser', 'password': '12345'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['data']['username'], 'testuser')

    @override_settings(SESSION_ABSOLUTE_AGE=3600)
    def test_login_signal_stamps_current_session_after_version_change(self):
        PlatformAccount.objects.create(user=self.user, role='tester', session_version=3)
        started = int(timezone.now().timestamp())
        response = self.client.post(self.url, {'username': 'testuser', 'password': '12345'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.session['platform_session_version'], 3)
        self.assertGreaterEqual(self.client.session['platform_login_time'], started)
        self.assertEqual(self.client.get('/api/v1/auth/me/').status_code, 200)


class ProjectEditTest(TestCase):
    """项目编辑 PUT /ui/projects/<id>/（A2 补回，说明书规格内能力）。"""

    def setUp(self):
        self.user = create_supervisor(username='testuser', password='12345')
        self.project = Project.objects.create(name='P1', owner=self.user,
                                              environments=['https://a.com'])
        self.client = APIClient()
        # core 项目视图是 Django 原生函数视图，必须 force_login（见既有测试注释）
        self.client.force_login(self.user)
        self.url = f'/api/v1/ui/projects/{self.project.id}/'

    def test_put_updates_name_and_environments(self):
        """PUT 正常修改名称 + 环境"""
        response = self.client.put(self.url, {
            'name': 'P1-renamed',
            'environments': ['https://b.com', ' https://c.com ', ''],
        }, format='json')
        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertEqual(data['name'], 'P1-renamed')
        self.assertEqual(data['environments'], ['https://b.com', 'https://c.com'])
        self.project.refresh_from_db()
        self.assertEqual(self.project.name, 'P1-renamed')

    def test_put_duplicate_name_400(self):
        """PUT 重名（unique(owner,name)）→ 400 友好提示"""
        Project.objects.create(name='P2', owner=self.user)
        response = self.client.put(self.url, {'name': 'P2'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('同名', response.json()['message'])

    def test_put_invalid_environment_400(self):
        """BUG-024：PUT 环境地址畸形 → 400"""
        response = self.client.put(self.url, {
            'name': 'P1', 'environments': ['https://.com'],
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.project.refresh_from_db()
        self.assertEqual(self.project.environments, ['https://a.com'])  # 未被写入

    def test_put_not_found_404(self):
        """PUT 不存在 → 404"""
        response = self.client.put('/api/v1/ui/projects/999999/', {'name': 'x'}, format='json')
        self.assertEqual(response.status_code, 404)

    def test_put_unauthenticated_403(self):
        """PUT 未登录 → 403"""
        response = APIClient().put(self.url, {'name': 'x'}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_put_invalid_payload_400(self):
        """PUT 非法负载 → 400"""
        response = self.client.put(self.url, {'name': ''}, format='json')
        self.assertEqual(response.status_code, 400)
        response = self.client.put(self.url, {'name': 'ok', 'environments': 'not-a-list'},
                                   format='json')
        self.assertEqual(response.status_code, 400)

    def test_put_env_vars_roundtrip_and_orphan_dropped(self):
        """#114：环境键值随项目保存/回显；非当前环境地址的键值被丢弃"""
        response = self.client.put(self.url, {
            'name': 'P1',
            'environments': ['https://a.com', 'https://b.com'],
            'env_vars': {
                'https://a.com': {'主机': 'http://10.0.0.1', '账号': 'admin'},
                'https://b.com': {'主机': 'http://10.0.0.2'},
                'https://gone.com': {'主机': 'http://10.0.0.9'},
            },
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['data']['env_vars'], {
            'https://a.com': {'主机': 'http://10.0.0.1', '账号': 'admin'},
            'https://b.com': {'主机': 'http://10.0.0.2'},
        })
        self.project.refresh_from_db()
        self.assertEqual(self.project.env_vars['https://a.com']['账号'], 'admin')
        detail = self.client.get(self.url).json()['data']
        self.assertEqual(detail['env_vars']['https://b.com'], {'主机': 'http://10.0.0.2'})

    def test_put_env_vars_invalid_shape_400(self):
        """#114：env_vars 形状非法 / 变量名含花括号 → 400（不落库）"""
        for bad in (['not-a-dict'], {'https://a.com': 'not-a-dict'},
                    {'https://a.com': {'{{x}}': 'v'}}):
            response = self.client.put(self.url, {'name': 'P1', 'env_vars': bad},
                                       format='json')
            self.assertEqual(response.status_code, 400, bad)
        self.project.refresh_from_db()
        self.assertEqual(self.project.env_vars, {})

    def test_put_removing_environment_prunes_env_vars(self):
        """#114：环境地址被移除且未提交 env_vars → 孤儿键值随环境一起清理"""
        self.project.env_vars = {'https://a.com': {'主机': 'http://10.0.0.1'}}
        self.project.save(update_fields=['env_vars'])
        response = self.client.put(self.url, {
            'name': 'P1', 'environments': ['https://b.com'],
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.project.refresh_from_db()
        self.assertEqual(self.project.env_vars, {})


class ProjectCreateTest(TestCase):
    """项目创建 POST /ui/projects/（BUG-016：重名创建对齐 PUT 的 400 口径，不再 500）。"""

    def setUp(self):
        self.user = create_supervisor(username='testuser', password='12345')
        self.client = APIClient()
        # core 项目视图是 Django 原生函数视图，必须 force_login（见既有测试注释）
        self.client.force_login(self.user)
        self.url = '/api/v1/ui/projects/'

    def test_post_success(self):
        """POST 正常创建 → 200 + id"""
        response = self.client.post(self.url, {'name': 'P-new'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Project.objects.filter(name='P-new', owner=self.user).exists())

    def test_post_duplicate_name_400(self):
        """POST 重名（unique(owner,name)）→ 400 友好提示（不 500）"""
        Project.objects.create(name='P1', owner=self.user)
        response = self.client.post(self.url, {'name': 'P1'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('同名', response.json()['message'])

    def test_post_invalid_environment_400(self):
        """BUG-024：环境地址畸形 → 400（执行对话框预填来源，上游拦截）"""
        response = self.client.post(self.url, {
            'name': 'P-env', 'environments': ['https://example.com', 'https://.com'],
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('https://.com', response.json()['message'])
        self.assertFalse(Project.objects.filter(name='P-env').exists())
        # 合法环境正常创建
        response = self.client.post(self.url, {
            'name': 'P-env', 'environments': ['https://example.com', 'http://192.168.3.34:5173/'],
        }, format='json')
        self.assertEqual(response.status_code, 200)

    def test_post_env_vars_saved(self):
        """#114：创建项目可同时提交环境键值，落库并随详情回显"""
        response = self.client.post(self.url, {
            'name': 'P-envvars',
            'environments': ['https://dev.example.com'],
            'env_vars': {'https://dev.example.com': {'主机': 'http://10.1.1.1'}},
        }, format='json')
        self.assertEqual(response.status_code, 200)
        project = Project.objects.get(name='P-envvars', owner=self.user)
        self.assertEqual(project.env_vars,
                         {'https://dev.example.com': {'主机': 'http://10.1.1.1'}})
        detail = self.client.get(f'/api/v1/ui/projects/{project.id}/').json()['data']
        self.assertEqual(detail['env_vars'],
                         {'https://dev.example.com': {'主机': 'http://10.1.1.1'}})


class StaffGlobalAccessTest(TestCase):
    """显式主管全局权限：看全部项目、访问他人项目；普通用户行为不变。"""

    def setUp(self):
        self.owner = User.objects.create_user(username='owner', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.staff = create_supervisor(username='admin', password='12345')
        self.project = Project.objects.create(name='P-owner', owner=self.owner)
        self.client = APIClient()

    def test_staff_list_sees_all_projects(self):
        """staff 列表含他人项目"""
        self.client.force_login(self.staff)
        response = self.client.get('/api/v1/ui/projects/')
        self.assertEqual(response.status_code, 200)
        names = [p['name'] for p in response.json()['data']['results']]
        self.assertIn('P-owner', names)

    def test_normal_user_list_only_own(self):
        """回归：非 staff 列表仍只见自有项目"""
        self.client.force_login(self.other)
        response = self.client.get('/api/v1/ui/projects/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['data']['total'], 0)

    def test_staff_get_others_project_detail(self):
        """staff 看他人项目详情 → 200"""
        self.client.force_login(self.staff)
        response = self.client.get(f'/api/v1/ui/projects/{self.project.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['data']['name'], 'P-owner')

    def test_normal_user_get_others_project_404(self):
        """回归：非 staff 非 owner 详情 → 404"""
        self.client.force_login(self.other)
        response = self.client.get(f'/api/v1/ui/projects/{self.project.id}/')
        self.assertEqual(response.status_code, 404)

    def test_user_can_access_project_staff_bypass(self):
        """权限收口：staff 非 owner 非 member → True；other → False"""
        from apps.core.permissions import user_can_access_project
        self.assertTrue(user_can_access_project(self.staff, self.project))
        self.assertFalse(user_can_access_project(self.other, self.project))
        self.assertTrue(user_can_access_project(self.owner, self.project))


class ProjectListAggregationTest(TestCase):
    """US-VIEW-04：项目列表聚合字段（env_count/case_count/last_run_status/last_run_at）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='agguser', password='12345')
        self.client = APIClient()
        self.client.force_login(self.user)
        self.project = Project.objects.create(
            name='AGG', owner=self.user,
            environments=['https://a.com', 'https://b.com'])

    def _list_row(self, project_id):
        response = self.client.get('/api/v1/ui/projects/')
        self.assertEqual(response.status_code, 200)
        results = response.json()['data']['results']
        return next(r for r in results if r['id'] == project_id)

    @staticmethod
    def _ms(dt):
        # SQLite 存储只保留毫秒精度，期望值截断到毫秒再比对
        return dt.replace(microsecond=dt.microsecond // 1000 * 1000)

    def test_list_aggregation_with_cases_and_run(self):
        """有用例（含 is_temp 试跑用例）+ 有执行：case_count 排除临时用例，透出最近执行"""
        from apps.ui_auto.models import TestCase as UITestCase, TestReport
        UITestCase.objects.create(project=self.project, name='c1')
        UITestCase.objects.create(project=self.project, name='c2')
        UITestCase.objects.create(project=self.project, name='_dryrun', is_temp=True)
        finished = timezone.now()
        TestReport.objects.create(project=self.project, status='success', finished_at=finished)
        row = self._list_row(self.project.id)
        self.assertEqual(row['env_count'], 2)
        self.assertEqual(row['case_count'], 2)  # 不含 is_temp 临时用例
        self.assertEqual(row['last_run_status'], 'success')
        self.assertEqual(parse_datetime(row['last_run_at']), self._ms(finished))

    def test_list_aggregation_empty_project(self):
        """无用例无执行：case_count=0、last_run_*=None（前端显示"未执行"）"""
        row = self._list_row(self.project.id)
        self.assertEqual(row['env_count'], 2)
        self.assertEqual(row['case_count'], 0)
        self.assertIsNone(row['last_run_status'])
        self.assertIsNone(row['last_run_at'])

    def test_list_aggregation_picks_latest_run(self):
        """两条报告取 id 最新一条的 status/finished_at"""
        from apps.ui_auto.models import TestReport
        TestReport.objects.create(
            project=self.project, status='failed',
            finished_at=timezone.now() - timedelta(hours=1))
        latest_finished = timezone.now()
        TestReport.objects.create(
            project=self.project, status='success', finished_at=latest_finished)
        row = self._list_row(self.project.id)
        self.assertEqual(row['last_run_status'], 'success')
        self.assertEqual(parse_datetime(row['last_run_at']), self._ms(latest_finished))


class PortalNodesTest(TestCase):
    """门户入口与业务目录路由和能力说明一致。"""

    def test_ui_auto_route_points_to_workbench(self):
        response = APIClient().get('/api/v1/portal/nodes/')
        self.assertEqual(response.status_code, 200)
        nodes = {node['key']: node for node in response.json()['data']}
        self.assertEqual(nodes['ui-auto']['route'], '/ui-testing')
        self.assertEqual(nodes['ui-auto']['status'], 'active')
        self.assertEqual(nodes['api-test']['route'], '/api-test')
        self.assertEqual(nodes['perf-test']['route'], '/perf-test')
        self.assertEqual(nodes['test-mgmt']['route'], '/project-management')
        self.assertEqual(nodes['perf-test']['name'], '轻量冒烟负载')
        self.assertNotIn('压测', nodes['perf-test']['desc'])

    def test_post_returns_405(self):
        response = APIClient().post('/api/v1/portal/nodes/', {}, format='json')
        self.assertEqual(response.status_code, 405)
