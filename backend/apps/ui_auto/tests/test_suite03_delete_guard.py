"""US-SUITE-03 测试集删除保护：归档感知阻断契约（R-3 接口预留）。

Plan/PlanStage 表属 P3，当前 guard 恒放行；本模块用 monkeypatch 注入阻断项，
证明「409 + 计划清单」链路、历史保留与权限口径，P3 建表后只需替换 guard 查询体。
"""
import shutil
import tempfile
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import SuiteRun, TestReport, TestSuite
from apps.ui_auto.services import suite_guard

_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_suite03_guard_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class SuiteDeleteGuardTest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='suite03_guard', password='12345')
        self.stranger = User.objects.create_user(username='suite03_other', password='12345')
        self.project = Project.objects.create(name='删除保护项目', owner=self.user)
        self.client.force_authenticate(user=self.user)
        self.suite = TestSuite.objects.create(
            project=self.project, name='受保护集', created_by=self.user)
        self.url = f'/api/v1/ui/suites/{self.suite.id}/'

    def test_no_reference_allows_delete(self):
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(TestSuite.objects.filter(id=self.suite.id).exists())

    def test_blocked_by_active_plan_returns_409(self):
        plans = [{'plan_id': 7, 'plan_name': '每日回归', 'status': 'active'}]
        with mock.patch.object(suite_guard, 'find_blocking_plans', return_value=plans):
            with mock.patch('apps.ui_auto.suite_views.find_blocking_plans',
                            return_value=plans):
                response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 409)
        body = response.json()
        self.assertEqual(body['code'], 409)
        self.assertEqual(body['data']['blocking_plans'], plans)
        self.assertIn('archive_url', body['data'])
        # 阻断时不得删除
        self.assertTrue(TestSuite.objects.filter(id=self.suite.id).exists())

    def test_archived_only_allows_delete(self):
        # archived 引用不在阻断集合内 → guard 返回空 → 放行
        with mock.patch('apps.ui_auto.suite_views.find_blocking_plans', return_value=[]):
            response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(TestSuite.objects.filter(id=self.suite.id).exists())

    def test_history_reports_survive_delete(self):
        run = SuiteRun.objects.create(suite=self.suite, run_no=1, status='success')
        report = TestReport.objects.create(
            project=self.project, suite_run=run, status='success',
            started_at=timezone.now(), finished_at=timezone.now())
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 200)
        report.refresh_from_db()
        self.assertIsNone(report.suite_run_id)
        self.assertFalse(SuiteRun.objects.filter(id=run.id).exists())

    def test_non_member_cannot_delete(self):
        self.client.force_authenticate(user=self.stranger)
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(TestSuite.objects.filter(id=self.suite.id).exists())

    def test_missing_suite_returns_404(self):
        response = self.client.delete('/api/v1/ui/suites/999999/')
        self.assertEqual(response.status_code, 404)
