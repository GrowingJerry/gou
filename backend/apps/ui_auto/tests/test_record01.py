"""US-RECORD-01 标签页跟踪与切换测试（服务端面）。

覆盖：_save_step 断流插入 switch_tab（变 tab 插入/同 tab 不插/首步 tab_1 不插/seq 连排/
去重不受影响）、生成端 switch_tab 渲染 + import 行、normalize 穿透。
"""
from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import RecordSession, RecordStep
from apps.ui_auto.services.recorder_service import RecordSessionService
from apps.ui_auto.services.script_generator import ScriptGenerator
from apps.ui_auto.services.step_normalize import normalize_steps


class SaveStepTabSwitchTest(TestCase):
    """断流插入（BR-5）：tab_id 变化处自动落 switch_tab 步骤。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com',
            status='recording', created_by=self.user)
        self.svc = RecordSessionService()  # 独立实例（_tab_state 隔离）

    def _send(self, action, value='', tab_id=None):
        data = {'action': action, 'value': value, 'method': 'css selector'}
        if tab_id:
            data['extra'] = {'tab_id': tab_id}
        self.svc._save_step(self.session.id, data)

    def test_first_step_tab1_no_switch(self):
        """首步 tab_1（或无 tab_id）不插 switch_tab"""
        self._send('open', 'https://e.com')
        self._send('click', '#a')
        actions = list(self.session.steps.values_list('action', flat=True))
        self.assertEqual(actions, ['open', 'click'])

    def test_tab_change_inserts_switch(self):
        """tab 变化断流：switch_tab 插在动作步骤前（seq 连排）"""
        self._send('open', 'https://e.com')
        self._send('click', '#a', tab_id='tab_1')
        self._send('click', '#b', tab_id='tab_2')   # 断流点
        steps = list(self.session.steps.order_by('seq')
                     .values_list('seq', 'action', 'extra'))
        actions = [(s[1], s[2]) for s in steps]
        self.assertEqual([a for a, _ in actions],
                         ['open', 'click', 'switch_tab', 'click'])
        switch = [s for s in steps if s[1] == 'switch_tab'][0]
        self.assertEqual(switch[2], {'tab_id': 'tab_2'})
        self.assertEqual([s[0] for s in steps], [1, 2, 3, 4])  # seq 连排

    def test_same_tab_no_repeat_switch(self):
        """同 tab 连续步骤不重复插 switch_tab（幂等约束）"""
        self._send('click', '#a', tab_id='tab_1')
        self._send('click', '#b', tab_id='tab_2')
        self._send('input', '#c', tab_id='tab_2')   # 同 tab 不插
        self._send('click', '#d', tab_id='tab_1')   # 切回主 tab 插一条
        actions = list(self.session.steps.order_by('seq').values_list('action', flat=True))
        self.assertEqual(actions,
                         ['click', 'switch_tab', 'click', 'input', 'switch_tab', 'click'])

    def test_dedup_unaffected_by_switch(self):
        """既有 2s 去重对同 tab 相同步骤仍生效"""
        self._send('open', 'https://e.com')          # 建会话 tab 状态（tab_1）
        self._send('click', '#a', tab_id='tab_2')    # switch_tab + click
        self._send('click', '#a', tab_id='tab_2')    # 去重丢弃（断流判定在去重之后，不重复插）
        self.assertEqual(self.session.steps.count(), 3)  # open + switch_tab + click


class SwitchTabRenderTest(TestCase):
    """生成端 switch_tab 渲染（BR-8 回放消费形态）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com',
            status='stopped', created_by=self.user)

    def test_switch_tab_rendered_and_imported(self):
        RecordStep.objects.create(session=self.session, seq=1, action='open',
                                  value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='switch_tab',
                                  extra={'tab_id': 'tab_2'})
        RecordStep.objects.create(session=self.session, seq=3, action='click',
                                  method='css selector', value='#btn')
        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        self.assertIn('from tools import find_element, tool_get_object, healed_click, healed_fill, switch_tab', script)
        self.assertIn("page = switch_tab(page, 'tab_2')", script)
        import ast
        ast.parse(script)

    def test_no_switch_tab_import_unchanged(self):
        """无 switch_tab 步骤时 import 行保持原样（兼容约束）"""
        RecordStep.objects.create(session=self.session, seq=1, action='open',
                                  value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='click',
                                  method='css selector', value='#btn')
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn('from tools import find_element, tool_get_object, healed_click, healed_fill  #', script)
        self.assertNotIn('switch_tab(page', script)

    def test_normalize_passes_switch_tab_through(self):
        """预合并穿透：switch_tab 不被合并/丢弃（PIPELINE-01 兼容）"""
        steps = [
            {'seq': 1, 'action': 'open', 'value': 'https://e.com'},
            {'seq': 2, 'action': 'switch_tab', 'extra': {'tab_id': 'tab_2'}},
            {'seq': 3, 'action': 'click', 'method': 'css selector', 'value': '#a', 'extra': {'tab_id': 'tab_2'}},
        ]
        out = normalize_steps(steps)
        actions = [s['action'] for s in out]
        self.assertIn('switch_tab', actions)
        self.assertEqual(len(out), 3)

    def test_internal_scheme_open_skipped(self):
        """内部协议页 open（chrome://newtab 等）渲染为注释行，不生成 goto（验收修复）"""
        RecordStep.objects.create(session=self.session, seq=1, action='open',
                                  value='http://192.168.3.34:5173/tab-demo.html')
        RecordStep.objects.create(session=self.session, seq=2, action='open',
                                  value='chrome://newtab/')
        RecordStep.objects.create(session=self.session, seq=3, action='open',
                                  value='https://www.baidu.com/')
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("page.goto('http://192.168.3.34:5173/tab-demo.html')", script)
        self.assertNotIn("page.goto('chrome://newtab/')", script)
        self.assertIn('# 跳过内部协议页导航：chrome://newtab/', script)
        self.assertIn("page.goto('https://www.baidu.com/')", script)
        import ast
        ast.parse(script)
