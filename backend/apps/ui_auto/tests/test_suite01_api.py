"""US-SUITE-01 端点测试：CRUD/权限/重名/成员幂等/跨项目/临时用例/移除后历史保留/列表注解。

覆盖 A-1~A-5：项目内列表（分页 + case_count/最近运行注解、零 N+1）、新建与重名校验、
详情（成员用例透出）、编辑、删除、成员批量添加（幂等/非法 id/跨项目/临时用例）、
成员移除（非成员 404、历史 SuiteRun 与报告不受影响）、项目成员权限与 404/403 口径。
"""
import json
import shutil
import tempfile
from datetime import timedelta

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import AuthProfile, SuiteCase, SuiteRun, TestReport, TestSuite
from apps.ui_auto.models import TestCase as UiTestCase

HOST = 'https://example.com'
OTHER_HOST = 'https://other.example.com'
BAD_HOSTS = ('ftp://example.com', 'example.com', 'https://.com', 'http://')

_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_suite01_api_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class SuiteApiBase(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='suite_api', password='12345')
        self.stranger = User.objects.create_user(username='suite_stranger', password='12345')
        self.project = Project.objects.create(name='接口项目', owner=self.user)
        self.other_project = Project.objects.create(name='外部项目', owner=self.stranger)
        self.client.force_authenticate(user=self.user)
        self.list_url = f'/api/v1/ui/projects/{self.project.id}/suites/'

    def _suite(self, name='冒烟集', project=None, **kwargs):
        return TestSuite.objects.create(
            project=project or self.project, name=name, created_by=self.user, **kwargs)

    def _case(self, name='用例', project=None, **kwargs):
        return UiTestCase.objects.create(
            project=project or self.project, name=name, created_by=self.user, **kwargs)

    def _auth_profile(self, name='登录态', project=None, host=HOST, is_default=False):
        return AuthProfile.objects.create(
            project=project or self.project, name=name, host=host, storage_state={},
            last_refreshed_at=timezone.now(), is_default=is_default)

    def _detail_url(self, suite):
        return f'/api/v1/ui/suites/{suite.id}/'

    def _cases_url(self, suite):
        return f'/api/v1/ui/suites/{suite.id}/cases/'

    def _member_url(self, suite, case):
        return f'/api/v1/ui/suites/{suite.id}/cases/{case.id}/'

    def _run_url(self, suite):
        return f'/api/v1/ui/suites/{suite.id}/run/'


