from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import Element, ProjectConfig, TestCase as UiTestCase, TestReport


class ProjectConfigModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user, created_by=self.user)

    def test_project_config_created_with_project(self):
        """测试项目创建后自动创建 ProjectConfig（ui_auto/signals.py 的 post_save 实现）"""
        config = ProjectConfig.objects.filter(project=self.project).first()
        self.assertIsNotNone(config)
        self.assertEqual(config.max_concurrency, 5)

    def test_clients_dir_created_with_project(self):
        """项目创建后自动创建 clients/client_<id>/cases/ 目录（P4-L1 验收口径）"""
        import shutil
        from pathlib import Path
        from django.conf import settings
        cases_dir = Path(settings.CLIENT_ROOT) / f'client_{self.project.id}' / 'cases'
        self.assertTrue(cases_dir.is_dir())
        shutil.rmtree(cases_dir.parent, ignore_errors=True)  # 清理测试残留（dev 库目录）


class TestCaseModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user, created_by=self.user)

    def test_create_testcase(self):
        """测试创建用例"""
        case = UiTestCase.objects.create(
            project=self.project,
            name='Login Test',
            script_name='login_test.py',
            retry_counts=2,
            join_concurrency=True,
            join_monitor=False
        )
        self.assertEqual(case.name, 'Login Test')
        self.assertEqual(case.retry_counts, 2)
        self.assertTrue(case.join_concurrency)


class ElementModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user, created_by=self.user)

    def test_create_element(self):
        """测试创建元素"""
        element = Element.objects.create(
            project=self.project,
            name='Login Button',
            page='Login Page',
            method='xpath',
            value='//button[@id="login"]',
            tag_html='<button id="login">Login</button>',
            elem_index=0
        )
        self.assertEqual(element.name, 'Login Button')
        self.assertEqual(element.method, 'xpath')
        self.assertEqual(element.value, '//button[@id="login"]')


class TestReportModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user, created_by=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='Login Test')

    def test_create_report(self):
        """测试创建报告"""
        report = TestReport.objects.create(
            project=self.project,
            case=self.case,
            host='https://example.com',
            status='queued',
            total=10,
            passed=8,
            failed=2
        )
        self.assertEqual(report.status, 'queued')
        self.assertEqual(report.total, 10)
        self.assertEqual(report.passed, 8)

    def test_report_case_delete_set_null(self):
        """测试删除用例时报告保留（SET_NULL）"""
        report = TestReport.objects.create(
            project=self.project,
            case=self.case,
            host='https://example.com',
            status='success'
        )
        self.case.delete()
        report.refresh_from_db()
        self.assertIsNone(report.case)  # 用例删除，报告保留且 case 置 NULL
        self.assertEqual(TestReport.objects.count(), 1)  # 报告仍然存在
