"""US-RECORD-02 富交互动作测试（服务端面）。

覆盖：_render_step 三类新动作渲染（contextmenu/scroll/drag）、hover_chain 前置、
import 条件增补、normalize 穿透、语法可解析。
"""
import ast

from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.script_generator import ScriptGenerator
from apps.ui_auto.services.step_normalize import normalize_steps


class Record02RenderTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com',
            status='stopped', created_by=self.user)

    def test_contextmenu_rendered_right_click(self):
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='contextmenu',
                                  method='css selector', value='#ctx-area')
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("find_element(page, {'method': 'css selector', 'value': '#ctx-area', 'elem_index': 0}).click(button='right')", script)
        ast.parse(script)

    def test_scroll_rendered_with_delta_and_import(self):
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='scroll',
                                  method='css selector', value='#vlist',
                                  extra={'delta_y': 720})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn('from tools import find_element, tool_get_object, healed_click, healed_fill, scroll_region', script)
        self.assertIn("scroll_region(page, {'method': 'css selector', 'value': '#vlist', 'elem_index': 0}, 720)", script)
        ast.parse(script)

    def test_drag_rendered_with_target_and_import(self):
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='drag',
                                  method='css selector', value='#drag-a',
                                  extra={'target_method': 'css selector',
                                         'target_value': '#drag-b', 'target_elem_index': 0})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn('from tools import find_element, tool_get_object, healed_click, healed_fill, drag_element', script)
        self.assertIn("drag_element(page, {'method': 'css selector', 'value': '#drag-a', 'elem_index': 0}, {'method': 'css selector', 'value': '#drag-b', 'elem_index': 0})", script)
        ast.parse(script)

    def test_hover_chain_prepends_hover(self):
        """hover 依赖的菜单项点击：回放先补 hover 触发器展开菜单（BR-4）"""
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='click',
                                  method='text', value='导出数据',
                                  extra={'hover_chain': {'method': 'css selector',
                                                          'value': '#hover-trigger', 'elem_index': 0}})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        hover_line = "find_element(page, {'method': 'css selector', 'value': '#hover-trigger', 'elem_index': 0}).hover()"
        click_line = "find_element(page, {'method': 'text', 'value': '导出数据', 'elem_index': 0}).click()"
        self.assertIn(hover_line, script)
        self.assertIn(click_line, script)
        self.assertLess(script.index(hover_line), script.index(click_line))  # hover 在前
        ast.parse(script)

    def test_hover_chain_camelcase_normalized(self):
        """hover_chain 的 elemIndex（JS 驼峰）归一为 elem_index（验收修复：
        序号 >0 的触发器不归一，回放取错元素）"""
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='click',
                                  method='text', value='删除此项',
                                  extra={'hover_chain': {'method': 'css selector',
                                                          'value': '#ctx-area', 'elemIndex': 2}})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("'elem_index': 2", script)
        self.assertNotIn('elemIndex', script)
        ast.parse(script)

    def test_normalize_passes_new_actions_through(self):
        steps = [
            {'seq': 1, 'action': 'open', 'value': 'https://e.com'},
            {'seq': 2, 'action': 'contextmenu', 'method': 'css selector', 'value': '#a'},
            {'seq': 3, 'action': 'scroll', 'method': 'css selector', 'value': '#b', 'extra': {'delta_y': 300}},
            {'seq': 4, 'action': 'drag', 'method': 'css selector', 'value': '#c',
             'extra': {'target_method': 'css selector', 'target_value': '#d'}},
        ]
        out = normalize_steps(steps)
        self.assertEqual([s['action'] for s in out], ['open', 'contextmenu', 'scroll', 'drag'])

    def test_linked_contextmenu_renders_healed(self):
        """命中元素库的右键 → healed_contextmenu（自愈写法；库改定位脚本不动）"""
        el = Element.objects.create(project=self.project, name='右键目标',
                                    method='css selector', value='#ctx-area')
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='contextmenu',
                                  method='css selector', value='#ctx-area', element=el)
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn('healed_contextmenu(page, client, %d, run_id=run_id, case_id=case_id)' % el.id, script)
        self.assertIn('healed_contextmenu', script.split('def run(')[0])  # import 行含
        ast.parse(script)

    def test_linked_scroll_drag_render_library_ref(self):
        """命中元素库的 scroll/drag → tool_get_object 库引用形态"""
        el = Element.objects.create(project=self.project, name='滚动区',
                                    method='css selector', value='#vlist')
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='scroll',
                                  method='css selector', value='#vlist', element=el,
                                  extra={'delta_y': 300})
        RecordStep.objects.create(session=self.session, seq=3, action='drag',
                                  method='css selector', value='#vlist', element=el,
                                  extra={'target_method': 'css selector', 'target_value': '#t'})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        ref = f'tool_get_object(client, {el.id})'
        self.assertIn(f'scroll_region(page, {ref}, 300)', script)
        self.assertIn(f"drag_element(page, {ref}, {{'method': 'css selector', 'value': '#t', 'elem_index': 0}})", script)
        ast.parse(script)
