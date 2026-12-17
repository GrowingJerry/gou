"""US-GUIDE-01 判定数据面测试：既有列表端点的 created_by / status 过滤参数。

引导区四步判定全部消费既有端点（零新接口）。步骤②依赖用例列表按
`created_by=me` 过滤，步骤③④依赖 SuiteRun 列表按 `created_by` + `status`
过滤；本文件验证参数语义、用户隔离与非法入参口径。
"""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import SuiteRun, TestSuite
from apps.ui_auto.models import TestCase as UiTestCase


class GuideFilterBase(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='guide_owner', password='12345')
        self.other = User.objects.create_user(username='guide_other', password='12345')
        self.project = Project.objects.create(name='引导项目', owner=self.user)
        self.client.force_authenticate(user=self.user)

    def _case(self, name, user):
        return UiTestCase.objects.create(
            project=self.project, name=name, created_by=user)

    def _suite(self, name='冒烟集'):
        return TestSuite.objects.create(
            project=self.project, name=name, created_by=self.user)

    def _run(self, suite, run_no, user, status='success'):
        return SuiteRun.objects.create(
            suite=suite, run_no=run_no, status=status, total=1,
            pass_count=1 if status == 'success' else 0,
            fail_count=1 if status == 'failed' else 0,
            created_by=user)


class CaseCreatedByFilterTests(GuideFilterBase):
    """步骤②：当前用户 created_by 用例数 > 0（试跑临时用例不计）。"""

    def test_created_by_me_filters_and_reports_total(self):
        self._case('我的用例', self.user)
        self._case('他人用例', self.other)
        url = f'/api/v1/ui/projects/{self.project.id}/cases/'

        res = self.client.get(url, {'created_by': 'me', 'page_size': 1})

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['data']['total'], 1)
        self.assertEqual(len(res.data['data']['results']), 1)
        self.assertEqual(res.data['data']['results'][0]['name'], '我的用例')

    def test_created_by_explicit_id(self):
        self._case('我的用例', self.user)
        self._case('他人用例', self.other)
        url = f'/api/v1/ui/projects/{self.project.id}/cases/'

        res = self.client.get(url, {'created_by': self.other.id, 'page_size': 1})

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['data']['total'], 1)
        self.assertEqual(res.data['data']['results'][0]['name'], '他人用例')

    def test_empty_result_when_user_has_no_case(self):
        self._case('他人用例', self.other)
        url = f'/api/v1/ui/projects/{self.project.id}/cases/'

        res = self.client.get(url, {'created_by': 'me', 'page_size': 1})

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['data']['total'], 0)
        self.assertEqual(res.data['data']['results'], [])

    def test_temp_case_not_counted(self):
        self._case('他人用例', self.other)
        UiTestCase.objects.create(
            project=self.project, name='试跑临时用例', is_temp=True, created_by=self.user)
        url = f'/api/v1/ui/projects/{self.project.id}/cases/'

        res = self.client.get(url, {'created_by': 'me', 'page_size': 1})

        self.assertEqual(res.data['data']['total'], 0)

    def test_invalid_created_by_returns_400(self):
        url = f'/api/v1/ui/projects/{self.project.id}/cases/'

        res = self.client.get(url, {'created_by': 'not-a-number'})

        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data['code'], 400)


class SuiteRunFilterTests(GuideFilterBase):
    """步骤③④：SuiteRun 列表按 created_by / status 过滤（只加查询参数）。"""

    def setUp(self):
        super().setUp()
        self.suite = self._suite()
        self.url = f'/api/v1/ui/suites/{self.suite.id}/runs/'

    def test_created_by_me_filters_runs(self):
        self._run(self.suite, 1, self.user, status='success')
        self._run(self.suite, 2, self.other, status='failed')

        res = self.client.get(self.url, {'created_by': 'me', 'page_size': 1})

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['data']['total'], 1)
        self.assertEqual(len(res.data['data']['results']), 1)

    def test_status_filter_accepts_comma_list(self):
        self._run(self.suite, 1, self.user, status='queued')
        self._run(self.suite, 2, self.user, status='running')
        self._run(self.suite, 3, self.user, status='success')

        res = self.client.get(
            self.url, {'created_by': 'me', 'status': 'success,failed,partial'})

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['data']['total'], 1)
        self.assertEqual(res.data['data']['results'][0]['status'], 'success')

    def test_created_by_and_status_combined(self):
        self._run(self.suite, 1, self.user, status='success')
        self._run(self.suite, 2, self.other, status='success')
        self._run(self.suite, 3, self.user, status='queued')

        res = self.client.get(
            self.url, {'created_by': 'me', 'status': 'success,failed,partial'})

        self.assertEqual(res.data['data']['total'], 1)

    def test_no_filter_keeps_existing_behaviour(self):
        self._run(self.suite, 1, self.user, status='success')
        self._run(self.suite, 2, self.other, status='failed')

        res = self.client.get(self.url)

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['data']['total'], 2)
        # 默认排序不变：run_no 倒序
        self.assertEqual(
            [row['run_no'] for row in res.data['data']['results']], [2, 1])

    def test_invalid_status_returns_400(self):
        res = self.client.get(self.url, {'status': 'done'})

        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data['code'], 400)

    def test_invalid_created_by_returns_400(self):
        res = self.client.get(self.url, {'created_by': 'me2'})

        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data['code'], 400)
