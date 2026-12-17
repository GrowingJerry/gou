"""US-RECORD-04 事件面补全测试（服务端面）。

覆盖：render dialog（期望队列 install/consumed 渲染 + 留痕注释 + import）、key_press、
dblclick 渲染；prompt 敏感掩码（BR-9）；normalize 正交（BR-10）。
"""
import ast

from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.recorder_service import RecordSessionService
from apps.ui_auto.services.script_generator import ScriptGenerator
from apps.ui_auto.services.step_normalize import normalize_steps


class Record04RenderTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com',
            status='stopped', created_by=self.user)

    def test_row_ambiguous_and_geom_anchor_annotations(self):
        """#104/#103：歧义行与几何锚点标记进生成脚本标注（报告可读）"""
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='click',
                                  method='xpath', value='//button', extra={'row_ambiguous': True})
        RecordStep.objects.create(session=self.session, seq=3, action='click',
                                  method='xpath', value='//circle', extra={'geom_anchor': True})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn('行身份歧义', script)
        self.assertIn('几何锚点模式', script)
        ast.parse(script)

    def test_hover_rendered(self):
        """#110：未关联元素库 → find_element(...).hover()"""
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='hover',
                                  method='css selector', value='#avatar')
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("find_element(page, {'method': 'css selector', 'value': '#avatar', 'elem_index': 0}).hover()", script)
        ast.parse(script)

    def test_hover_linked_uses_healed_hover(self):
        """#110：关联元素库 → healed_hover（失败自愈 + 回写）"""
        el = Element.objects.create(project=self.project, name='头像',
                                    method='css selector', value='#avatar')
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='hover',
                                  method='css selector', value='#avatar', element=el)
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn('healed_hover(page, client, %d, run_id=run_id, case_id=case_id)' % el.id, script)
        self.assertIn('healed_hover', script.split('def run(')[0])  # import 行含
        ast.parse(script)

    def test_key_press_press_count_rendered(self):
        """#108：连按计数透传到回放（press_count=N）"""
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='key_press',
                                  method='', value='',
                                  extra={'key': 'ArrowDown', 'press_count': 3})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("press_key(page, 'ArrowDown', 'ArrowDown', focus=None, press_count=3)", script)
        ast.parse(script)

    def test_dialog_queue_rendered(self):
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='click',
                                  method='css selector', value='#del-btn')
        RecordStep.objects.create(session=self.session, seq=3, action='dialog',
                                  extra={'type': 'confirm', 'message': '确定删除吗？',
                                         'action': 'accept', 'prompt_text': ''})
        RecordStep.objects.create(session=self.session, seq=4, action='dialog',
                                  extra={'type': 'prompt', 'message': '请输入代号',
                                         'action': 'accept', 'prompt_text': '007'})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn('install_dialog_expectations', script)
        self.assertIn('assert_dialogs_consumed(page)', script)
        # 队列负载按序（confirm 在 prompt 前）
        ci = script.index("'type': 'confirm'")
        pi = script.index("'type': 'prompt'")
        self.assertLess(ci, pi)
        self.assertIn("'prompt_text': '007'", script)
        # install 调用在 run() 内、首个动作步骤（open）之前（import 行也有函数名，锚调用形态）
        call_at = script.index('install_dialog_expectations(page, [')
        self.assertLess(script.index('def run('), call_at)
        self.assertLess(call_at, script.index('page.goto'))
        self.assertLess(script.index('assert_dialogs_consumed(page)'), script.index('return True'))
        ast.parse(script)

    def test_key_press_rendered(self):
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='key_press',
                                  method='css selector', value='#fm-pass',
                                  extra={'key': 'Enter'})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn('from tools import find_element, tool_get_object, healed_click, healed_fill, press_key', script)
        # 焦点保真修订：value 非空 → focus 字典（locator.press 焦点+按键一步）
        self.assertIn("press_key(page, 'Enter', '焦点 css selector=#fm-pass', "
                      "focus={'method': 'css selector', 'value': '#fm-pass', 'elem_index': 0})", script)
        ast.parse(script)

    def test_key_press_empty_focus_rendered(self):
        """录制时焦点在 body（value 空）→ focus=None（blur 复现空按，会话 172 实证）"""
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='key_press',
                                  method='', value='', extra={'key': 'Enter'})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("press_key(page, 'Enter', 'Enter', focus=None)", script)
        ast.parse(script)

    def test_key_press_linked_uses_library_ref(self):
        """US-ELEM-04 审查修复：绑定 key_press 生成 tool_get_object 真引用
        （含停用阻断、库改定位脚本不动），不再内联步骤旧定位；label 用元素名"""
        el = Element.objects.create(project=self.project, name='密码框',
                                    method='css selector', value='#pwd')
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='key_press',
                                  method='css selector', value='#stale', element=el,
                                  extra={'key': 'Enter', 'press_count': 2})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("press_key(page, 'Enter', '密码框', "
                      f"focus=tool_get_object(client, {el.id}), press_count=2)", script)
        self.assertNotIn("#stale", script)
        ast.parse(script)

    def test_dblclick_rendered(self):
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='dblclick',
                                  method='css selector', value='#tree-root')
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("find_element(page, {'method': 'css selector', 'value': '#tree-root', 'elem_index': 0}).dblclick()", script)
        ast.parse(script)

    def test_linked_dblclick_renders_healed(self):
        """命中元素库的双击 → healed_dblclick（自愈写法）"""
        el = Element.objects.create(project=self.project, name='树节点',
                                    method='css selector', value='#tree-root')
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='dblclick',
                                  method='css selector', value='#tree-root', element=el)
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn('healed_dblclick(page, client, %d, run_id=run_id, case_id=case_id)' % el.id, script)
        self.assertIn('healed_dblclick', script.split('def run(')[0])  # import 行含
        ast.parse(script)

    def test_normalize_orthogonal(self):
        """dialog/key_press/dblclick 不被预合并（BR-10 正交）"""
        steps = [
            {'seq': 1, 'action': 'open', 'value': 'https://e.com'},
            {'seq': 2, 'action': 'dialog', 'extra': {'type': 'confirm', 'action': 'accept'}},
            {'seq': 3, 'action': 'key_press', 'method': 'css selector', 'value': '#a', 'extra': {'key': 'Tab'}},
            {'seq': 4, 'action': 'dblclick', 'method': 'css selector', 'value': '#b'},
        ]
        out = normalize_steps(steps)
        self.assertEqual([s['action'] for s in out], ['open', 'dialog', 'key_press', 'dblclick'])

    def test_normalize_dblclick_paired_clicks_dropped(self):
        """双击前同目标 click 归并丢弃（浏览器双击伴随 click 事件；不同目标不误伤）"""
        steps = [
            {'seq': 1, 'action': 'open', 'value': 'https://e.com'},
            {'seq': 2, 'action': 'click', 'method': 'css selector', 'value': '#tree'},
            {'seq': 3, 'action': 'click', 'method': 'css selector', 'value': '#tree'},
            {'seq': 4, 'action': 'dblclick', 'method': 'css selector', 'value': '#tree'},
            {'seq': 5, 'action': 'click', 'method': 'css selector', 'value': '#other'},
        ]
        out = normalize_steps(steps)
        actions = [(s['action'], s.get('value')) for s in out]
        self.assertEqual(actions, [('open', 'https://e.com'),
                                   ('dblclick', '#tree'),
                                   ('click', '#other')])


class DialogPromptMaskTest(TestCase):
    """prompt 敏感启发式掩码（BR-9）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com',
            status='recording', created_by=self.user)
        self.svc = RecordSessionService()

    def test_password_prompt_masked(self):
        self.svc._save_step(self.session.id, {
            'action': 'dialog',
            'extra': {'type': 'prompt', 'message': '请输入管理员密码',
                      'action': 'accept', 'prompt_text': 'Admin@123'}})
        step = self.session.steps.get()
        self.assertEqual(step.extra['prompt_text'], '***')
        self.assertTrue(step.extra['sensitive'])

    def test_normal_prompt_untouched(self):
        self.svc._save_step(self.session.id, {
            'action': 'dialog',
            'extra': {'type': 'prompt', 'message': '请输入代号',
                      'action': 'accept', 'prompt_text': '007'}})
        step = self.session.steps.get()
        self.assertEqual(step.extra['prompt_text'], '007')
        self.assertNotIn('sensitive', step.extra)
