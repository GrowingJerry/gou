"""US-REUSE-02 数据驱动参数化与动态值变量（手动版）——生成器 + data_sheet PATCH 测试。

覆盖：param 标记渲染 '{{param.x}}' 字面值占位（忽略原 input_value、不唯一化）、
{{var.x}} 纯引用裸表达式与混合文本 f-string（input 与 assert_text 期望值同规则）、
extract_var 提取行形态（内联 elem_dict / tool_get_object 库引用）、__vars 初始化行
按需生成、rel_date 识别（YYYY-MM-DD / YYYY/M/D / 负偏移 / 非纯日期与非法日期不转，
import 按需加 rel_date）、生成期校验（var 引用无提取步降级 warning——#40 前置注入合法；
param 引用无标记步 / 参数名变量名重名 / 提取标记落在非白名单动作仍 error——
extract 仅限 assert_text/assert_visible）、用例 PATCH data_sheet（保存回显 / 超 50 行 400 /
非列表 400）。
"""
import ast
from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.services.script_generator import ScriptGenerator

VARS_INIT = '__vars = {}  # US-REUSE-02 运行时变量（组内隔离，执行端每组重置）'
EXTRACT_TAIL = '.inner_text().strip()  # US-REUSE-02 提取为变量'


class Reuse02GeneratorTest(TestCase):
    """生成器：param/var/extract/rel_date 渲染 + 生成期校验。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='Test Session',
            host='https://example.com', created_by=self.user)
        self.el_name = Element.objects.create(
            project=self.project, name='project_name', page='form',
            method='css selector', value='#project_name',
            tag_html='<input id="project_name" name="name"/>')
        self.el_msg = Element.objects.create(
            project=self.project, name='msg', page='form',
            method='css selector', value='#msg',
            tag_html='<div id="msg"></div>')

    def _mk_step(self, seq, action, **kwargs):
        return RecordStep.objects.create(session=self.session, seq=seq, action=action, **kwargs)

    # ---------- param 标记 ----------

    def test_param_marker_renders_literal_placeholder(self):
        """input 步 extra.param_name → 忽略原 input_value，渲染 '{{param.x}}' 字面值占位；
        名称类字段也不再唯一化（占位即终态，执行端逐组替换）"""
        self._mk_step(1, 'input', method='css selector', value='#project_name',
                      input_value='录制原值', element=self.el_name,
                      extra={'param_name': 'project_name'})
        result = ScriptGenerator.generate_for_session(self.session.id, {'unique_input': True})
        script = result['script']
        self.assertIn(f"healed_fill(page, client, {self.el_name.id}, '{{{{param.project_name}}}}', "
                      f"run_id=run_id, case_id=case_id)", script)
        self.assertNotIn('录制原值', script)
        self.assertNotIn('__unique_suffix', script)
        # 无 var 引用族 → 不生成 __vars 初始化行
        self.assertNotIn(VARS_INIT, script)
        ast.parse(script)

    def test_param_marker_unlinked_inline(self):
        """未命中元素库的参数标记步：内联定位 fill('{{param.x}}')"""
        self._mk_step(1, 'input', method='css selector', value='#title',
                      input_value='x', extra={'param_name': 'title'})
        result = ScriptGenerator.generate_for_session(self.session.id)
        self.assertIn("find_element(page, {'method': 'css selector', 'value': '#title', "
                      "'elem_index': 0}).fill('{{param.title}}')", result['script'])
        ast.parse(result['script'])

    def test_param_reference_kept_literal_when_marked(self):
        """他步 input_value 直接写 {{param.x}} 引用（已有对应标记步）→ 字面值原样保留，
        供执行端 _render_params 逐组替换；生成期不报错"""
        self._mk_step(1, 'input', method='css selector', value='#project_name',
                      input_value='v', element=self.el_name, extra={'param_name': 'project_name'})
        self._mk_step(2, 'assert_text', method='css selector', value='#msg',
                      input_value='创建成功{{param.project_name}}', element=self.el_msg)
        result = ScriptGenerator.generate_for_session(self.session.id)
        self.assertNotIn('errors', result)
        self.assertIn(f"assert_text(page, tool_get_object(client, {self.el_msg.id}), "
                      f"'创建成功{{{{param.project_name}}}}')", result['script'])
        ast.parse(result['script'])

    # ---------- var 引用 / extract 提取 ----------

    def test_extract_line_inline_and_linked(self):
        """extract_var 步 → 提取行替代原动作；未命中用内联 elem_dict，命中用 tool_get_object。
        白名单收紧（EXTRACTABLE_ACTIONS）后提取标记仅落在 assert_text/assert_visible 纯读取步"""
        self._mk_step(1, 'assert_text', method='css selector', value='#order_no',
                      input_value='单号文本', extra={'extract_var': 'order_no'})
        self._mk_step(2, 'assert_visible', method='css selector', value='#msg',
                      element=self.el_msg, extra={'extract_var': 'msg_text'})
        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        self.assertIn("__vars['order_no'] = find_element(page, {'method': 'css selector', "
                      f"'value': '#order_no', 'elem_index': 0}}){EXTRACT_TAIL}", script)
        self.assertIn(f"__vars['msg_text'] = find_element(page, tool_get_object(client, "
                      f"{self.el_msg.id})){EXTRACT_TAIL}", script)
        # 原动作被替代（提取步不再产出断言调用），断言 import 也随 G1「用到才引」不出现
        self.assertNotIn('assert_text(page', script)
        self.assertNotIn('assert_visible(page', script)
        self.assertNotIn(', assert_text', script)
        self.assertNotIn(', assert_visible', script)
        # var 引用族 → __vars 初始化行 + find_element import 随行
        self.assertIn(VARS_INIT, script)
        self.assertIn('from tools import find_element', script)
        ast.parse(script)

    def test_var_pure_reference_input_and_assert(self):
        """{{var.x}} 纯引用 → __vars['x'] 裸表达式（input 填充值与 assert_text 期望值同规则）"""
        self._mk_step(1, 'assert_text', method='css selector', value='#order_no',
                      input_value='单号文本', extra={'extract_var': 'order_no'})
        self._mk_step(2, 'input', method='css selector', value='#note',
                      input_value='{{var.order_no}}')
        self._mk_step(3, 'assert_text', method='css selector', value='#msg',
                      input_value='{{var.order_no}}', element=self.el_msg)
        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        self.assertIn("fill(__vars['order_no'])", script)
        self.assertIn(f"assert_text(page, tool_get_object(client, {self.el_msg.id}), "
                      f"__vars['order_no'])", script)
        self.assertEqual(script.count(VARS_INIT), 1)
        ast.parse(script)

    def test_var_mixed_text_renders_fstring(self):
        """混合文本 {{var.x}} → f-string：var 引用转 __vars 下标表达式，字面段原样"""
        self._mk_step(1, 'assert_text', method='css selector', value='#order_no',
                      input_value='单号文本', extra={'extract_var': 'order_no'})
        self._mk_step(2, 'input', method='css selector', value='#note',
                      input_value='单号{{var.order_no}}已创建')
        self._mk_step(3, 'assert_text', method='css selector', value='#msg',
                      input_value='前缀{{var.order_no}}后缀')
        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        self.assertIn('fill(f\'单号{__vars["order_no"]}已创建\')', script)
        self.assertIn("assert_text(page, {'method': 'css selector', 'value': '#msg', "
                      "'elem_index': 0}, f'前缀{__vars[\"order_no\"]}后缀')", script)
        ast.parse(script)

    def test_mixed_param_and_var_in_one_value(self):
        """同一值内 {{param.x}} + {{var.x}} 混合：var 转 f-string 表达式，param 占位
        原样保留（f-string 内 {{ }} 即字面花括号，执行端 _render_params 文本替换仍命中）"""
        self._mk_step(1, 'assert_text', method='css selector', value='#order_no',
                      input_value='单号文本', extra={'extract_var': 'order_no'})
        self._mk_step(2, 'input', method='css selector', value='#project_name',
                      input_value='v', element=self.el_name, extra={'param_name': 'project_name'})
        self._mk_step(3, 'input', method='css selector', value='#note',
                      input_value='{{param.project_name}}-{{var.order_no}}')
        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        self.assertNotIn('errors', result)
        self.assertIn('fill(f\'{{param.project_name}}-{__vars["order_no"]}\')', script)
        # 模拟执行端逐组文本替换后仍是合法 f-string
        ast.parse(script.replace('{{param.project_name}}', '项目A'))

    # ---------- rel_date ----------

    def test_rel_date_dash_and_slash_forms(self):
        """纯日期输入（YYYY-MM-DD / YYYY/M/D 单位数）→ rel_date(N)，import 按需加 rel_date"""
        base = self.session.created_at.date()
        future = base + timedelta(days=5)
        past = base - timedelta(days=3)
        self._mk_step(1, 'input', method='css selector', value='#d1',
                      input_value=future.strftime('%Y-%m-%d'))
        # 斜杠 + 月日单位数形态，且为负偏移
        self._mk_step(2, 'input', method='css selector', value='#d2',
                      input_value=f'{past.year}/{past.month}/{past.day}')
        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        self.assertIn("fill(rel_date(5))", script)
        self.assertIn("fill(rel_date(-3))", script)
        self.assertIn('from tools import find_element, tool_get_object, healed_click, healed_fill, rel_date', script)
        self.assertNotIn(VARS_INIT, script)
        ast.parse(script)

    def test_rel_date_non_pure_and_invalid_not_converted(self):
        """非纯日期全匹配（带时间/带前缀文本）与非法日历日（2026-13-40）不转 rel_date"""
        self._mk_step(1, 'input', method='css selector', value='#d1',
                      input_value='2026-09-28 10:00')
        self._mk_step(2, 'input', method='css selector', value='#d2',
                      input_value='截止2026-09-28')
        self._mk_step(3, 'input', method='css selector', value='#d3',
                      input_value='2026-13-40')
        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        self.assertNotIn('rel_date', script)
        self.assertIn("fill('2026-09-28 10:00')", script)
        self.assertIn("fill('截止2026-09-28')", script)
        self.assertIn("fill('2026-13-40')", script)
        ast.parse(script)

    # ---------- 生成期 errors/warnings ----------

    def test_warns_var_ref_without_extract_step(self):
        """{{var.x}} 引用无对应 extract_var 步 → 降级 warning：生成成功不阻断（#40 前置
        用例注入是合法消费场景），warnings 含注入提示；引用照常渲染为 __vars 取值"""
        self._mk_step(1, 'input', method='css selector', value='#note',
                      input_value='{{var.ghost}}')
        result = ScriptGenerator.generate_for_session(self.session.id)
        self.assertNotIn('errors', result)
        self.assertIsNotNone(result['script'])
        self.assertTrue(any('var.ghost' in w and '前置用例注入' in w
                            for w in result['warnings']))
        self.assertIn("__vars['ghost']", result['script'])
        ast.parse(result['script'])

    def test_errors_param_ref_without_marker_step(self):
        """#114 口径变更：断言期望的 {{param.x}} 属期望值列，不需要参数标记步；
        非断言步（input）的参数引用仍须有标记步（维持原校验）"""
        self._mk_step(1, 'assert_text', method='css selector', value='#msg',
                      input_value='你好{{param.ghost}}', element=self.el_msg)
        result = ScriptGenerator.generate_for_session(self.session.id)
        self.assertIsNotNone(result['script'])
        self.assertIn("'你好{{param.ghost}}'", result['script'])

        self.session.steps.all().delete()
        self._mk_step(1, 'input', method='css selector', value='#project_name',
                      input_value='hello{{param.ghost}}', element=self.el_name)
        result = ScriptGenerator.generate_for_session(self.session.id)
        self.assertIsNone(result['script'])
        self.assertTrue(any('param.ghost' in e and '参数标记' in e for e in result['errors']))

    def test_errors_param_var_name_collision(self):
        """参数名与变量名重名 → 返回 errors 不产出脚本"""
        self._mk_step(1, 'input', method='css selector', value='#project_name',
                      input_value='v', element=self.el_name, extra={'param_name': 'dup'})
        self._mk_step(2, 'assert_text', method='css selector', value='#msg',
                      input_value='x', extra={'extract_var': 'dup'})
        result = ScriptGenerator.generate_for_session(self.session.id)
        self.assertIsNone(result['script'])
        self.assertTrue(any('重名' in e and 'dup' in e for e in result['errors']))

    def test_errors_extract_on_side_effect_action(self):
        """extract_var 标记落在 click/input 等副作用动作 → 返回 errors 不产出脚本
        （提取行替代原动作会破坏流程：click 被吞则其触发的对话框期望悬空，会话 208 实证）"""
        self._mk_step(1, 'click', method='css selector', value='#del',
                      extra={'extract_var': 't1'})
        self._mk_step(2, 'input', method='css selector', value='#note',
                      input_value='v', extra={'extract_var': 't2'})
        self._mk_step(3, 'assert_text', method='css selector', value='#ok',
                      input_value='x', extra={'extract_var': 't3'})
        result = ScriptGenerator.generate_for_session(self.session.id)
        self.assertIsNone(result['script'])
        # 两个副作用动作各报一条且带步骤序号与动作名；白名单内的 assert_text 标记不报错
        self.assertTrue(any('步骤 1' in e and '点击' in e and '不能提取为变量' in e
                            for e in result['errors']))
        self.assertTrue(any('步骤 2' in e and '输入' in e and '不能提取为变量' in e
                            for e in result['errors']))
        self.assertFalse(any('步骤 3' in e for e in result['errors']))


class DataSheetAPITest(TestCase):
    """用例 PATCH data_sheet：保存回显 / 行上限 50 / 非列表 400。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='数据驱动用例', created_by=self.user)
        self.url = f'/api/v1/ui/cases/{self.case.id}/'
        self.client.force_authenticate(user=self.user)

    def test_patch_data_sheet_saved_and_echoed(self):
        """正常保存：落库 + 响应回显 data_sheet；GET 详情同样带出（序列化字段可读写）"""
        rows = [{'project_name': '项目A', 'count': '1'}, {'project_name': '项目B', 'count': '2'}]
        response = self.client.patch(self.url, {'data_sheet': rows}, format='json')
        self.assertEqual(response.status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(self.case.data_sheet, rows)
        self.assertEqual(response.data['data']['data_sheet'], rows)
        resp_get = self.client.get(self.url)
        self.assertEqual(resp_get.data['data']['data_sheet'], rows)

    def test_patch_data_sheet_over_limit_400(self):
        """行上限 50：51 行 → 400 且不落库；50 行边界 → 200"""
        rows_51 = [{'project_name': f'P{i}'} for i in range(51)]
        response = self.client.patch(self.url, {'data_sheet': rows_51}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('50', response.data['message'])
        self.case.refresh_from_db()
        self.assertEqual(self.case.data_sheet, [])
        rows_50 = [{'project_name': f'P{i}'} for i in range(50)]
        response = self.client.patch(self.url, {'data_sheet': rows_50}, format='json')
        self.assertEqual(response.status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(len(self.case.data_sheet), 50)

    def test_patch_data_sheet_non_list_400(self):
        """非列表（字符串/字典）→ 400 且不落库"""
        for bad in ('not-a-list', {'project_name': 'A'}):
            response = self.client.patch(self.url, {'data_sheet': bad}, format='json')
            self.assertEqual(response.status_code, 400, f'{bad!r} 应返回 400')
        self.case.refresh_from_db()
        self.assertEqual(self.case.data_sheet, [])
