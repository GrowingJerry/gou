"""2026-10-09 审计批次 P0 修复回归（issue #45 / #52 / #58）。

#45 任意文件读：export_report_word 逃逸校验 + client_api.report_result 拒收危险 html_path；
#58 前置反向依赖：_validate_pre_cases 反向检查（被引用为前置的用例禁止再绑前置）；
#52 元素删除反向校验：RecordStep 外键 + 正式用例脚本硬编码 id 两路扫描，命中 → 400 列名。
"""
import hashlib
import shutil
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import ApiToken, Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport


class ExportReportWordEscapeTest(TestCase):
    """#45：export_report_word 的 html_path 逃逸 REPORT_ROOT 必须拒绝（与 report_html 同口径）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='Login Test', created_by=self.user)
        self.report = TestReport.objects.create(
            project=self.project, case=self.case,
            host='https://example.com', status='success', total=1, passed=1, failed=0)
        self.report_dir = Path(settings.REPORT_ROOT) / f'project_{self.project.id}'
        self.report_dir.mkdir(parents=True, exist_ok=True)
        html_file = self.report_dir / f'run_{self.report.id}.html'
        html_file.write_text('<html><body><h1>Test Report</h1></body></html>', encoding='utf-8')
        self.report.html_path = f'project_{self.project.id}/run_{self.report.id}.html'
        self.report.save(update_fields=['html_path'])
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.url = f'/api/v1/ui/reports/{self.report.id}/export/'
        # REPORT_ROOT 外的真实文件（绝对路径 / ../ 两种攻击形态共用）
        self.outside_file = Path(settings.REPORT_ROOT).parent / 'audit45_outside_secret.txt'
        self.outside_file.write_text('SECRET', encoding='utf-8')

    def tearDown(self):
        shutil.rmtree(self.report_dir, ignore_errors=True)
        self.outside_file.unlink(missing_ok=True)

    def test_absolute_path_rejected(self):
        """绝对路径（Path 拼接丢弃左操作数形态）→ 400，文件内容不落 Word"""
        self.report.html_path = str(self.outside_file.resolve())
        self.report.save(update_fields=['html_path'])
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 400)
        self.assertNotIn('SECRET', response.content.decode(errors='ignore'))

    def test_dotdot_traversal_rejected(self):
        """../ 穿越形态 → 400，即使目标文件真实存在"""
        self.report.html_path = '../audit45_outside_secret.txt'
        self.report.save(update_fields=['html_path'])
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 400)
        self.assertNotIn('SECRET', response.content.decode(errors='ignore'))

    def test_normal_export_unaffected(self):
        """正常相对路径导出不受影响（200 + docx 附件）"""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])


class ReportResultHtmlPathTest(TestCase):
    """#45：客户端自带 html_path 时拒收绝对路径与含 .. 的相对路径。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='Login Test', created_by=self.user)
        self.report = TestReport.objects.create(
            project=self.project, case=self.case, host='https://example.com', status='running')
        raw_token = 'audit45-token'
        ApiToken.objects.create(
            token_hash=hashlib.sha256(raw_token.encode()).hexdigest(),
            project=self.project, subsystem='ui', is_active=True,
            expired_at=timezone.now() + timezone.timedelta(days=90))
        self.client = APIClient()
        self.client.defaults['HTTP_X_CLIENT_TOKEN'] = raw_token
        self.url = f'/api/v1/ui/client/runs/{self.report.id}/result/'
        self.report_dir = Path(settings.REPORT_ROOT) / f'project_{self.project.id}'

    def tearDown(self):
        shutil.rmtree(self.report_dir, ignore_errors=True)

    def test_absolute_html_path_400(self):
        """绝对路径 html_path → 400，报告字段不落库"""
        abs_path = str((Path(settings.REPORT_ROOT).parent / 'audit45_x.html').resolve())
        response = self.client.post(self.url, {
            'total': 1, 'passed': 1, 'failed': 0, 'html_path': abs_path}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('html_path', response.data['message'])
        self.report.refresh_from_db()
        self.assertEqual(self.report.html_path, '')

    def test_dotdot_html_path_400(self):
        """含 .. 的相对路径 → 400"""
        response = self.client.post(self.url, {
            'total': 1, 'passed': 1, 'failed': 0, 'html_path': '../secret.html'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.report.refresh_from_db()
        self.assertEqual(self.report.html_path, '')

    def test_relative_html_path_not_rejected(self):
        """合法相对路径不被拒收（文件不存在按既有口径丢弃，回传仍 200）"""
        response = self.client.post(self.url, {
            'total': 1, 'passed': 1, 'failed': 0,
            'html_path': 'project_x/run_1.html'}, format='json')
        self.assertEqual(response.status_code, 200)

    def test_html_content_unaffected(self):
        """正常 html_content 回传不受影响（落盘 + html_path 更新）"""
        response = self.client.post(self.url, {
            'total': 1, 'passed': 1, 'failed': 0,
            'html_content': '<html><body>ok</body></html>'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.report.refresh_from_db()
        self.assertTrue(self.report.html_path)
        full_path = Path(settings.REPORT_ROOT) / self.report.html_path
        self.assertTrue(full_path.exists())


class PreCaseReverseBindTest(TestCase):
    """#58：被其他用例绑定为前置的用例禁止再绑前置（一层约束双向锁死）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.a = UiTestCase.objects.create(project=self.project, name='上层用例', created_by=self.user)
        self.b = UiTestCase.objects.create(project=self.project, name='公共登录', created_by=self.user)
        self.c = UiTestCase.objects.create(project=self.project, name='造数据', created_by=self.user)
        self.client.force_authenticate(user=self.user)

    def test_referenced_case_bind_pre_cases_400(self):
        """B 已被 A 绑为前置 → B 再绑前置 C 被拒，报错含一层约束与引用方名"""
        self.a.pre_cases = [self.b.id]
        self.a.save(update_fields=['pre_cases'])
        response = self.client.patch(f'/api/v1/ui/cases/{self.b.id}/',
                                     {'pre_cases': [self.c.id]}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('一层', response.data['message'])
        self.assertIn('上层用例', response.data['message'])
        self.b.refresh_from_db()
        self.assertEqual(self.b.pre_cases, [])

    def test_forward_nested_pre_cases_still_400(self):
        """正向一层约束保持：所选前置自身已绑前置 → 400"""
        self.b.pre_cases = [self.c.id]
        self.b.save(update_fields=['pre_cases'])
        response = self.client.patch(f'/api/v1/ui/cases/{self.a.id}/',
                                     {'pre_cases': [self.b.id]}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('一层', response.data['message'])

    def test_legal_single_layer_still_ok(self):
        """合法单层绑定不受影响：A 绑 B（B 无前置且无人引用 A）→ 200"""
        response = self.client.patch(f'/api/v1/ui/cases/{self.a.id}/',
                                     {'pre_cases': [self.b.id]}, format='json')
        self.assertEqual(response.status_code, 200)
        self.a.refresh_from_db()
        self.assertEqual(self.a.pre_cases, [self.b.id])

    def test_referenced_case_clear_pre_cases_ok(self):
        """被引用的用例清空前置不受反向检查限制（历史存量脏数据可自愈）"""
        self.a.pre_cases = [self.b.id]
        self.a.save(update_fields=['pre_cases'])
        self.b.pre_cases = [self.c.id]  # 历史存量脏数据
        self.b.save(update_fields=['pre_cases'])
        response = self.client.patch(f'/api/v1/ui/cases/{self.b.id}/',
                                     {'pre_cases': []}, format='json')
        self.assertEqual(response.status_code, 200)
        self.b.refresh_from_db()
        self.assertEqual(self.b.pre_cases, [])

    def test_create_channel_no_reverse_check(self):
        """新建通道（case_id=None）无自身可引，绑前置正常"""
        response = self.client.post(f'/api/v1/ui/projects/{self.project.id}/cases/', {
            'name': '新用例', 'pre_cases': [self.b.id]}, format='json')
        self.assertEqual(response.status_code, 201)
        new_case = UiTestCase.objects.get(id=response.data['data']['id'])
        self.assertEqual(new_case.pre_cases, [self.b.id])


class ElementDeleteReferenceTest(TestCase):
    """#52：删除被引用元素 → 400 列出用例名；无引用元素删除正常。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.element = Element.objects.create(
            project=self.project, name='Login Button', page='Login',
            method='xpath', value='//button', created_by=self.user)
        self.other_element = Element.objects.create(
            project=self.project, name='Other', page='Login',
            method='id', value='other', created_by=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='登录流程', created_by=self.user)
        self.client.force_authenticate(user=self.user)
        self.url = f'/api/v1/ui/elements/{self.element.id}/'
        self.client_dir = Path(settings.CLIENT_ROOT) / f'client_{self.project.id}'

    def tearDown(self):
        shutil.rmtree(self.client_dir, ignore_errors=True)

    def _write_script(self, case, content):
        case_dir = self.client_dir / 'cases'
        case_dir.mkdir(parents=True, exist_ok=True)
        (case_dir / 'case_script.py').write_text(content, encoding='utf-8')
        case.script_name = 'case_script.py'
        case.save(update_fields=['script_name'])

    def test_delete_referenced_by_script_400(self):
        """脚本硬编码 healed_click/tool_get_object 引用 → 400 列出用例名，元素未删"""
        self._write_script(self.case, (
            'def run(page, client, run_id=None, case_id=None):\n'
            f'    healed_click(page, client, {self.element.id}, run_id=run_id, case_id=case_id)\n'
            f'    assert_visible(page, tool_get_object(client, {self.element.id}))\n'
        ))
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 400)
        self.assertIn('登录流程', response.data['message'])
        self.assertIn('登录流程', response.data['data']['cases'])
        self.assertTrue(Element.objects.filter(id=self.element.id).exists())

    def test_delete_referenced_by_bound_session_step_400(self):
        """录制步骤外键引用（会话已保存为用例）→ 400 列出用例名"""
        session = RecordSession.objects.create(
            project=self.project, name='S1', host='https://example.com',
            status='generated', mode='manual', bound_case=self.case, created_by=self.user)
        RecordStep.objects.create(
            session=session, seq=1, action='click', method='xpath', value='//button',
            element=self.element)
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 400)
        self.assertIn('登录流程', response.data['data']['cases'])
        self.assertTrue(Element.objects.filter(id=self.element.id).exists())

    def test_delete_referenced_by_unbound_session_step_400(self):
        """未保存为用例的录制会话引用 → 400 列出会话名"""
        session = RecordSession.objects.create(
            project=self.project, name='录制中会话', host='https://example.com',
            status='stopped', mode='manual', created_by=self.user)
        RecordStep.objects.create(
            session=session, seq=1, action='click', method='xpath', value='//button',
            element=self.element)
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 400)
        self.assertIn('录制中会话', response.data['data']['cases'])

    def test_delete_unreferenced_ok(self):
        """无引用元素删除正常；脚本引用其他元素 id / id 前缀重叠均不误伤"""
        self._write_script(self.case, (
            'def run(page, client, run_id=None, case_id=None):\n'
            f'    healed_click(page, client, {self.other_element.id}, run_id=run_id)\n'
            f'    tool_get_object(client, {self.element.id}0)\n'
        ))
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Element.objects.filter(id=self.element.id).exists())
        self.assertTrue(Element.objects.filter(id=self.other_element.id).exists())

    def test_delete_missing_script_file_ok(self):
        """用例 script_name 指向已丢失的文件 → 扫描容错跳过，删除正常"""
        self.case.script_name = 'gone.py'
        self.case.save(update_fields=['script_name'])
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 200)

    def test_cross_project_script_reference_ignored(self):
        """他项目脚本中的同数字 id 不阻断本项目元素删除（扫描范围限本项目）"""
        other_project = Project.objects.create(name='P2', owner=self.user)
        other_case = UiTestCase.objects.create(project=other_project, name='外部用例', created_by=self.user)
        other_client_dir = Path(settings.CLIENT_ROOT) / f'client_{other_project.id}'
        case_dir = other_client_dir / 'cases'
        case_dir.mkdir(parents=True, exist_ok=True)
        (case_dir / 'x.py').write_text(
            f'def run(page, client):\n    healed_click(page, client, {self.element.id})\n',
            encoding='utf-8')
        other_case.script_name = 'x.py'
        other_case.save(update_fields=['script_name'])
        try:
            response = self.client.delete(self.url)
            self.assertEqual(response.status_code, 200)
            self.assertFalse(Element.objects.filter(id=self.element.id).exists())
        finally:
            shutil.rmtree(other_client_dir, ignore_errors=True)
