import shutil
import zipfile
from io import BytesIO
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport


class ReportAPITest(TestCase):
    """报告列表/详情/HTML 接口（P4-I1）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='Login Test', created_by=self.user)
        self.report = TestReport.objects.create(
            project=self.project, case=self.case,
            host='https://example.com', status='success',
            total=10, passed=10, failed=0,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.list_url = f'/api/v1/ui/projects/{self.project.id}/reports/'
        self.detail_url = f'/api/v1/ui/reports/{self.report.id}/'
        self.html_url = f'/api/v1/ui/reports/{self.report.id}/html/'
        self.report_dir = Path(settings.REPORT_ROOT) / f'project_{self.project.id}'

    def tearDown(self):
        if self.report_dir.exists():
            shutil.rmtree(self.report_dir)

    def test_list_reports_unauthenticated(self):
        """未登录返回 403（DRF 口径）"""
        client = APIClient()
        response = client.get(self.list_url)
        self.assertEqual(response.status_code, 403)

    def test_list_reports_success(self):
        """成员获取报告列表（统一响应包格式）"""
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['results'][0]['id'], self.report.id)

    def test_list_reports_other_user(self):
        """非项目成员返回 403"""
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 403)

    def test_list_reports_keyword(self):
        """keyword 参数按用例名/环境模糊过滤"""
        response = self.client.get(self.list_url, {'keyword': '不存在'})
        self.assertEqual(response.data['data']['total'], 0)
        response = self.client.get(self.list_url, {'keyword': 'Login'})
        self.assertEqual(response.data['data']['total'], 1)
        response = self.client.get(self.list_url, {'keyword': 'example.com'})
        self.assertEqual(response.data['data']['total'], 1)

    def test_detail_report_success(self):
        """详情返回元数据 + html_url 字段"""
        response = self.client.get(self.detail_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['id'], self.report.id)
        self.assertIn('html_url', response.data['data'])

    def test_detail_report_other_user(self):
        """非项目成员返回 403"""
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.detail_url)
        self.assertEqual(response.status_code, 403)

    def test_html_report_success(self):
        """HTML 内容返回 + CSP sandbox 头（禁脚本）"""
        self.report_dir.mkdir(parents=True, exist_ok=True)
        html_file = self.report_dir / f'run_{self.report.id}.html'
        html_file.write_text('<html><body><h1>Test Report</h1></body></html>')
        # html_path 存相对 REPORT_ROOT 路径
        self.report.html_path = f'project_{self.project.id}/run_{self.report.id}.html'
        self.report.save(update_fields=['html_path'])

        response = self.client.get(self.html_url)
        self.assertEqual(response.status_code, 200)
        self.assertIn('Test Report', response.content.decode())
        csp = response['Content-Security-Policy']
        self.assertIn('sandbox', csp)
        self.assertNotIn('allow-scripts', csp)  # 沙箱必须禁脚本
        # 报告页需被平台 iframe 引用：X-Frame-Options 必须豁免
        self.assertNotIn('X-Frame-Options', response)

    def test_html_report_dark_theme_injection(self):
        """?theme=dark 读取层注入深色样式；默认不注入（文件产物不变，BR-5）；沙箱头不变"""
        self.report_dir.mkdir(parents=True, exist_ok=True)
        html_file = self.report_dir / f'run_{self.report.id}.html'
        html_file.write_text('<html><head></head><body><h1>R</h1></body></html>')
        self.report.html_path = f'project_{self.project.id}/run_{self.report.id}.html'
        self.report.save(update_fields=['html_path'])

        resp = self.client.get(self.html_url)
        self.assertNotIn('#0f1420', resp.content.decode())  # 默认不注入
        resp = self.client.get(self.html_url + '?theme=dark')
        body = resp.content.decode()
        self.assertIn('#0f1420', body)                      # 深色样式已注入
        self.assertIn('sandbox', resp['Content-Security-Policy'])
        self.assertNotIn('allow-scripts', resp['Content-Security-Policy'])
        # 磁盘文件不被改动（读取层注入，产物原样）
        self.assertNotIn('#0f1420', html_file.read_text())

    def test_html_report_not_found(self):
        """无 html_path 返回 404"""
        self.report.html_path = ''
        self.report.save(update_fields=['html_path'])
        response = self.client.get(self.html_url)
        self.assertEqual(response.status_code, 404)

    def test_html_report_path_traversal(self):
        """html_path 逃逸 REPORT_ROOT（../ 穿越）必须拒绝，即使目标文件真实存在"""
        outside_file = Path(settings.REPORT_ROOT).parent / 'outside_secret.txt'
        outside_file.write_text('SECRET', encoding='utf-8')
        try:
            self.report.html_path = '../outside_secret.txt'
            self.report.save(update_fields=['html_path'])
            response = self.client.get(self.html_url)
            self.assertEqual(response.status_code, 404)
            self.assertNotIn('SECRET', response.content.decode())
        finally:
            outside_file.unlink(missing_ok=True)


class ExportWordTest(TestCase):
    """Word 汇总导出（P4-I3）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='Login Test', created_by=self.user)
        self.report = TestReport.objects.create(
            project=self.project, case=self.case,
            host='https://example.com', status='success',
            total=10, passed=10, failed=0,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.url = f'/api/v1/ui/projects/{self.project.id}/reports/export/'

    def _read_doc(self, response):
        from docx import Document
        return Document(BytesIO(b''.join(response.streaming_content)))

    def test_export_word_success(self):
        """返回有效 .docx：标题含项目名、表格含数据行、汇总行含通过数"""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response['Content-Type'],
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document')
        self.assertIn('attachment', response['Content-Disposition'])

        doc = self._read_doc(response)
        self.assertIn('测试报告汇总', doc.paragraphs[0].text)
        self.assertIn('Test Project', doc.paragraphs[0].text)
        # 表格：表头 + 1 条数据行
        self.assertEqual(len(doc.tables), 1)
        table = doc.tables[0]
        self.assertEqual(len(table.rows), 2)
        row_text = [c.text for c in table.rows[1].cells]
        self.assertIn('Login Test', row_text)
        self.assertIn('通过', row_text)  # 状态列为中文
        # 汇总统计行
        full_text = '\n'.join(p.text for p in doc.paragraphs)
        self.assertIn('总计 1 条报告，通过 10，失败 0', full_text)

    def test_export_word_empty_project(self):
        """无报告时仍可导出，表格仅表头"""
        self.report.delete()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        doc = self._read_doc(response)
        self.assertEqual(len(doc.tables[0].rows), 1)  # 仅表头
        full_text = '\n'.join(p.text for p in doc.paragraphs)
        self.assertIn('总计 0 条报告', full_text)

    def test_export_word_other_user(self):
        """非项目成员返回 403"""
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)


