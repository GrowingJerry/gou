import hashlib
import shutil
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.db import IntegrityError
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import ApiToken, Project
from apps.ui_auto.models import Element, ElementChangeLog
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport


class SelfHealAPITest(TestCase):
    """自愈回写接口（P4-F2）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.element = Element.objects.create(
            project=self.project,
            name='Login Button',
            method='xpath',
            value='//button[@id="login"]',
            tag_html='<button id="login">Login</button>',
            created_by=self.user,
        )

        # 生成 Token
        self.raw_token = 'test-token-123'
        token_hash = hashlib.sha256(self.raw_token.encode()).hexdigest()
        self.api_token = ApiToken.objects.create(
            token_hash=token_hash,
            project=self.project,
            subsystem='ui',
            is_active=True,
            expired_at=timezone.now() + timezone.timedelta(days=90),
        )

        self.client = APIClient()
        self.client.defaults['HTTP_X_CLIENT_TOKEN'] = self.raw_token
        self.url = f'/api/v1/ui/client/elements/{self.element.id}/self-heal/'

    def test_self_heal_success(self):
        """正常自愈回写：元素更新 + 审计记录"""
        data = {'method': 'css selector', 'value': '#login', 'confidence': 0.85, 'run_id': 123}
        response = self.client.post(self.url, data, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['code'], 0)

        self.element.refresh_from_db()
        self.assertEqual(self.element.method, 'css selector')
        self.assertEqual(self.element.value, '#login')

        logs = ElementChangeLog.objects.filter(element=self.element)
        self.assertEqual(logs.count(), 1)
        log = logs.first()
        self.assertEqual(log.old_method, 'xpath')
        self.assertEqual(log.old_value, '//button[@id="login"]')
        self.assertEqual(log.new_method, 'css selector')
        self.assertEqual(log.new_value, '#login')
        self.assertEqual(log.confidence, 0.85)
        self.assertEqual(log.run_id, 123)

    def test_self_heal_missing_fields(self):
        """缺少 method 或 value 返回 400"""
        response = self.client.post(self.url, {'method': 'css selector'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('method 和 value 必填', response.data['message'])

    def test_self_heal_wrong_project(self):
        """Token 对应的项目与元素不匹配返回 403"""
        other_project = Project.objects.create(name='Other Project', owner=self.user)
        other_element = Element.objects.create(
            project=other_project,
            name='Other Button',
            method='id',
            value='other',
            created_by=self.user,
        )
        url = f'/api/v1/ui/client/elements/{other_element.id}/self-heal/'
        data = {'method': 'css selector', 'value': '#other'}
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertIn('无权修改此元素', response.data['message'])

    def test_self_heal_element_not_found(self):
        """元素不存在返回 404"""
        url = '/api/v1/ui/client/elements/99999/self-heal/'
        data = {'method': 'css selector', 'value': '#none'}
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, 404)
        self.assertIn('元素不存在', response.data['message'])

    def test_self_heal_locator_conflict_returns_409_without_writing(self):
        """D4：新定位与同项目既有元素重复 → 409 明确报冲突（不 500、不静默），库不改。"""
        Element.objects.create(
            project=self.project, name='Dup', method='css selector', value='#login-dup')
        response = self.client.post(
            self.url, {'method': 'css selector', 'value': '#login-dup'}, format='json')
        self.assertEqual(response.status_code, 409)
        self.assertIn('自愈回写未采纳', response.data['message'])
        self.element.refresh_from_db()
        self.assertEqual((self.element.method, self.element.value),
                         ('xpath', '//button[@id="login"]'))
        self.assertEqual(self.element.locators_version, 0)
        self.assertFalse(ElementChangeLog.objects.filter(element=self.element).exists())

    def test_self_heal_db_unique_conflict_backstop_returns_409(self):
        """并发竞态兜底：前置查重漏过、DB 唯一约束报错 → 409 且整笔回滚（审计不留）。"""
        with mock.patch.object(Element, 'save',
                               side_effect=IntegrityError('duplicate key')):
            response = self.client.post(
                self.url, {'method': 'css selector', 'value': '#login-race'}, format='json')
        self.assertEqual(response.status_code, 409)
        self.assertIn('自愈回写未采纳', response.data['message'])
        self.assertFalse(ElementChangeLog.objects.filter(element=self.element).exists())
        self.element.refresh_from_db()
        self.assertEqual(self.element.locators_version, 0)

    def test_self_heal_no_token(self):
        """未提供 Token 返回 401"""
        client = APIClient()  # 无 Token 头
        data = {'method': 'css selector', 'value': '#login'}
        response = client.post(self.url, data, format='json')
        self.assertEqual(response.status_code, 401)

    def test_get_client_element_success(self):
        """客户端拉取元素定位信息"""
        response = self.client.get(f'/api/v1/ui/client/elements/{self.element.id}/')
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['method'], 'xpath')
        self.assertEqual(data['value'], '//button[@id="login"]')
        self.assertEqual(data['tag_html'], '<button id="login">Login</button>')

    def test_get_client_element_no_token(self):
        """未提供 Token 拉取返回 401"""
        client = APIClient()
        response = client.get(f'/api/v1/ui/client/elements/{self.element.id}/')
        self.assertEqual(response.status_code, 401)


class ReportResultAPITest(TestCase):
    """执行结果回传接口（P4-H3）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='Login Test', created_by=self.user,
        )
        self.report = TestReport.objects.create(
            project=self.project, case=self.case,
            host='https://example.com', status='running',
        )
        self.raw_token = 'test-token-123'
        token_hash = hashlib.sha256(self.raw_token.encode()).hexdigest()
        self.api_token = ApiToken.objects.create(
            token_hash=token_hash, project=self.project, subsystem='ui',
            is_active=True, expired_at=timezone.now() + timezone.timedelta(days=90),
        )
        self.client = APIClient()
        self.client.defaults['HTTP_X_CLIENT_TOKEN'] = self.raw_token
        self.url = f'/api/v1/ui/client/runs/{self.report.id}/result/'
        self.report_dir = Path(settings.REPORT_ROOT) / f'project_{self.project.id}'

    def tearDown(self):
        if self.report_dir.exists():
            shutil.rmtree(self.report_dir)

    def test_report_result_success(self):
        """正常回传：统计字段更新 + 终态 failed（failed>0）"""
        response = self.client.post(self.url, {'total': 10, 'passed': 8, 'failed': 2}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['code'], 0)
        self.report.refresh_from_db()
        self.assertEqual(self.report.total, 10)
        self.assertEqual(self.report.passed, 8)
        self.assertEqual(self.report.failed, 2)
        self.assertEqual(self.report.status, 'failed')
        self.assertIsNotNone(self.report.finished_at)

    def test_report_result_all_passed(self):
        """全部通过 → success"""
        response = self.client.post(self.url, {'total': 10, 'passed': 10, 'failed': 0}, format='json')
        self.assertEqual(response.status_code, 200)
        self.report.refresh_from_db()
        self.assertEqual(self.report.status, 'success')

    def test_report_result_empty(self):
        """total=0 → failed"""
        response = self.client.post(self.url, {'total': 0, 'passed': 0, 'failed': 0}, format='json')
        self.assertEqual(response.status_code, 200)
        self.report.refresh_from_db()
        self.assertEqual(self.report.status, 'failed')

    def test_report_result_with_html_content(self):
        """带 HTML 内容：落盘 + html_path 更新"""
        html = '<html><body><h1>Test Report</h1></body></html>'
        response = self.client.post(self.url, {
            'total': 1, 'passed': 1, 'failed': 0, 'html_content': html,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.report.refresh_from_db()
        self.assertTrue(self.report.html_path)
        full_path = Path(settings.REPORT_ROOT) / self.report.html_path
        self.assertTrue(full_path.exists())
        self.assertIn('Test Report', full_path.read_text(encoding='utf-8'))

    def test_report_result_large_html_over_2_5mb(self):
        """BUG-027：>2.5MB 的截图密集型 HTML 报告可回传（默认上限 2.5MB 曾致 400 回传失败）"""
        html = '<html><body><h1>Big Report</h1>' + ('x' * (3 * 1024 * 1024)) + '</body></html>'
        response = self.client.post(self.url, {
            'total': 1, 'passed': 1, 'failed': 0, 'html_content': html,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.report.refresh_from_db()
        self.assertEqual(self.report.status, 'success')
        full_path = Path(settings.REPORT_ROOT) / self.report.html_path
        self.assertTrue(full_path.exists())
        self.assertGreater(full_path.stat().st_size, 3 * 1024 * 1024)

    def test_report_result_no_token(self):
        """未提供 Token → 401"""
        client = APIClient()
        response = client.post(self.url, {'total': 1, 'passed': 1, 'failed': 0}, format='json')
        self.assertEqual(response.status_code, 401)

    def test_report_result_wrong_project(self):
        """Token 与报告项目不匹配 → 403"""
        other_project = Project.objects.create(name='Other', owner=self.user)
        other_token = 'other-token'
        token_hash = hashlib.sha256(other_token.encode()).hexdigest()
        ApiToken.objects.create(
            token_hash=token_hash, project=other_project, subsystem='ui',
            is_active=True, expired_at=timezone.now() + timezone.timedelta(days=90),
        )
        client = APIClient()
        client.defaults['HTTP_X_CLIENT_TOKEN'] = other_token
        response = client.post(self.url, {'total': 1, 'passed': 1, 'failed': 0}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_report_result_not_found(self):
        """报告不存在 → 404"""
        response = self.client.post('/api/v1/ui/client/runs/99999/result/',
                                    {'total': 1, 'passed': 1, 'failed': 0}, format='json')
        self.assertEqual(response.status_code, 404)

    # ===== US-SUITE-02：duration_ms / error_info 落库 =====

    def test_report_result_persists_duration_and_error_info(self):
        response = self.client.post(self.url, {
            'total': 1, 'passed': 0, 'failed': 1,
            'duration_ms': 2345,
            'error_info': {'reason': 'locator', 'message': 'waiting for locator("h1")',
                           'failed_step': {'action': 'click', 'target': '登录'}},
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.report.refresh_from_db()
        self.assertEqual(self.report.duration_ms, 2345)
        self.assertEqual(self.report.error_info['reason'], 'locator')
        self.assertEqual(self.report.error_info['failed_step']['target'], '登录')

    def test_report_result_ignores_invalid_duration_and_error_info(self):
        """非法类型不落库（bool/负数/空 dict），保持 NULL"""
        response = self.client.post(self.url, {
            'total': 1, 'passed': 1, 'failed': 0,
            'duration_ms': -1, 'error_info': {},
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.report.refresh_from_db()
        self.assertIsNone(self.report.duration_ms)
        self.assertIsNone(self.report.error_info)
