import shutil
import tempfile
from pathlib import Path

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import (
    PlanRun,
    SuiteRun,
    TestCase as UiTestCase,
    TestPlan,
    TestReport,
    TestSuite,
)


class ReportAggregateTest(TestCase):
    """#115 报告中心三源聚合端点（单用例 / 测试集 / 测试计划）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='agguser', password='12345')
        self.other = User.objects.create_user(username='aggother', password='12345')
        self.project = Project.objects.create(name='Agg Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='登录回归', created_by=self.user)
        self.report = TestReport.objects.create(
            project=self.project, case=self.case,
            host='https://a.example.com', status='success',
            total=10, passed=10, failed=0,
        )
        self.suite = TestSuite.objects.create(
            project=self.project, name='冒烟集', environment='https://a.example.com',
            created_by=self.user)
        self.suite_run = SuiteRun.objects.create(
            suite=self.suite, run_no=1, status='partial',
            total=5, pass_count=4, fail_count=1, pass_rate=80.0,
            created_by=self.user)
        self.plan = TestPlan.objects.create(
            project=self.project, name='nightly计划', status='active',
            created_by=self.user)
        self.plan_run = PlanRun.objects.create(
            plan=self.plan, run_no=2, status='failed', trigger_by=self.user)
        # 计划行通过率数据源：阶段 1 跨轮按用例合并（与计划报告同口径）。
        # 真实形态：原轮全量 5 例（2 过 3 败），重试只跑 3 个失败子集（1 过 2 败），
        # 合并后 total=5/passed=3/failed=2/60%。
        self.stage_cases = [
            UiTestCase.objects.create(
                project=self.project, name=f'阶段用例{i}', created_by=self.user)
            for i in range(1, 6)
        ]
        plan_stage_run = SuiteRun.objects.create(
            suite=self.suite, run_no=2, status='failed',
            total=5, pass_count=2, fail_count=3, pass_rate=40.0,
            trigger_source='plan', plan_run_id=self.plan_run.id, stage_no=1,
            created_by=self.user)
        for i, case in enumerate(self.stage_cases):
            TestReport.objects.create(
                project=self.project, case=case, suite_run=plan_stage_run,
                host='https://a.example.com',
                status='success' if i < 2 else 'failed')
        self.plan_stage_run = SuiteRun.objects.create(
            suite=self.suite, run_no=3, status='partial',
            total=3, pass_count=1, fail_count=2, pass_rate=33.33,
            trigger_source='retry', plan_run_id=self.plan_run.id, stage_no=1,
            created_by=self.user)
        for i, case in enumerate(self.stage_cases[2:]):
            TestReport.objects.create(
                project=self.project, case=case, suite_run=self.plan_stage_run,
                host='https://a.example.com',
                status='success' if i == 0 else 'failed')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.url = f'/api/v1/ui/projects/{self.project.id}/reports/aggregate/'

    def test_all_three_sources_mixed(self):
        """type=all 三源混排：total=13（9 用例 + 3 集轮次 + 1 计划），名称带轮次，直达链接按源区分"""
        response = self.client.get(self.url, {'page_size': 100})
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['total'], 13)
        types = [row['type'] for row in data['results']]
        self.assertEqual(types.count('case'), 9)
        self.assertEqual(types.count('suite'), 3)
        self.assertEqual(types.count('plan'), 1)
        case_row = next(row for row in data['results']
                        if row['type'] == 'case' and row['id'] == self.report.id)
        self.assertEqual(case_row['name'], '登录回归')
        self.assertEqual(case_row['url'],
                         f'/ui-auto/projects/{self.project.id}/reports/{self.report.id}/detail')
        suite_row = next(row for row in data['results']
                         if row['type'] == 'suite' and row['id'] == self.suite_run.id)
        self.assertEqual(suite_row['name'], '冒烟集·第1轮')
        self.assertEqual(suite_row['url'],
                         f'/ui-auto/projects/{self.project.id}/suites/{self.suite.id}/runs/{self.suite_run.id}')
        plan_row = next(row for row in data['results'] if row['type'] == 'plan')
        self.assertEqual(plan_row['name'], 'nightly计划·第2次')
        self.assertEqual(plan_row['url'],
                         f'/ui-auto/projects/{self.project.id}/plans/{self.plan.id}/runs/{self.plan_run.id}/report')

    def test_plan_row_merges_retry_subset(self):
        """计划行=各阶段按用例跨轮合并（重试只跑失败子集，合并后仍是全集口径）"""
        response = self.client.get(self.url, {'type': 'plan'})
        row = response.data['data']['results'][0]
        self.assertEqual(row['total'], 5)
        self.assertEqual(row['passed'], 3)
        self.assertEqual(row['failed'], 2)
        self.assertEqual(row['pass_rate'], 60.0)

    def test_plan_row_retry_still_failed_regression(self):
        """回归：重试子集仍失败时，计划行与计划报告合并口径一致（评审 P1）。

        原轮 2 例 1 过 1 败 → 重试只跑 1 个失败例仍败：正确口径 2/1/1/50%；
        修复前只取最新一轮 SuiteRun 聚合，会错成 1/0/1/0%。
        """
        plan = TestPlan.objects.create(
            project=self.project, name='retry计划', status='active',
            created_by=self.user)
        plan_run = PlanRun.objects.create(
            plan=plan, run_no=1, status='failed', trigger_by=self.user)
        case_a = UiTestCase.objects.create(
            project=self.project, name='重试用例A', created_by=self.user)
        case_b = UiTestCase.objects.create(
            project=self.project, name='重试用例B', created_by=self.user)
        origin = SuiteRun.objects.create(
            suite=self.suite, run_no=4, status='partial',
            total=2, pass_count=1, fail_count=1, pass_rate=50.0,
            trigger_source='plan', plan_run_id=plan_run.id, stage_no=1,
            created_by=self.user)
        TestReport.objects.create(
            project=self.project, case=case_a, suite_run=origin, status='success')
        TestReport.objects.create(
            project=self.project, case=case_b, suite_run=origin, status='failed')
        retry = SuiteRun.objects.create(
            suite=self.suite, run_no=5, status='failed',
            total=1, pass_count=0, fail_count=1, pass_rate=0.0,
            trigger_source='retry', plan_run_id=plan_run.id, stage_no=1,
            created_by=self.user)
        TestReport.objects.create(
            project=self.project, case=case_b, suite_run=retry, status='failed')

        response = self.client.get(self.url, {'type': 'plan', 'keyword': 'retry'})
        row = response.data['data']['results'][0]
        self.assertEqual(row['total'], 2)
        self.assertEqual(row['passed'], 1)
        self.assertEqual(row['failed'], 1)
        self.assertEqual(row['pass_rate'], 50.0)

    def test_type_filter(self):
        """type=case/suite/plan 各取一源；非法 type 400"""
        expected = {'case': 9, 'suite': 3, 'plan': 1}
        for report_type, count in expected.items():
            response = self.client.get(self.url, {'type': report_type})
            self.assertEqual(response.status_code, 200)
            data = response.data['data']
            self.assertEqual(data['total'], count)
            self.assertTrue(all(row['type'] == report_type for row in data['results']))
        response = self.client.get(self.url, {'type': 'bogus'})
        self.assertEqual(response.status_code, 400)

    def test_keyword_matches_three_sources(self):
        """keyword 分别命中三源名称"""
        response = self.client.get(self.url, {'keyword': '登录'})
        self.assertEqual(response.data['data']['total'], 1)
        self.assertEqual(response.data['data']['results'][0]['type'], 'case')
        response = self.client.get(self.url, {'keyword': '冒烟'})
        self.assertEqual(response.data['data']['total'], 3)
        self.assertEqual(response.data['data']['results'][0]['type'], 'suite')
        response = self.client.get(self.url, {'keyword': 'nightly'})
        self.assertEqual(response.data['data']['total'], 1)
        self.assertEqual(response.data['data']['results'][0]['type'], 'plan')
        response = self.client.get(self.url, {'keyword': '不存在'})
        self.assertEqual(response.data['data']['total'], 0)

    def test_ordering_time_desc(self):
        """时间倒序：人为调整 created_at 后最新者排前"""
        base = timezone.now()
        TestReport.objects.filter(id=self.report.id).update(created_at=base)
        SuiteRun.objects.filter(id=self.suite_run.id).update(
            created_at=base + timezone.timedelta(minutes=1))
        response = self.client.get(self.url)
        results = response.data['data']['results']
        self.assertEqual(results[0]['type'], 'suite')
        self.assertEqual(results[0]['id'], self.suite_run.id)

    def test_pagination(self):
        """分页切片在归并后生效"""
        response = self.client.get(self.url, {'page': 2, 'page_size': 2})
        data = response.data['data']
        self.assertEqual(data['total'], 13)
        self.assertEqual(len(data['results']), 2)
        response = self.client.get(self.url, {'page': 3, 'page_size': 2})
        self.assertEqual(len(response.data['data']['results']), 2)

    def test_project_without_suite_and_plan(self):
        """无集/计划数据的项目：仅单用例行（兼容现状）"""
        empty_project = Project.objects.create(name='Empty', owner=self.user)
        UiTestCase.objects.create(
            project=empty_project, name='孤立用例', created_by=self.user)
        response = self.client.get(
            f'/api/v1/ui/projects/{empty_project.id}/reports/aggregate/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['total'], 0)

    def test_other_user_forbidden(self):
        """非项目成员 403"""
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)

    def test_unauthenticated(self):
        """未登录 403（DRF 口径）"""
        response = APIClient().get(self.url)
        self.assertEqual(response.status_code, 403)


class ReportFailScreenshotTest(TestCase):
    """#116 失败截图端点安全组（#96 同款防护：权限 + 白名单 + 越界）。"""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix='shot_test_')
        self.user = User.objects.create_user(username='shotuser', password='12345')
        self.other = User.objects.create_user(username='shotother', password='12345')
        self.project = Project.objects.create(name='Shot Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='Shot Case', created_by=self.user)
        self.report = TestReport.objects.create(
            project=self.project, case=self.case, host='https://a.example.com',
            status='failed', total=1, passed=0, failed=1,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        # 端点按 settings.BASE_DIR 定位截图目录，隔离到临时目录
        self.shot_dir = (Path(self._tmp) / 'client_runtime' / 'reports'
                         / f'run_{self.report.id}' / 'screenshots')
        self.shot_dir.mkdir(parents=True)
        (self.shot_dir / 'fail_001.png').write_bytes(b'\x89PNG\r\n\x1a\nfake')

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _url(self, name):
        return f'/api/v1/ui/reports/{self.report.id}/screenshot/{name}/'

    def test_valid_filename_ok(self):
        """合法文件名 200 + image/png 原样返回"""
        with self.settings(BASE_DIR=self._tmp):
            response = self.client.get(self._url('fail_001.png'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertEqual(b''.join(response.streaming_content), b'\x89PNG\r\n\x1a\nfake')

    def test_missing_file_404(self):
        with self.settings(BASE_DIR=self._tmp):
            response = self.client.get(self._url('not_exist.png'))
        self.assertEqual(response.status_code, 404)

    def test_dotdot_rejected_400(self):
        """路径穿越（..）白名单拒绝 400"""
        with self.settings(BASE_DIR=self._tmp):
            response = self.client.get(self._url('..'))
            self.assertEqual(response.status_code, 400)
            response = self.client.get(self._url('a..b.png'))
            self.assertEqual(response.status_code, 400)

    def test_non_ascii_rejected_400(self):
        """中文文件名白名单拒绝（re.ASCII）"""
        with self.settings(BASE_DIR=self._tmp):
            response = self.client.get(self._url('截图.png'))
        self.assertEqual(response.status_code, 400)

    def test_other_user_forbidden(self):
        """非项目成员 403（先于文件系统检查）"""
        self.client.force_authenticate(user=self.other)
        with self.settings(BASE_DIR=self._tmp):
            response = self.client.get(self._url('fail_001.png'))
        self.assertEqual(response.status_code, 403)

    def test_unauthenticated(self):
        response = APIClient().get(self._url('fail_001.png'))
        self.assertEqual(response.status_code, 403)

    def test_report_not_found(self):
        response = self.client.get('/api/v1/ui/reports/999999/screenshot/fail_001.png/')
        self.assertEqual(response.status_code, 404)