class ExportReportWordTest(TestCase):
    """单条报告 Word 导出（A5：详情页按条导出；BUG-021：截图嵌入）。"""

    # 真实 1px PNG 两张不同内容（python-docx 对相同图片会去重，验证两处嵌图必须用不同图）
    PNG_B64 = ('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk'
               'YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==')
    PNG_B64_B = ('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8'
                 'z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==')

    REPORT_HTML = (
        '<html><body><h1>case_7 测试报告</h1>'
        '<h2>执行步骤</h2><table>'
        '<tr><th>时间</th><th>操作</th><th>目标</th><th>结果</th><th>截图</th></tr>'
        '<tr><td>10:00:01</td><td>open</td><td>https://example.com</td><td>打开成功</td>'
        '<td>-</td></tr>'
        f'<tr><td>10:00:02</td><td>click</td><td>css selector=#su</td><td>成功</td>'
        f'<td><img src="data:image/png;base64,{PNG_B64}"/></td></tr>'
        '</table>'
        '<div class="screenshots-section"><h2>截图记录（含失败截图）</h2>'
        '<div class="screenshots-grid"><div class="screenshot-item">'
        '<div class="screenshot-label"><strong>失败：AssertionError</strong>'
        '<span class="screenshot-time">10:00:05</span></div>'
        f'<img src="data:image/png;base64,{PNG_B64_B}"/>'
        '</div></div></div>'
        '</body></html>'
    )

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='Login Test', created_by=self.user)
        self.report = TestReport.objects.create(
            project=self.project, case=self.case,
            host='https://example.com', status='success',
            total=2, passed=2, failed=0,
        )
        # 落盘 HTML（对齐 report_result 的存储形态：REPORT_ROOT/project_<pid>/xxx.html）
        from django.conf import settings as dj_settings
        project_dir = Path(dj_settings.REPORT_ROOT) / f'project_{self.project.id}'
        project_dir.mkdir(parents=True, exist_ok=True)
        html_file = project_dir / f'run_{self.report.id}_test.html'
        html_file.write_text(self.REPORT_HTML, encoding='utf-8')
        self.report.html_path = f'project_{self.project.id}/run_{self.report.id}_test.html'
        self.report.save(update_fields=['html_path'])
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.url = f'/api/v1/ui/reports/{self.report.id}/export/'

    def test_export_report_word_success(self):
        """200：docx 含用例名标题 + 元信息 + 两条步骤行"""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])
        from docx import Document
        doc = Document(BytesIO(b''.join(response.streaming_content)))
        # 标题含用例名
        self.assertIn('Login Test 测试报告', doc.paragraphs[0].text)
        # 元信息表 + 步骤表
        self.assertEqual(len(doc.tables), 2)
        meta_text = '\n'.join(c.text for row in doc.tables[0].rows for c in row.cells)
        self.assertIn('https://example.com', meta_text)
        self.assertIn('通过', meta_text)  # 状态中文
        steps = doc.tables[1]
        self.assertEqual(len(steps.rows), 3)  # 表头 + 2 步骤
        first_row = [c.text for c in steps.rows[1].cells]
        # BUG-021 起步骤表为 5 列（+截图列），文本断言取前 4 列
        self.assertEqual(first_row[:4], ['10:00:01', 'open', 'https://example.com', '打开成功'])

    def test_export_report_word_embeds_screenshots(self):
        """BUG-021：步骤列第 5 列与截图记录区的 base64 内嵌图进入 docx"""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        content = b''.join(response.streaming_content)
        # docx 是 zip：嵌图落在 word/media/ 下（步骤列 1 张 + 截图记录区 1 张）
        names = zipfile.ZipFile(BytesIO(content)).namelist()
        media = [n for n in names if n.startswith('word/media/')]
        self.assertEqual(len(media), 2)
        # 步骤表 5 列 + 截图记录小节标题
        from docx import Document
        doc = Document(BytesIO(content))
        self.assertEqual(len(doc.tables[1].columns), 5)
        full_text = '\n'.join(p.text for p in doc.paragraphs)
        self.assertIn('截图记录', full_text)
        self.assertIn('失败：AssertionError', full_text)

    def test_export_report_word_no_html_400(self):
        """无 html_path → 400"""
        self.report.html_path = ''
        self.report.save(update_fields=['html_path'])
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 400)

    def test_export_report_word_other_user_403(self):
        """非项目成员 → 403"""
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)

    def test_export_report_word_not_found_404(self):
        """报告不存在 → 404"""
        response = self.client.get('/api/v1/ui/reports/999999/export/')
        self.assertEqual(response.status_code, 404)
