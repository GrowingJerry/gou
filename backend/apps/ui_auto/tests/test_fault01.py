"""US-FAULT-01 步骤级容错——生成器渲染与生成期校验测试。

覆盖：各动作容错包装形态（click/input/assert/open/switch_tab 赋值右值包法/wait）、
注释行留包装外、hover_chain 只包末条、零回归（无 fault 产物无 run_fault_step）、
import 面按需、提取步容错取值形态、BR-8 可选变量守卫（单变量/多变量 and/注释行不守卫）、
生成期校验族（dialog/未知动作/open+switch_tab 失败继续/内部协议页/脏数据）。
"""
import ast

from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.script_generator import ScriptGenerator


class Fault01GeneratorTest(TestCase):
    """生成器：extra.fault 容错包装渲染 + _validate_fault 校验族。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='Test Session',
            host='https://example.com', created_by=self.user)

    def _mk_step(self, seq, action, **kwargs):
        return RecordStep.objects.create(session=self.session, seq=seq, action=action, **kwargs)

    def _gen(self):
        return ScriptGenerator.generate_for_session(self.session.id)

    # ---------- 包装形态 ----------

    def test_wrap_click_inline_locator(self):
        """click 容错：find_element(...).click() 包进 run_fault_step，TODO 注释留包装外"""
        self._mk_step(1, 'click', method='css selector', value='#btn',
                      extra={'fault': {'timeout': 10, 'retry': 2, 'continue_on_fail': True}})
        script = self._gen()['script']
        self.assertIn('run_fault_step(page, lambda: find_element(page, '
                      "{'method': 'css selector', 'value': '#btn', 'elem_index': 0}).click(), "
                      "action='click', label='点击 css selector=#btn', "
                      'timeout=10, retry=2, continue_on_fail=True)', script)
        # 注释行在包装外（TODO 注释行的下一行即包装行；import 行含 run_fault_step 会干扰 index，按行断言）
        lines = script.split('\n')
        todo_idx = next(i for i, l in enumerate(lines) if '# TODO 未匹配元素库' in l)
        self.assertTrue(lines[todo_idx + 1].lstrip().startswith('run_fault_step(page, lambda:'))
        self.assertIn('run_fault_step', [l for l in lines if l.startswith('from tools import')][0])
        ast.parse(script)

    def test_wrap_partial_params_only_configured(self):
        """缺省=现状语义：仅配 timeout 时不带 retry/continue_on_fail 参数"""
        self._mk_step(1, 'input', method='css selector', value='#u', input_value='a',
                      extra={'fault': {'timeout': 5}})
        script = self._gen()['script']
        self.assertIn("run_fault_step(page, lambda: find_element(page, ", script)
        self.assertIn("fill('a'), action='input', label='输入 css selector=#u', "
                      "value='a', timeout=5)", script)
        self.assertNotIn('retry=', script)
        self.assertNotIn('continue_on_fail', script)
        ast.parse(script)

    def test_wrap_open_wait_and_assert(self):
        """open/wait/assert_text 包装形态；open 标签取 URL（无定位方式）"""
        self._mk_step(1, 'open', value='https://example.com',
                      extra={'fault': {'timeout': 15, 'retry': 1}})
        self._mk_step(2, 'wait', value='2', extra={'fault': {'timeout': 5}})
        self._mk_step(3, 'assert_text', method='css selector', value='#m', input_value='ok',
                      extra={'fault': {'continue_on_fail': True}})
        script = self._gen()['script']
        self.assertIn("run_fault_step(page, lambda: page.goto('https://example.com'), "
                      "action='open', label='打开URL https://example.com', timeout=15, retry=1)", script)
        self.assertIn("run_fault_step(page, lambda: page.wait_for_timeout(2000), "
                      "action='wait', label='等待 2', timeout=5)", script)
        self.assertIn("action='assert_text', label='文本断言 css selector=#m', "
                      "value='ok', continue_on_fail=True)", script)
        ast.parse(script)

    def test_fault_params_carry_key_name(self):
        """US-METRICS-03：容错行结果只有「成功（第 N 次尝试）」，键名靠 value= 带出。"""
        self._mk_step(1, 'key_press', method='css selector', value='#pwd',
                      extra={'key': 'Tab', 'fault': {'retry': 1}})
        script = self._gen()['script']
        # US-ELEM-04：key_press 已入 ACTION_CHOICES，label 随 get_action_display 中文化
        self.assertIn("action='key_press', label='按键 css selector=#pwd', "
                      "value='Tab', retry=1)", script)
        ast.parse(script)

    def test_wrap_switch_tab_assignment_rhs(self):
        """switch_tab 赋值语句：lambda 不能含赋值 → 包右值表达式（page = run_fault_step(...)）"""
        self._mk_step(1, 'switch_tab', extra={'tab_id': 'tab_2', 'fault': {'timeout': 8}})
        script = self._gen()['script']
        self.assertIn("page = run_fault_step(page, lambda: switch_tab(page, 'tab_2'), "
                      "action='switch_tab'", script)
        ast.parse(script)

    def test_wrap_click_with_hover_chain_only_last_stmt(self):
        """click+hover_chain 双语句：hover 前置留包装外，只包末条真实点击"""
        self._mk_step(1, 'click', method='css selector', value='#menu-item',
                      extra={'hover_chain': {'method': 'css selector', 'value': '#menu'},
                             'fault': {'retry': 1}})
        script = self._gen()['script']
        self.assertIn("find_element(page, {'method': 'css selector', 'value': '#menu', "
                      "'elem_index': 0}).hover()  # hover 前置（菜单展开）", script)
        self.assertNotIn("lambda: find_element(page, {'method': 'css selector', 'value': '#menu'", script)
        self.assertIn("run_fault_step(page, lambda: find_element(page, "
                      "{'method': 'css selector', 'value': '#menu-item', 'elem_index': 0}).click()",
                      script)
        ast.parse(script)

    def test_zero_regression_no_fault_no_wrapper(self):
        """零回归：无 fault 配置的产物无 run_fault_step（import 面也不带）"""
        self._mk_step(1, 'open', value='https://example.com')
        self._mk_step(2, 'click', method='css selector', value='#btn')
        self._mk_step(3, 'assert_text', method='css selector', value='#m', input_value='ok')
        script = self._gen()['script']
        self.assertNotIn('run_fault_step', script)
        self.assertNotIn('__vars.get(', script)
        ast.parse(script)

    # ---------- 提取步容错 + BR-8 守卫 ----------

    def test_extract_with_fault_renders_assignment_form(self):
        """提取步容错：__vars['x'] = run_fault_step(...) 取值形态（无 continue 不配守卫）"""
        self._mk_step(1, 'assert_text', method='css selector', value='#m', input_value='x',
                      extra={'extract_var': 'msg', 'fault': {'timeout': 5, 'retry': 1}})
        self._mk_step(2, 'assert_text', method='css selector', value='#r',
                      input_value='{{var.msg}}')
        script = self._gen()['script']
        self.assertIn("__vars['msg'] = run_fault_step(page, lambda: find_element(page, "
                      "{'method': 'css selector', 'value': '#m', 'elem_index': 0})"
                      ".inner_text().strip(), action='assert_text', label='提取变量 msg', "
                      "timeout=5, retry=1)  # US-REUSE-02 提取为变量", script)
        # 无 continue_on_fail → 提取失败照样抛出（fail-fast 现状），后续引用步无守卫
        self.assertNotIn('__vars.get(', script)
        ast.parse(script)

    def test_extract_continue_on_fail_guards_dependent_steps(self):
        """BR-8：提取步配失败继续 → 后续引用步外包 if 守卫跳过（容错包装在守卫内层），
        非依赖步不守卫"""
        self._mk_step(1, 'assert_text', method='css selector', value='#m', input_value='x',
                      extra={'extract_var': 'msg',
                             'fault': {'retry': 1, 'continue_on_fail': True}})
        self._mk_step(2, 'assert_text', method='css selector', value='#r',
                      input_value='{{var.msg}}', extra={'fault': {'timeout': 3}})
        self._mk_step(3, 'click', method='css selector', value='#after')
        script = self._gen()['script']
        self.assertIn("__vars.get('msg') is not None", script)
        guard_idx = script.index("if __vars.get('msg') is not None:")
        wrapped_idx = script.index('run_fault_step(page, lambda: assert_text')
        self.assertLess(guard_idx, wrapped_idx)  # 先守卫后包装
        # 守卫行缩进：source_step 与 if 各多一级缩进
        lines = script.split('\n')
        guard_line = next(i for i, l in enumerate(lines) if '__vars.get(' in l)
        self.assertTrue(lines[guard_line + 1].startswith('            run_fault_step'))
        # 非依赖步（click #after）不守卫
        self.assertIn("find_element(page, {'method': 'css selector', 'value': '#after', "
                      "'elem_index': 0}).click()", script)
        ast.parse(script)

    def test_multiple_optional_vars_guard_with_and(self):
        """多可选变量：同引用两个可选变量的步骤 → and 连接守卫"""
        self._mk_step(1, 'assert_text', method='css selector', value='#a', input_value='x',
                      extra={'extract_var': 'v1', 'fault': {'continue_on_fail': True}})
        self._mk_step(2, 'assert_text', method='css selector', value='#b', input_value='x',
                      extra={'extract_var': 'v2', 'fault': {'continue_on_fail': True}})
        self._mk_step(3, 'input', method='css selector', value='#n',
                      input_value='{{var.v1}}-{{var.v2}}')
        script = self._gen()['script']
        self.assertIn("if __vars.get('v1') is not None and __vars.get('v2') is not None:", script)
        ast.parse(script)

    def test_extract_self_line_not_guarded(self):
        """提取步自身是生产者：提取行不包守卫（即使其形态含 __vars['x']）"""
        self._mk_step(1, 'assert_text', method='css selector', value='#m', input_value='x',
                      extra={'extract_var': 'msg', 'fault': {'continue_on_fail': True}})
        script = self._gen()['script']
        for line in script.split('\n'):
            if '__vars[' in line and 'run_fault_step' in line:
                self.assertNotIn('__vars.get(', line)
        ast.parse(script)

    # ---------- 生成期校验族 ----------

    def test_validate_fault_dialog_step_rejected(self):
        """dialog 步配容错 → errors 不产出（无可执行语句）"""
        self._mk_step(1, 'dialog', extra={'type': 'alert', 'fault': {'timeout': 5}})
        result = self._gen()
        self.assertIsNone(result['script'])
        self.assertTrue(any('不能配置容错' in e for e in result['errors']))

    def test_validate_fault_open_switch_tab_no_continue(self):
        """open/switch_tab 配失败继续 → errors；仅超时/重试放行"""
        self._mk_step(1, 'open', value='https://example.com',
                      extra={'fault': {'continue_on_fail': True}})
        result = self._gen()
        self.assertIsNone(result['script'])
        self.assertTrue(any('不允许失败继续' in e for e in result['errors']))

        self.session.steps.all().delete()
        self._mk_step(1, 'switch_tab', extra={'tab_id': 't', 'fault': {'continue_on_fail': True}})
        result = self._gen()
        self.assertIsNone(result['script'])
        self.assertTrue(any('不允许失败继续' in e for e in result['errors']))

        self.session.steps.all().delete()
        self._mk_step(1, 'open', value='https://example.com',
                      extra={'fault': {'timeout': 10, 'retry': 1}})
        self.assertIsNone(self._gen().get('errors'))

    def test_validate_fault_internal_protocol_open_rejected(self):
        """内部协议页 open（chrome:// 等纯注释行）配容错 → errors"""
        self._mk_step(1, 'open', value='chrome://newtab', extra={'fault': {'timeout': 5}})
        result = self._gen()
        self.assertIsNone(result['script'])
        self.assertTrue(any('内部协议页' in e for e in result['errors']))

    def test_validate_fault_dirty_non_dict_rejected(self):
        """存量脏数据：fault 非 dict → errors（正常路径由 serializer 拦，生成期双闸）"""
        self._mk_step(1, 'click', method='css selector', value='#b', extra={'fault': 'oops'})
        result = self._gen()
        self.assertIsNone(result['script'])
        self.assertTrue(any('容错配置格式非法' in e for e in result['errors']))

    def test_validate_fault_unknown_action_rejected(self):
        """未知动作步配容错 → errors"""
        step = self._mk_step(1, 'click', method='css selector', value='#b',
                             extra={'fault': {'timeout': 1}})
        step.action = 'mystery'  # 绕过 choices 直写（模拟存量/未来动作）
        step.save(update_fields=['action'])
        result = self._gen()
        self.assertIsNone(result['script'])
        self.assertTrue(any('不能配置容错' in e for e in result['errors']))

    def test_validate_fault_hover_step_accepted(self):
        """#110：hover 是带定位可执行动作，允许配置容错"""
        self._mk_step(1, 'open', value='https://example.com')
        self._mk_step(2, 'hover', method='css selector', value='#avatar',
                      extra={'fault': {'timeout': 5}})
        self.assertIsNone(self._gen().get('errors'))
