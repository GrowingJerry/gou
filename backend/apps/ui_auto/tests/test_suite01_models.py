"""US-SUITE-01 数据模型测试：唯一约束、默认值、删除级联与报告解绑口径。

覆盖：TestSuite(project,name) 唯一（跨项目同名放行）；SuiteRun(suite,run_no) 唯一；
SuiteCase(suite,case) 唯一；TestReport.suite_run 默认 NULL；删除 Suite →
SuiteRun 级联删 → TestReport.suite_run 置 NULL 且报告本体保留；SuiteCase 级联删。
"""
import shutil
import tempfile

from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings

from apps.core.models import Project
from apps.ui_auto.models import SuiteCase, SuiteRun, TestReport, TestSuite
from apps.ui_auto.models import TestCase as UiTestCase

HOST = 'https://example.com'

# 项目创建信号会预建 clients/client_<id>/，重定向临时目录避免污染仓库运行目录
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_suite01_models_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class SuiteModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='suite_models', password='12345')
        self.project = Project.objects.create(name='模型项目', owner=self.user)
        self.other_project = Project.objects.create(name='另一项目', owner=self.user)

    def test_suite_name_unique_within_project(self):
        """项目内同名 → IntegrityError；跨项目同名放行。"""
        TestSuite.objects.create(project=self.project, name='冒烟集')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                TestSuite.objects.create(project=self.project, name='冒烟集')
        other = TestSuite.objects.create(project=self.other_project, name='冒烟集')
        self.assertEqual(other.name, '冒烟集')

    def test_suite_defaults(self):
        suite = TestSuite.objects.create(project=self.project, name='默认集')
        self.assertEqual(suite.purpose_tag, 'custom')
        self.assertEqual(suite.environment, '')
        self.assertIsNone(suite.auth_profile_id)
        self.assertIsNone(suite.created_by_id)

    def test_suite_run_no_unique_within_suite(self):
        suite = TestSuite.objects.create(project=self.project, name='轮次集')
        SuiteRun.objects.create(suite=suite, run_no=1)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SuiteRun.objects.create(suite=suite, run_no=1)
        other = TestSuite.objects.create(project=self.project, name='另一轮次集')
        self.assertEqual(SuiteRun.objects.create(suite=other, run_no=1).run_no, 1)

    def test_suite_case_unique(self):
        suite = TestSuite.objects.create(project=self.project, name='成员集')
        case = UiTestCase.objects.create(project=self.project, name='用例', created_by=self.user)
        SuiteCase.objects.create(suite=suite, case=case)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                SuiteCase.objects.create(suite=suite, case=case)

    def test_suite_run_defaults(self):
        suite = TestSuite.objects.create(project=self.project, name='默认轮次集')
        suite_run = SuiteRun.objects.create(suite=suite, run_no=1)
        self.assertEqual(suite_run.status, 'queued')
        self.assertEqual(suite_run.total, 0)
        self.assertEqual(suite_run.pass_rate, 0.0)
        self.assertEqual(suite_run.duration, 0)
        self.assertEqual(suite_run.trigger_source, 'single')
        self.assertIsNone(suite_run.plan_run_id)
        self.assertIsNone(suite_run.started_at)
        self.assertIsNone(suite_run.finished_at)

    def test_report_suite_run_nullable_default(self):
        """存量/单条执行报告不挂集运行：suite_run_id 默认 NULL。"""
        case = UiTestCase.objects.create(project=self.project, name='单跑用例', created_by=self.user)
        report = TestReport.objects.create(project=self.project, case=case, host=HOST)
        self.assertIsNone(report.suite_run_id)
        self.assertEqual(report.status, 'queued')

    def test_delete_suite_cascades_runs_and_nulls_reports(self):
        """删除测试集：SuiteCase/SuiteRun 级联删，TestReport.suite_run 置 NULL 保留历史。"""
        suite = TestSuite.objects.create(project=self.project, name='待删集')
        case = UiTestCase.objects.create(project=self.project, name='成员用例', created_by=self.user)
        SuiteCase.objects.create(suite=suite, case=case)
        suite_run = SuiteRun.objects.create(suite=suite, run_no=1, total=1, status='success')
        report = TestReport.objects.create(
            project=self.project, case=case, host=HOST, status='success', suite_run=suite_run)

        suite.delete()

        self.assertFalse(SuiteCase.objects.filter(suite_id=suite.id).exists())
        self.assertFalse(SuiteRun.objects.filter(pk=suite_run.id).exists())
        report.refresh_from_db()
        self.assertIsNone(report.suite_run_id)
        self.assertEqual(report.status, 'success')
        self.assertTrue(TestReport.objects.filter(pk=report.id).exists())
