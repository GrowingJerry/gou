"""US-RECORD-03 文件上传/下载测试（服务端面）。

覆盖：_render_step upload/download 渲染 + import 增补、normalize click→upload 归并、
_save_step upload 去重键（input_value 带文件名，换文件不误判，边界 3）。
"""
import ast

from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.recorder_service import RecordSessionService
from apps.ui_auto.services.script_generator import ScriptGenerator
from apps.ui_auto.services.step_normalize import normalize_steps


class Record03RenderTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com',
            status='stopped', created_by=self.user)

    def test_upload_rendered_with_filenames_and_import(self):
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='upload',
                                  method='css selector', value='#file-multi',
                                  input_value='a.pdf, b.docx',
                                  extra={'filenames': ['a.pdf', 'b.docx']})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn('from tools import find_element, tool_get_object, healed_click, healed_fill, upload_files', script)
        self.assertIn("upload_files(page, {'method': 'css selector', 'value': '#file-multi', 'elem_index': 0}, ['a.pdf', 'b.docx'])", script)
        ast.parse(script)

    def test_upload_fallback_filenames_from_input_value(self):
        """extra.filenames 缺失时从 input_value 逗号分隔兜底（协议健壮性）"""
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='upload',
                                  method='css selector', value='#f',
                                  input_value='x.txt, y.txt')
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("['x.txt', 'y.txt']", script)
        ast.parse(script)

    def test_download_rendered_with_assert_and_import(self):
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='download',
                                  method='css selector', value='#dl-link',
                                  input_value='sample-report.txt',
                                  extra={'filename': 'sample-report.txt', 'size': 1024})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn('from tools import find_element, tool_get_object, healed_click, healed_fill, download_and_assert', script)
        self.assertIn("download_and_assert(page, {'method': 'css selector', 'value': '#dl-link', 'elem_index': 0}, 'sample-report.txt', 1024)", script)
        ast.parse(script)

    def test_linked_upload_download_render_library_ref(self):
        """命中元素库的 upload/download → tool_get_object 库引用形态"""
        el = Element.objects.create(project=self.project, name='文件框',
                                    method='css selector', value='#file-1')
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='upload',
                                  method='css selector', value='#file-1', element=el,
                                  input_value='a.txt', extra={'filenames': ['a.txt']})
        RecordStep.objects.create(session=self.session, seq=3, action='download',
                                  method='css selector', value='#file-1', element=el,
                                  extra={'filename': 'r.txt', 'size': 10})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        ref = f'tool_get_object(client, {el.id})'
        self.assertIn(f"upload_files(page, {ref}, ['a.txt'])", script)
        self.assertIn(f"download_and_assert(page, {ref}, 'r.txt', 10)", script)
        ast.parse(script)

    def test_normalize_click_before_upload_dropped(self):
        """上传触发 click 链归并丢弃（BR-7：封装场景外层按钮+隐藏 input 点击链全丢）"""
        steps = [
            {'seq': 1, 'action': 'open', 'value': 'https://e.com'},
            {'seq': 2, 'action': 'click', 'method': 'css selector', 'value': '#wrap-btn'},
            {'seq': 3, 'action': 'click', 'method': 'css selector', 'value': '#file-wrapped'},
            {'seq': 4, 'action': 'upload', 'method': 'css selector', 'value': '#file-wrapped',
             'input_value': 'a.txt', 'extra': {'filenames': ['a.txt']}},
            {'seq': 5, 'action': 'click', 'method': 'css selector', 'value': '#other'},
        ]
        out = normalize_steps(steps)
        actions = [(s['action'], s.get('value')) for s in out]
        self.assertEqual(actions, [('open', 'https://e.com'),
                                   ('upload', '#file-wrapped'),
                                   ('click', '#other')])


class DownloadCaptureTest(TestCase):
    """service 层 _on_download：关联最近 click 并吸收（BR-5）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com',
            status='recording', created_by=self.user)
        self.svc = RecordSessionService()

    def _mock_download(self, filename='report.txt', size=0):
        from unittest.mock import MagicMock
        d = MagicMock()
        d.suggested_filename = filename
        d.path.return_value = None  # 大小取不到按 0
        return d

    def test_download_absorbs_last_click(self):
        """download 事件：最近 click 被删除并落 download 步骤（定位/文件名/tab 继承）"""
        click = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#dl-link', elem_index=0,
            extra={'tab_id': 'tab_2'})
        self.svc._on_download(self.session.id, self._mock_download('report.txt'))
        self.assertFalse(RecordStep.objects.filter(id=click.id).exists())  # click 被吸收
        step = self.session.steps.get()
        self.assertEqual(step.action, 'download')
        self.assertEqual(step.method, 'css selector')
        self.assertEqual(step.value, '#dl-link')
        self.assertEqual(step.input_value, 'report.txt')
        self.assertEqual(step.extra['filename'], 'report.txt')
        self.assertEqual(step.extra['tab_id'], 'tab_2')  # tab 归属继承（边界 4）

    def test_download_without_click_not_recorded(self):
        """无关联 click（自动下载类）不录步骤（登记边界）"""
        self.svc._on_download(self.session.id, self._mock_download('auto.csv'))
        self.assertEqual(self.session.steps.count(), 0)


class UploadDedupTest(TestCase):
    """_save_step 去重键：input_value 带文件名，同 input 换文件 2s 内不误判（边界 3）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com',
            status='recording', created_by=self.user)
        self.svc = RecordSessionService()

    def test_reselect_different_file_not_deduped(self):
        self.svc._save_step(self.session.id, {
            'action': 'upload', 'method': 'css selector', 'value': '#f',
            'input_value': 'a.txt', 'extra': {'filenames': ['a.txt']}})
        self.svc._save_step(self.session.id, {
            'action': 'upload', 'method': 'css selector', 'value': '#f',
            'input_value': 'b.txt', 'extra': {'filenames': ['b.txt']}})
        self.assertEqual(self.session.steps.count(), 2)  # 换文件保留两次选择

    def test_reselect_same_file_deduped(self):
        self.svc._save_step(self.session.id, {
            'action': 'upload', 'method': 'css selector', 'value': '#f',
            'input_value': 'a.txt', 'extra': {'filenames': ['a.txt']}})
        self.svc._save_step(self.session.id, {
            'action': 'upload', 'method': 'css selector', 'value': '#f',
            'input_value': 'a.txt', 'extra': {'filenames': ['a.txt']}})
        self.assertEqual(self.session.steps.count(), 1)  # 重复选同文件去重
