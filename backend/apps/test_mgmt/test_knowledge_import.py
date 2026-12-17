from io import BytesIO
from pathlib import Path

import xlwt
from docx import Document
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from openpyxl import Workbook

from apps.core.models import Project
from apps.core.tests.factories import create_supervisor
from .models import KnowledgeArticle


def workbook(rows, legacy=False):
    out = BytesIO()
    if legacy:
        book = xlwt.Workbook()
        sheet = book.add_sheet('意见')
        for index, row in enumerate(rows):
            for col, value in enumerate(row):
                sheet.write(index, col, value)
    else:
        book = Workbook()
        for row in rows:
            book.active.append(row)
    book.save(out)
    return out.getvalue()


class KnowledgeImportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = create_supervisor('office-import-owner')
        cls.project = Project.objects.create(owner=cls.owner, name='知识导入')

    def setUp(self):
        self.client.force_login(self.owner)

    def upload(self, name, data, *, token=None, category='专家意见', project=None):
        action = 'confirm' if token is not None else 'preview'
        form = {'file': SimpleUploadedFile(name, data), 'category': category}
        if token is not None:
            form['token'] = token
        return self.client.post(f'/api/v1/mgmt/{(project or self.project).pk}/knowledge/import/{action}/', form)

    def test_excel_header_aliases_preamble_validation_preview_and_retry(self):
        for ext in ('xls', 'xlsx'):
            with self.subTest(ext=ext):
                content = workbook([['评审会议附件'], ['专家姓名', '文章标题', '正文', '甲方名称', '标签'],
                                    ['张工', '核对'+ext, '验证订单', '甲方单位', '订单、验收'],
                                    ['李工', '', '缺标题', '', '']], ext == 'xls')
                previous = KnowledgeArticle.objects.count()
                response = self.upload('意见.' + ext, content)
                self.assertEqual(response.status_code, 200, response.content)
                preview = response.json()['data']
                self.assertEqual((preview['valid'], preview['failed']), (1, 1))
                self.assertEqual(KnowledgeArticle.objects.count(), previous)
                for attempt in range(2):
                    response = self.upload('意见.' + ext, content, token=preview['token'])
                    self.assertEqual(response.status_code, 200, response.content)
                    result = response.json()['data']
                    self.assertEqual((result['imported'], result['failed']), (1, 1))
                    self.assertIn('4', result['errors'][0]['source'])
                article = KnowledgeArticle.objects.get(title='核对'+ext)
                self.assertEqual((article.category, article.expert_name, article.client_name, article.tags),
                                 ('专家意见', '张工', '甲方单位', ['订单', '验收']))
                self.assertEqual(KnowledgeArticle.objects.count(), previous + 1)

    def test_word_keeps_paragraphs_and_table_in_order(self):
        doc = Document()
        doc.add_heading('审批记录', 0)
        doc.add_paragraph('审批前')
        table = doc.add_table(rows=1, cols=2)
        table.cell(0, 0).text, table.cell(0, 1).text = '审核人', '李工'
        doc.add_paragraph('审批后')
        buf = BytesIO(); doc.save(buf)
        data = buf.getvalue()
        response = self.upload('意见.docx', data)
        self.assertEqual(response.status_code, 200, response.content)
        confirmed = self.upload('意见.docx', data, token=response.json()['data']['token'])
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        article = KnowledgeArticle.objects.get(title='审批记录')
        self.assertLess(article.content.index('审批前'), article.content.index('李工'))
        self.assertLess(article.content.index('李工'), article.content.index('审批后'))

    def test_legacy_word_extracts_real_binary_document(self):
        data = (Path(__file__).with_name('fixtures') / 'knowledge-legacy.doc').read_bytes()
        response = self.upload('旧版记录.doc', data)
        self.assertEqual(response.status_code, 200, response.content)
        response = self.upload('旧版记录.doc', data, token=response.json()['data']['token'])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn('验收意见', KnowledgeArticle.objects.get().content)

    def test_invalid_empty_oversize_and_mismatched_files_are_rejected(self):
        sheet = workbook([['标题', '正文']])
        for name, data, status in [('a.pdf', b'pdf', 400), ('a.docx', b'no', 400), ('a.doc', sheet, 400),
                                   ('a.docx', sheet, 400), ('a.xlsx', sheet, 400), ('a.xls', b'', 400),
                                   ('a.xlsx', b'x' * (10*1024*1024 + 1), 413)]:
            with self.subTest(name=name, size=len(data)):
                response = self.upload(name, data)
                self.assertEqual(response.status_code, status, response.content)
                self.assertTrue(response.json()['message'])
        self.assertFalse(KnowledgeArticle.objects.exists())

    def test_confirmation_is_bound_to_file_category_project_and_user(self):
        content = workbook([['标题'], ['待导入']]); name = '记录.xlsx'
        result = self.upload(name, content)
        self.assertEqual(result.status_code, 200, result.content)
        token = result.json()['data']['token']
        other = Project.objects.create(owner=self.owner, name='项目二')
        for response in (self.upload(name, workbook([['标题'], ['其他']]), token=token),
                         self.upload(name, content, token=token, category='其他'),
                         self.upload(name, content, token=token, project=other)):
            self.assertEqual(response.status_code, 400)
        self.client.logout()
        self.assertIn(self.upload(name, content).status_code, (401, 403))
        self.assertFalse(KnowledgeArticle.objects.exists())
