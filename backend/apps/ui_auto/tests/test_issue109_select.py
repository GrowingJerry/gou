"""#109 原生 select：生成脚本模板（未链接 / 元素库链接）与语法有效性。"""
import ast

from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.script_generator import ScriptGenerator


class SelectOptionRenderTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='select109', password='12345')
        self.project = Project.objects.create(name='P109', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S109', host='https://e.com',
            status='stopped', created_by=self.user)

    def _script(self):
        return ScriptGenerator.generate_for_session(self.session.id)['script']

    def test_unlinked_select_uses_smart_helper(self):
        RecordStep.objects.create(
            session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(
            session=self.session, seq=2, action='select_option',
            method='css selector', value='#city', input_value='北京',
            extra={'option_value': 'bj'})

        script = self._script()

        self.assertIn('select_option_smart(find_element(page,', script)
        self.assertIn("'北京', 'bj'", script)
        import_line = next(
            line for line in script.splitlines() if line.startswith('from tools import'))
        self.assertIn('select_option_smart', import_line)
        ast.parse(script)

    def test_linked_select_uses_healed_helper(self):
        element = Element.objects.create(
            project=self.project, name='城市', method='css selector', value='#city')
        RecordStep.objects.create(
            session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(
            session=self.session, seq=2, action='select_option',
            method='css selector', value='#city', input_value='北京',
            extra={'option_value': 'bj'}, element=element)

        script = self._script()

        self.assertIn(f'healed_select_option(page, client, {element.id},', script)
        self.assertIn("option_value='bj'", script)
        self.assertIn('healed_select_option, select_option_smart', script)
        ast.parse(script)

    def test_legacy_input_on_select_renders_select(self):
        """#109 存量兼容：旧 input 步 tag_html 为 select → 生成 select 语义，不再 fill()"""
        RecordStep.objects.create(
            session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(
            session=self.session, seq=2, action='input',
            method='css selector', value='#city', input_value='北京',
            tag_html='<select id="city"><option value="bj">北京</option></select>')

        script = self._script()

        self.assertIn('select_option_smart(find_element(page,', script)
        self.assertNotIn('.fill(', script)
        ast.parse(script)

    def test_legacy_linked_input_on_select_uses_healed_select(self):
        element = Element.objects.create(
            project=self.project, name='城市', method='css selector', value='#city')
        RecordStep.objects.create(
            session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(
            session=self.session, seq=2, action='input',
            method='css selector', value='#city', input_value='北京',
            tag_html='<select id="city"><option value="bj">北京</option></select>',
            element=element)

        script = self._script()

        self.assertIn(f'healed_select_option(page, client, {element.id},', script)
        self.assertNotIn('.fill(', script)
        ast.parse(script)

    def test_select_option_supports_var_reference(self):
        """#109 × US-REUSE-02：select 的 label 支持 {{var.x}} 引用"""
        RecordStep.objects.create(
            session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(
            session=self.session, seq=2, action='select_option',
            method='css selector', value='#city', input_value='{{var.city}}',
            extra={'option_value': 'bj'})

        script = self._script()

        self.assertIn("__vars['city']", script)
        self.assertIn('__vars = {}', script)
        ast.parse(script)

    def test_action_display_chinese(self):
        """#109：ACTION_CHOICES 补齐后 get_action_display 返回中文（容错/提取文案用）"""
        step = RecordStep.objects.create(
            session=self.session, seq=1, action='select_option',
            method='css selector', value='#city', input_value='北京')
        self.assertEqual(step.get_action_display(), '选择')

    def test_select_option_step_fault_wrapped(self):
        """#109 × US-FAULT-01：select_option 属已知动作，可被容错包装。"""
        RecordStep.objects.create(
            session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(
            session=self.session, seq=2, action='select_option',
            method='css selector', value='#city', input_value='北京',
            extra={
                'option_value': 'bj',
                'fault': {'timeout': 5, 'retry': 1, 'continue_on_fail': False},
            })

        script = self._script()

        self.assertIn('run_fault_step', script)
        self.assertIn('select_option_smart', script)
        ast.parse(script)
