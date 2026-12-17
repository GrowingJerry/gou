"""issue #16 拖拽 SVG 画布超时修复测试（服务端面）。

覆盖：render drag 带 drop_position（三参形态/缺省两参/linked 起点同透传）+ 语法。
"""
import ast

from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.script_generator import ScriptGenerator


class DragDropPositionRenderTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com',
            status='stopped', created_by=self.user)

    def test_drag_with_drop_position_three_args(self):
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='drag',
                                  method='css selector', value='#svg-chip',
                                  extra={'target_method': 'css selector',
                                         'target_value': 'svg.moc-canvas-svg',
                                         'target_elem_index': 0,
                                         'drop_position': {'x_percent': '42.50', 'y_percent': '30.00'}})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("drag_element(page, {'method': 'css selector', 'value': '#svg-chip', 'elem_index': 0}, {'method': 'css selector', 'value': 'svg.moc-canvas-svg', 'elem_index': 0}, {'x_percent': '42.50', 'y_percent': '30.00'})", script)
        ast.parse(script)

    def test_drag_without_drop_position_two_args(self):
        """缺省 drop_position → 原两参形态（向后兼容）"""
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='drag',
                                  method='css selector', value='#a',
                                  extra={'target_method': 'css selector', 'target_value': '#b'})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("drag_element(page, {'method': 'css selector', 'value': '#a', 'elem_index': 0}, {'method': 'css selector', 'value': '#b', 'elem_index': 0})", script)
        self.assertNotIn('x_percent', script)
        ast.parse(script)

    def test_linked_drag_with_drop_position(self):
        """起点命中元素库 + drop_position：库引用形态同透传"""
        el = Element.objects.create(project=self.project, name='芯片',
                                    method='css selector', value='#svg-chip')
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='drag',
                                  method='css selector', value='#svg-chip', element=el,
                                  extra={'target_method': 'css selector',
                                         'target_value': 'svg.moc-canvas-svg',
                                         'drop_position': {'x_percent': '10.00', 'y_percent': '90.00'}})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn(f"drag_element(page, tool_get_object(client, {el.id}), {{'method': 'css selector', 'value': 'svg.moc-canvas-svg', 'elem_index': 0}}, {{'x_percent': '10.00', 'y_percent': '90.00'}})", script)
        ast.parse(script)

    def test_drag_target_in_iframe_carries_frame_chain(self):
        """终点在 iframe 内：extra.target_frame_chain 渲染为终点 dict 的 frame_chain"""
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='drag',
                                  method='css selector', value='#src',
                                  extra={'target_method': 'css selector',
                                         'target_value': '#drop-zone',
                                         'target_frame_chain': ['iframe#editor']})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("drag_element(page, {'method': 'css selector', 'value': '#src', 'elem_index': 0}, {'method': 'css selector', 'value': '#drop-zone', 'elem_index': 0, 'frame_chain': ['iframe#editor']})", script)
        ast.parse(script)