class SuiteCrudApiTest(SuiteApiBase):
    """A-1/A-2/A-3：创建、详情、编辑、删除与字段校验。"""

    def test_create_suite_echoes_fields(self):
        profile = self._auth_profile(name='集登录态')
        response = self.client.post(self.list_url, {
            'name': '冒烟集', 'purpose_tag': 'smoke', 'environment': HOST,
            'auth_profile': profile.id,
        }, format='json')
        self.assertEqual(response.status_code, 201)
        data = response.data['data']
        suite = TestSuite.objects.get(id=data['id'])
        self.assertEqual(data['project'], self.project.id)
        self.assertEqual(data['name'], '冒烟集')
        self.assertEqual(data['purpose_tag'], 'smoke')
        self.assertEqual(data['purpose_tag_display'], '冒烟')
        self.assertEqual(data['environment'], HOST)
        self.assertEqual(data['auth_profile'], profile.id)
        self.assertEqual(data['auth_profile_name'], '集登录态')
        self.assertEqual(data['created_by'], self.user.id)
        self.assertEqual(data['case_count'], 0)
        self.assertIsNone(data['last_run_status'])
        self.assertIsNone(data['last_run_id'])
        self.assertIsNone(data['last_run_at'])
        self.assertEqual(suite.created_by_id, self.user.id)

    def test_create_suite_defaults(self):
        response = self.client.post(self.list_url, {'name': '默认集'}, format='json')
        self.assertEqual(response.status_code, 201)
        data = response.data['data']
        self.assertEqual(data['purpose_tag'], 'custom')
        self.assertEqual(data['purpose_tag_display'], '自定义')
        self.assertEqual(data['environment'], '')
        self.assertIsNone(data['auth_profile'])
        self.assertEqual(data['auth_profile_name'], '')

    def test_create_suite_ignores_payload_project_and_creator(self):
        """project/created_by 只读：URL 项目与当前用户为准（防跨项目夹带）。"""
        response = self.client.post(self.list_url, {
            'name': '夹带集', 'project': self.other_project.id,
            'created_by': self.stranger.id,
        }, format='json')
        self.assertEqual(response.status_code, 201)
        suite = TestSuite.objects.get(id=response.data['data']['id'])
        self.assertEqual(suite.project_id, self.project.id)
        self.assertEqual(suite.created_by_id, self.user.id)

    def test_create_duplicate_name_400(self):
        self._suite('冒烟集')
        response = self.client.post(self.list_url, {'name': '冒烟集'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '同名测试集已存在')
        self.assertEqual(TestSuite.objects.filter(project=self.project, name='冒烟集').count(), 1)

    def test_same_name_in_other_project_allowed(self):
        self._suite('冒烟集')
        url = f'/api/v1/ui/projects/{self.other_project.id}/suites/'
        self.client.force_authenticate(user=self.stranger)
        response = self.client.post(url, {'name': '冒烟集'}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(TestSuite.objects.filter(name='冒烟集').count(), 2)

    def test_create_name_required(self):
        for body in ({}, {'name': ''}):
            response = self.client.post(self.list_url, body, format='json')
            self.assertEqual(response.status_code, 400, f'应拒收: {body}')
        response = self.client.post(self.list_url, {'name': '   '}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(TestSuite.objects.count(), 0)

    def test_create_name_too_long_400(self):
        response = self.client.post(self.list_url, {'name': 'x' * 101}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(TestSuite.objects.count(), 0)

    def test_create_invalid_purpose_tag_400(self):
        response = self.client.post(self.list_url, {'name': '集', 'purpose_tag': 'foo'},
                                    format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(TestSuite.objects.count(), 0)

    def test_create_invalid_environment_400(self):
        for bad in BAD_HOSTS:
            response = self.client.post(self.list_url, {'name': f'集{bad}', 'environment': bad},
                                        format='json')
            self.assertEqual(response.status_code, 400, f'应拒收: {bad}')
        self.assertEqual(TestSuite.objects.count(), 0)

    def test_create_auth_profile_must_belong_to_project(self):
        foreign = self._auth_profile(name='外部档案', project=self.other_project)
        response = self.client.post(self.list_url, {'name': '集', 'auth_profile': foreign.id},
                                    format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('登录态不属于该项目', str(response.data['message']))
        self.assertEqual(TestSuite.objects.count(), 0)

    def test_detail_includes_cases(self):
        suite = self._suite()
        case_profile = self._auth_profile(name='用例登录态')
        case1 = self._case('用例一', auth_profile=case_profile)
        case2 = self._case('用例二')
        SuiteCase.objects.create(suite=suite, case=case1)
        SuiteCase.objects.create(suite=suite, case=case2)
        response = self.client.get(self._detail_url(suite))
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['case_count'], 2)
        self.assertEqual(data['cases'], [
            {'id': case1.id, 'name': '用例一', 'auth_profile': case_profile.id,
             'auth_profile_name': '用例登录态'},
            {'id': case2.id, 'name': '用例二', 'auth_profile': None, 'auth_profile_name': ''},
        ])

    def test_detail_excludes_temp_cases(self):
        """试跑临时用例即使混入成员表也不透出（member_cases 过滤）。"""
        suite = self._suite()
        normal = self._case('正式用例')
        temp = self._case('_dryrun_s1', is_temp=True)
        SuiteCase.objects.create(suite=suite, case=normal)
        SuiteCase.objects.create(suite=suite, case=temp)
        response = self.client.get(self._detail_url(suite))
        self.assertEqual([c['id'] for c in response.data['data']['cases']], [normal.id])

    def test_patch_suite(self):
        suite = self._suite('旧名')
        profile = self._auth_profile()
        response = self.client.patch(self._detail_url(suite), {
            'name': '新名', 'purpose_tag': 'regression', 'environment': OTHER_HOST,
            'auth_profile': profile.id,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['name'], '新名')
        self.assertEqual(response.data['data']['purpose_tag_display'], '回归')
        suite.refresh_from_db()
        self.assertEqual(suite.name, '新名')
        self.assertEqual(suite.purpose_tag, 'regression')
        self.assertEqual(suite.environment, OTHER_HOST)
        self.assertEqual(suite.auth_profile_id, profile.id)

    def test_patch_duplicate_name_400(self):
        self._suite('已存在')
        other = self._suite('另一个')
        response = self.client.patch(self._detail_url(other), {'name': '已存在'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '同名测试集已存在')
        other.refresh_from_db()
        self.assertEqual(other.name, '另一个')

    def test_patch_same_name_is_not_duplicate(self):
        suite = self._suite('同名集')
        response = self.client.patch(self._detail_url(suite), {'name': '同名集'}, format='json')
        self.assertEqual(response.status_code, 200)

    def test_patch_clear_auth_profile(self):
        suite = self._suite(auth_profile=self._auth_profile())
        response = self.client.patch(self._detail_url(suite), {'auth_profile': None},
                                     format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data['data']['auth_profile'])
        suite.refresh_from_db()
        self.assertIsNone(suite.auth_profile_id)

    def test_patch_invalid_environment_and_foreign_profile_400(self):
        suite = self._suite()
        response = self.client.patch(self._detail_url(suite), {'environment': 'not-a-url'},
                                     format='json')
        self.assertEqual(response.status_code, 400)
        foreign = self._auth_profile(project=self.other_project)
        response = self.client.patch(self._detail_url(suite), {'auth_profile': foreign.id},
                                     format='json')
        self.assertEqual(response.status_code, 400)
        suite.refresh_from_db()
        self.assertEqual(suite.environment, '')
        self.assertIsNone(suite.auth_profile_id)

    def test_delete_suite(self):
        suite = self._suite()
        response = self.client.delete(self._detail_url(suite))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(TestSuite.objects.filter(pk=suite.id).exists())
        self.assertEqual(self.client.get(self._detail_url(suite)).status_code, 404)


class SuitePermissionApiTest(SuiteApiBase):
    """项目成员鉴权：非成员 403，不存在 404（与既有用例 API 同口径）。"""

    def setUp(self):
        super().setUp()
        self.foreign_suite = self._suite('外部集', project=self.other_project)
        self.foreign_case = self._case('外部用例', project=self.other_project)

    def test_list_and_create_require_membership(self):
        self.client.force_authenticate(user=self.stranger)
        self.assertEqual(self.client.get(self.list_url).status_code, 403)
        response = self.client.post(self.list_url, {'name': '越权集'}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertFalse(TestSuite.objects.filter(name='越权集').exists())

    def test_project_not_found_404(self):
        self.assertEqual(
            self.client.get('/api/v1/ui/projects/999999/suites/').status_code, 404)
        self.assertEqual(
            self.client.post('/api/v1/ui/projects/999999/suites/', {'name': '集'},
                             format='json').status_code, 404)

    def test_foreign_suite_all_verbs_403(self):
        suite = self.foreign_suite
        requests = [
            ('get', self._detail_url(suite), None),
            ('patch', self._detail_url(suite), {'name': '改名'}),
            ('delete', self._detail_url(suite), None),
            ('post', self._cases_url(suite), {'case_ids': [self.foreign_case.id]}),
            ('delete', self._member_url(suite, self.foreign_case), None),
            ('post', self._run_url(suite), {'host': HOST}),
            ('get', f'/api/v1/ui/suites/{suite.id}/runs/', None),
        ]
        for method, url, body in requests:
            response = getattr(self.client, method)(url, body, format='json') \
                if body is not None else getattr(self.client, method)(url)
            self.assertEqual(response.status_code, 403, f'{method} {url} 应 403')
        suite.refresh_from_db()
        self.assertEqual(suite.name, '外部集')

    def test_missing_suite_404(self):
        self.assertEqual(self.client.get('/api/v1/ui/suites/999999/').status_code, 404)
        self.assertEqual(
            self.client.post('/api/v1/ui/suites/999999/cases/', {'case_ids': [1]},
                             format='json').status_code, 404)
        self.assertEqual(
            self.client.post('/api/v1/ui/suites/999999/run/', {'host': HOST},
                             format='json').status_code, 404)
        self.assertEqual(self.client.get('/api/v1/ui/suites/999999/runs/').status_code, 404)

    def test_project_member_can_access(self):
        suite = self._suite('成员可读')
        self.project.members.add(self.stranger)
        self.client.force_authenticate(user=self.stranger)
        self.assertEqual(self.client.get(self._detail_url(suite)).status_code, 200)
        self.assertEqual(self.client.get(self.list_url).status_code, 200)

    def test_suite_run_detail_permission_and_404(self):
        suite_run = SuiteRun.objects.create(suite=self.foreign_suite, run_no=1, total=0)
        url = f'/api/v1/ui/suite-runs/{suite_run.id}/'
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.get('/api/v1/ui/suite-runs/999999/').status_code, 404)
        self.client.force_authenticate(user=self.stranger)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['suite'], self.foreign_suite.id)


class SuiteMembersApiTest(SuiteApiBase):
    """A-4/A-5：成员批量添加（幂等/校验）与移除（历史保留）。"""

    def setUp(self):
        super().setUp()
        self.suite = self._suite()
        self.case1 = self._case('用例一')
        self.case2 = self._case('用例二')
        self.case3 = self._case('用例三')

    def test_add_members_and_echo(self):
        response = self.client.post(self._cases_url(self.suite),
                                    {'case_ids': [self.case1.id, self.case2.id]},
                                    format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data'], {'added': 2, 'skipped': 0})
        self.assertEqual(SuiteCase.objects.filter(suite=self.suite).count(), 2)
        self.assertEqual(
            SuiteCase.objects.get(suite=self.suite, case=self.case1).created_by_id,
            self.user.id)

    def test_add_members_idempotent(self):
        self.client.post(self._cases_url(self.suite),
                         {'case_ids': [self.case1.id, self.case2.id]}, format='json')
        response = self.client.post(
            self._cases_url(self.suite),
            {'case_ids': [self.case1.id, self.case2.id, self.case3.id]}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data'], {'added': 1, 'skipped': 2})
        self.assertEqual(SuiteCase.objects.filter(suite=self.suite).count(), 3)
        # 同一 case_ids 重复提交（含重复元素）仍幂等
        response = self.client.post(self._cases_url(self.suite),
                                    {'case_ids': [self.case1.id, self.case1.id]},
                                    format='json')
        self.assertEqual(response.data['data'], {'added': 0, 'skipped': 1})

    def test_add_members_rejects_unknown_case(self):
        response = self.client.post(self._cases_url(self.suite),
                                    {'case_ids': [self.case1.id, 999999]}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('999999', response.data['message'])
        self.assertEqual(SuiteCase.objects.filter(suite=self.suite).count(), 0)

    def test_add_members_rejects_cross_project_case(self):
        foreign = self._case('外部用例', project=self.other_project)
        response = self.client.post(self._cases_url(self.suite),
                                    {'case_ids': [foreign.id]}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('不存在或不属于本项目', response.data['message'])
        self.assertEqual(SuiteCase.objects.filter(suite=self.suite).count(), 0)

    def test_add_members_rejects_temp_case(self):
        temp = self._case('_dryrun_s9', is_temp=True)
        response = self.client.post(self._cases_url(self.suite),
                                    {'case_ids': [temp.id]}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '试跑临时用例不能加入测试集')
        self.assertEqual(SuiteCase.objects.filter(suite=self.suite).count(), 0)

    def test_add_members_payload_validation(self):
        for body in ({}, {'case_ids': 'abc'}, {'case_ids': [True]}, {'case_ids': ['x']},
                     {'case_ids': []}):
            response = self.client.post(self._cases_url(self.suite), body, format='json')
            self.assertEqual(response.status_code, 400, f'应拒收: {body}')
        # 整包不是对象（JSON 数组）同样 400，不 500
        response = self.client.post(self._cases_url(self.suite), [self.case1.id],
                                    format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(SuiteCase.objects.filter(suite=self.suite).count(), 0)

    def test_remove_member(self):
        SuiteCase.objects.create(suite=self.suite, case=self.case1)
        response = self.client.delete(self._member_url(self.suite, self.case1))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            SuiteCase.objects.filter(suite=self.suite, case=self.case1).exists())
        # 非成员再移除 → 404
        again = self.client.delete(self._member_url(self.suite, self.case1))
        self.assertEqual(again.status_code, 404)

    def test_remove_member_keeps_history(self):
        """移除成员不影响历史 SuiteRun 与已产生报告（A-5 约束）。"""
        SuiteCase.objects.create(suite=self.suite, case=self.case1)
        suite_run = SuiteRun.objects.create(
            suite=self.suite, run_no=1, total=1, status='success', pass_count=1)
        report = TestReport.objects.create(
            project=self.project, case=self.case1, host=HOST, status='success',
            suite_run=suite_run)

        response = self.client.delete(self._member_url(self.suite, self.case1))
        self.assertEqual(response.status_code, 200)

        suite_run.refresh_from_db()
        self.assertEqual(suite_run.total, 1)
        self.assertEqual(suite_run.status, 'success')
        report.refresh_from_db()
        self.assertEqual(report.suite_run_id, suite_run.id)
        self.assertEqual(self.client.get(self._detail_url(self.suite)).data['data']['cases'], [])

    def test_members_require_suite_and_case_permission(self):
        """成员端点同样受测试集所属项目的成员鉴权保护（跨项目 403）。"""
        self.client.force_authenticate(user=self.stranger)
        response = self.client.post(self._cases_url(self.suite),
                                    {'case_ids': [self.case1.id]}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(SuiteCase.objects.filter(suite=self.suite).count(), 0)


class SuiteListAnnotationApiTest(SuiteApiBase):
    """A-1：列表分页 + case_count/最近一轮运行注解，且不随行数增长产生 N+1。"""

    def test_list_annotations(self):
        now = timezone.now()
        suite = self._suite('注解集')
        SuiteCase.objects.create(suite=suite, case=self._case('一'))
        SuiteCase.objects.create(suite=suite, case=self._case('二'))
        SuiteRun.objects.create(suite=suite, run_no=1, status='success',
                                started_at=now - timedelta(minutes=5))
        latest = SuiteRun.objects.create(suite=suite, run_no=2, status='running',
                                         started_at=now)
        empty = self._suite('空集')

        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        rows = {row['id']: row for row in response.data['data']['results']}
        self.assertEqual(response.data['data']['total'], 2)
        self.assertEqual(rows[suite.id]['case_count'], 2)
        self.assertEqual(rows[suite.id]['last_run_status'], 'running')
        self.assertEqual(rows[suite.id]['last_run_id'], latest.id)
        # SerializerMethodField 原样透出注解值（datetime），JSON 渲染后为 ISO 8601
        self.assertEqual(rows[suite.id]['last_run_at'], latest.started_at)
        # 线上形态（JSON 渲染后）核对 last_run_at 为可读字符串
        payload = json.loads(response.content)
        wire_row = {row['id']: row for row in payload['data']['results']}[suite.id]
        self.assertIsInstance(wire_row['last_run_at'], str)
        self.assertEqual(rows[empty.id]['case_count'], 0)
        self.assertIsNone(rows[empty.id]['last_run_status'])
        self.assertIsNone(rows[empty.id]['last_run_id'])
        self.assertIsNone(rows[empty.id]['last_run_at'])

    def test_list_pagination_and_order(self):
        suites = [self._suite(f'集{i}') for i in range(3)]
        response = self.client.get(f'{self.list_url}?page=1&page_size=2')
        data = response.data['data']
        self.assertEqual(data['total'], 3)
        self.assertEqual([row['id'] for row in data['results']],
                         [suites[2].id, suites[1].id])  # 新建在前
        response = self.client.get(f'{self.list_url}?page=2&page_size=2')
        self.assertEqual([row['id'] for row in response.data['data']['results']],
                         [suites[0].id])
        # 非法分页参数回退默认，不 500
        self.assertEqual(self.client.get(f'{self.list_url}?page=abc').status_code, 200)

    def test_list_keyword_and_purpose_filters(self):
        smoke = self._suite('登录冒烟集', purpose_tag='smoke')
        regression = self._suite('下单回归集', purpose_tag='regression')

        response = self.client.get(f'{self.list_url}?keyword=登录')
        names = [row['name'] for row in response.data['data']['results']]
        self.assertEqual(names, ['登录冒烟集'])

        response = self.client.get(f'{self.list_url}?purpose_tag=regression')
        ids = [row['id'] for row in response.data['data']['results']]
        self.assertEqual(ids, [regression.id])

        # 关键词 + 目的标签组合；非法标签忽略过滤
        response = self.client.get(
            f'{self.list_url}?keyword=集&purpose_tag=smoke')
        ids = [row['id'] for row in response.data['data']['results']]
        self.assertEqual(ids, [smoke.id])
        response = self.client.get(f'{self.list_url}?purpose_tag=not-a-tag')
        self.assertEqual(response.data['data']['total'], 2)

    def test_list_avoids_per_row_queries(self):
        """行数从 1 增到 4（含成员与运行）时查询数不变：注解已消除 N+1。"""
        first = self._suite('基线集')
        SuiteCase.objects.create(suite=first, case=self._case('基线用例'))
        SuiteRun.objects.create(suite=first, run_no=1, status='success')
        with CaptureQueriesContext(connection) as baseline:
            self.client.get(self.list_url)
        for i in range(3):
            suite = self._suite(f'扩展集{i}')
            SuiteCase.objects.create(suite=suite, case=self._case(f'扩展用例{i}'))
            SuiteRun.objects.create(suite=suite, run_no=1, status='failed')
        with CaptureQueriesContext(connection) as grown:
            self.client.get(self.list_url)
        self.assertEqual(len(grown), len(baseline))
        self.assertLessEqual(len(baseline), 4)


class SuiteEstimateApiTest(SuiteApiBase):
    """AC3 预计耗时：历史成功报告耗时累加；无历史不编造（null）。"""

    def _estimate_url(self, suite):
        return f'/api/v1/ui/suites/{suite.id}/estimate/'

    def test_estimate_sums_latest_success_durations(self):
        suite = self._suite()
        case1 = self._case('用例一')
        case2 = self._case('用例二')
        SuiteCase.objects.create(suite=suite, case=case1)
        SuiteCase.objects.create(suite=suite, case=case2)
        start = timezone.now() - timedelta(seconds=7)
        TestReport.objects.create(
            project=self.project, case=case1, host=HOST, status='success',
            started_at=start, finished_at=start + timedelta(seconds=4))
        # 更早的一次成功不参与（取最新）
        TestReport.objects.create(
            project=self.project, case=case1, host=HOST, status='success',
            started_at=start - timedelta(seconds=30),
            finished_at=start - timedelta(seconds=25))

        data = self.client.get(self._estimate_url(suite)).data['data']

        self.assertEqual(data['total'], 2)
        self.assertEqual(data['sampled'], 1)
        self.assertEqual(data['estimated_seconds'], 4)

    def test_estimate_without_history_is_null(self):
        suite = self._suite()
        case = self._case()
        SuiteCase.objects.create(suite=suite, case=case)

        data = self.client.get(self._estimate_url(suite)).data['data']

        self.assertEqual(data['total'], 1)
        self.assertEqual(data['sampled'], 0)
        self.assertIsNone(data['estimated_seconds'])

    def test_estimate_permission(self):
        suite = self._suite(project=self.other_project)
        self.client.force_authenticate(user=self.user)

        response = self.client.get(self._estimate_url(suite))

        self.assertEqual(response.status_code, 403)
