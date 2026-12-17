"""US-SELECTOR-03 同源 iframe 支持测试（服务端面）。

覆盖：save-as-element frame 链透传入库、get_client_element 返回 frame_chain、
_elem_dict/生成脚本携带 frame_chain、主文档步骤不带链。
"""
import hashlib

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import ApiToken, Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.script_generator import ScriptGenerator


class FrameChainServerTest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com',
            status='stopped', created_by=self.user)
        self.frame_step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#inner-btn',
            extra={'frame_chain': ['iframe#main']})
        self.main_step = RecordStep.objects.create(
            session=self.session, seq=2, action='input',
            method='css selector', value='#outer-input', input_value='x')

    def test_save_as_element_carries_frame_chain(self):
        """frame 内步骤入库：frame 链随 extra 透传到 Element（BR-7）"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(
            f'/api/v1/ui/record-steps/{self.frame_step.id}/save-as-element/',
            {'name': '内层按钮'}, format='json')
        self.assertEqual(response.status_code, 201)
        element = Element.objects.get(name='内层按钮')
        self.assertEqual(element.extra.get('frame_chain'), ['iframe#main'])

    def test_save_as_element_main_doc_no_chain(self):
        """主文档步骤入库：extra 为空（不污染协议）"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(
            f'/api/v1/ui/record-steps/{self.main_step.id}/save-as-element/',
            {'name': '外层输入'}, format='json')
        self.assertEqual(response.status_code, 201)
        element = Element.objects.get(name='外层输入')
        self.assertEqual(element.extra, {})

    def test_get_client_element_returns_frame_chain(self):
        """客户端拉取元素：返回 frame_chain（healed 路径回放凭据）"""
        element = Element.objects.create(
            project=self.project, name='内层按钮', method='css selector', value='#inner-btn',
            extra={'frame_chain': ['iframe#main', 'iframe[name=inner]']})
        raw = 'tok-frame'
        ApiToken.objects.create(
            token_hash=hashlib.sha256(raw.encode()).hexdigest(), project=self.project,
            subsystem='ui', is_active=True,
            expired_at=timezone.now() + timezone.timedelta(days=90))
        token_client = APIClient()
        token_client.defaults['HTTP_X_CLIENT_TOKEN'] = raw
        response = token_client.get(f'/api/v1/ui/client/elements/{element.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['frame_chain'],
                         ['iframe#main', 'iframe[name=inner]'])

    def test_elem_dict_and_script_carry_frame_chain(self):
        """生成脚本：frame 步骤内联 dict 含 frame_chain；主文档步骤不含"""
        d = ScriptGenerator._elem_dict(self.frame_step)
        self.assertEqual(d['frame_chain'], ['iframe#main'])
        d_main = ScriptGenerator._elem_dict(self.main_step)
        self.assertNotIn('frame_chain', d_main)

        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        self.assertIn("'frame_chain': ['iframe#main']", script)
        import ast
        ast.parse(script)

    def test_frame_assert_rendered_via_assert_helpers(self):
        """frame 内断言走断言函数族、frame_chain 随 _elem_dict 内联（US-ASSERT-01：frame 分支并入未命中路径）"""
        RecordStep.objects.create(
            session=self.session, seq=3, action='assert_visible',
            method='css selector', value='#ok',
            extra={'frame_chain': ['iframe#main']})
        RecordStep.objects.create(
            session=self.session, seq=4, action='assert_text',
            method='css selector', value='#tip', input_value='内层文本',
            extra={'frame_chain': ['iframe#main']})
        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        # frame 断言：断言函数族 + frame_chain 内联（不走 page.locator/page.content）
        self.assertIn("assert_visible(page, {'method': 'css selector', 'value': '#ok', 'elem_index': 0, 'frame_chain': ['iframe#main']})", script)
        self.assertIn("assert_text(page, {'method': 'css selector', 'value': '#tip', 'elem_index': 0, 'frame_chain': ['iframe#main']}, '内层文本')", script)
        # 主文档断言同样走断言函数族 + 内联定位符（不再落 page.content()）
        RecordStep.objects.create(
            session=self.session, seq=5, action='assert_text',
            method='css selector', value='#main-tip', input_value='外层文本')
        script2 = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("assert_text(page, {'method': 'css selector', 'value': '#main-tip', 'elem_index': 0}, '外层文本')", script2)
        self.assertNotIn('page.content()', script2)
        import ast
        ast.parse(script)
