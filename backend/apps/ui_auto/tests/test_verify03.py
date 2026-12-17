"""单步 debug 回放测试（US-VERIFY-03）。

覆盖：解释器与 _render_step 对拍一致性（R-6）、client shim（get_element 直读 ORM、
self_heal 复用 element_channel 共享回写口径：版本+审计/冲突不改库）、服务生命周期
（mock 浏览器全链路创建/单步/暂停/restart/stop）、游标语义（成功推进/失败停步/rerun
不进位）、stale 判定、secrets 内存态、端点校验面（recording 中/无步骤/无 host/409 幂等/步骤归属）。
"""
import ast
import threading
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import (
    AuthProfile, Element, ElementChangeLog, RecordSession, RecordStep,
)
from apps.ui_auto.services.debug_interpreter import (
    DebugPlatformClient, StepContext, dialog_expectations_of, execute_step,
)
from apps.ui_auto.services.debug_service import DebugSessionService
from apps.ui_auto.services.script_generator import ScriptGenerator

ANY = object()


def _mock_playwright():
    page = MagicMock(name='page')
    page.url = 'http://x.com/'
    context = MagicMock(name='context')
    context.new_page.return_value = page
    browser = MagicMock(name='browser')
    browser.new_context.return_value = context
    pw = MagicMock(name='playwright')
    pw.chromium.launch.return_value = browser
    cm = MagicMock(name='sync_playwright_cm')
    cm.start.return_value = pw
    return page, cm


def make_fixtures(tc):
    """三个测试类共用的 fixture（User/Project/RecordSession）。"""
    tc.user = User.objects.create_user(username='testuser', password='12345')
    tc.project = Project.objects.create(name='P', owner=tc.user)
    tc.session = RecordSession.objects.create(
        project=tc.project, name='S', host='http://x.com/', status='stopped',
        created_by=tc.user)


def mk_step(session, seq, action, **kw):
    return RecordStep.objects.create(session=session, seq=seq, action=action, **kw)


class BaseDebugTest(TestCase):
    def setUp(self):
        make_fixtures(self)

    def mk_step(self, seq, action, **kw):
        return mk_step(self.session, seq, action, **kw)


class InterpreterParityTest(BaseDebugTest):
    """R-6 对拍：解释器调用形态与 _render_step 生成文本同语义。"""

    def test_click_inline_matches_generator(self):
        s = self.mk_step(1, 'click', method='css selector', value='#a', elem_index=1)
        with patch('client_runtime.public.tools.find_element') as mock_fe:
            execute_step(MagicMock(name='page'), s, StepContext(MagicMock()))
        args = mock_fe.call_args[0]
        self.assertEqual(args[1]['value'], '#a')
        self.assertEqual(args[1]['elem_index'], 1)
        mock_fe.return_value.click.assert_called_once_with()
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("find_element(page, {'method': 'css selector', 'value': '#a', 'elem_index': 1}).click()",
                      script)

    def test_click_linked_healed(self):
        el = Element.objects.create(
            project=self.project, name='btn', method='css selector', value='#a')
        s = self.mk_step(1, 'click', method='css selector', value='#a', element=el)
        ctx = StepContext(MagicMock())
        with patch('client_runtime.public.tools.healed_click') as mock_healed:
            execute_step(MagicMock(), s, ctx)
        mock_healed.assert_called_once()
        args = mock_healed.call_args[0]
        self.assertIs(args[1], ctx.client)
        self.assertEqual(args[2], el.id)

    def test_input_masked_uses_secret_value(self):
        s = self.mk_step(1, 'input', method='css selector', value='#p',
                         input_value='***', extra={'sensitive': True})
        with patch('client_runtime.public.tools.find_element') as mock_fe:
            execute_step(MagicMock(), s, StepContext(MagicMock(), secrets={'登录密码': 'Real@123'}))
        mock_fe.return_value.fill.assert_called_once_with('Real@123')

    def test_assert_text_inline_matches_generator(self):
        """assert_text 未命中：解释器调 tools.assert_text（内联 elem_dict），生成文本同形。"""
        s = self.mk_step(1, 'assert_text', method='css selector', value='#msg',
                         input_value='保存成功')
        page = MagicMock(name='page')
        with patch('client_runtime.public.tools.assert_text') as mock_at:
            execute_step(page, s, StepContext(page))
        mock_at.assert_called_once_with(
            page, {'method': 'css selector', 'value': '#msg', 'elem_index': 0}, '保存成功')
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn(
            "assert_text(page, {'method': 'css selector', 'value': '#msg', 'elem_index': 0}, '保存成功')",
            script)

    def test_assert_text_linked(self):
        """assert_text 命中元素库：解释器经 tool_get_object 取库定位，生成库引用形态。"""
        el = Element.objects.create(
            project=self.project, name='msg', method='css selector', value='#msg')
        s = self.mk_step(1, 'assert_text', method='css selector', value='#msg',
                         input_value='你好', element=el)
        page = MagicMock(name='page')
        with patch('client_runtime.public.tools.assert_text') as mock_at:
            execute_step(page, s, StepContext(page))
        args = mock_at.call_args[0]
        self.assertIs(args[0], page)
        self.assertEqual(args[1]['value'], '#msg')  # tool_get_object 经 client 直读 ORM
        self.assertEqual(args[2], '你好')
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn(f"assert_text(page, tool_get_object(client, {el.id}), '你好')", script)

    def test_assert_visible_frame_chain_matches_generator(self):
        """assert_visible 带 frame_chain：随 elem_dict 随行（不再有 page.locator 裸分支）。"""
        s = self.mk_step(1, 'assert_visible', method='css selector', value='#tip',
                         extra={'frame_chain': [{'selector': '#f', 'url': ''}]})
        page = MagicMock(name='page')
        with patch('client_runtime.public.tools.assert_visible') as mock_av:
            execute_step(page, s, StepContext(page))
        elem = {'method': 'css selector', 'value': '#tip', 'elem_index': 0,
                'frame_chain': [{'selector': '#f', 'url': ''}]}
        mock_av.assert_called_once_with(page, elem)
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        # frame_chain 存 JSONField：PG jsonb 会重排对象键序（SQLite 保原序），
        # 按生成调用的实参结构对拍，不比对字面 repr
        line = next(ln for ln in script.splitlines()
                    if ln.strip().startswith('assert_visible('))
        call = ast.parse(line.strip()).body[0].value
        self.assertEqual(ast.literal_eval(call.args[1]), elem)

    def test_assert_count_matches_generator(self):
        """assert_count（US-ASSERT-01）：解释器调 tools.assert_count 同参，生成文本同形。"""
        s = self.mk_step(1, 'assert_count', method='css selector', value='.item',
                         input_value='3')
        page = MagicMock(name='page')
        with patch('client_runtime.public.tools.assert_count') as mock_ac:
            execute_step(page, s, StepContext(page))
        mock_ac.assert_called_once_with(
            page, {'method': 'css selector', 'value': '.item', 'elem_index': 0}, 3)
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn(
            "assert_count(page, {'method': 'css selector', 'value': '.item', 'elem_index': 0}, 3)",
            script)

    def test_assert_count_invalid_value_defaults_1(self):
        """assert_count 期望数量非法（非数字录制值）退 1（同生成端渲染口径）。"""
        s = self.mk_step(1, 'assert_count', method='css selector', value='.item',
                         input_value='abc')
        with patch('client_runtime.public.tools.assert_count') as mock_ac:
            execute_step(MagicMock(), s, StepContext(MagicMock()))
        self.assertEqual(mock_ac.call_args[0][2], 1)

    def test_key_press_focus_forms(self):
        s1 = self.mk_step(1, 'key_press', method='', value='', extra={'key': 'Enter'})
        with patch('client_runtime.public.tools.press_key') as mock_pk:
            execute_step(MagicMock(), s1, StepContext(MagicMock()))
        mock_pk.assert_called_once()
        self.assertEqual(mock_pk.call_args.kwargs['focus'], None)

        s2 = self.mk_step(2, 'key_press', method='css selector', value='#u',
                          elem_index=2, extra={'key': 'Tab'})
        with patch('client_runtime.public.tools.press_key') as mock_pk2:
            execute_step(MagicMock(), s2, StepContext(MagicMock()))
        self.assertEqual(mock_pk2.call_args.kwargs['focus'],
                         {'method': 'css selector', 'value': '#u', 'elem_index': 2})

    def test_key_press_linked_uses_library_locator(self):
        """US-ELEM-04 审查修复：绑定 key_press 走元素库真引用（tool_get_object），
        不再用步骤内联旧定位；生成端同形（tool_get_object(client, id)）。"""
        el = Element.objects.create(project=self.project, name='密码框',
                                    method='css selector', value='#new')
        s = self.mk_step(1, 'key_press', method='css selector', value='#stale',
                         element=el, extra={'key': 'Enter'})
        with patch('client_runtime.public.tools.press_key') as mock_pk:
            execute_step(MagicMock(), s, StepContext(MagicMock()))
        focus = mock_pk.call_args.kwargs['focus']
        self.assertEqual(focus['method'], 'css selector')
        self.assertEqual(focus['value'], '#new')
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("press_key(page, 'Enter', '密码框', "
                      f"focus=tool_get_object(client, {el.id}))", script)

    def test_key_press_linked_disabled_element_blocked(self):
        """US-ELEM-04 审查修复：绑定元素已停用 → 执行阻断（与其他动作通路同文案）"""
        el = Element.objects.create(project=self.project, name='密码框',
                                    method='css selector', value='#pwd', disabled=True)
        s = self.mk_step(1, 'key_press', method='css selector', value='#pwd',
                         element=el, extra={'key': 'Enter'})
        with self.assertRaisesRegex(RuntimeError, '已停用'):
            execute_step(MagicMock(), s, StepContext(MagicMock()))

    def test_drag_with_drop_position(self):
        s = self.mk_step(1, 'drag', method='css selector', value='#chip',
                         extra={'target_method': 'css selector', 'target_value': 'svg.x',
                                'drop_position': {'x_percent': '50', 'y_percent': '25'}})
        with patch('client_runtime.public.tools.drag_element') as mock_drag:
            execute_step(MagicMock(), s, StepContext(MagicMock()))
        mock_drag.assert_called_once()
        args = mock_drag.call_args[0]  # (page, src, target, drop_position)
        self.assertEqual(args[3], {'x_percent': '50', 'y_percent': '25'})

    def test_drag_target_frame_chain(self):
        """终点在 iframe 内：target_frame_chain 并入 target dict，生成端同形。"""
        s = self.mk_step(1, 'drag', method='css selector', value='#src',
                         extra={'target_method': 'css selector', 'target_value': '#drop',
                                'target_frame_chain': ['iframe#editor']})
        with patch('client_runtime.public.tools.drag_element') as mock_drag:
            execute_step(MagicMock(), s, StepContext(MagicMock()))
        mock_drag.assert_called_once()
        args = mock_drag.call_args[0]  # (page, src, target)
        self.assertEqual(args[2], {'method': 'css selector', 'value': '#drop',
                                   'elem_index': 0, 'frame_chain': ['iframe#editor']})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("{'method': 'css selector', 'value': '#drop', 'elem_index': 0, "
                      "'frame_chain': ['iframe#editor']}", script)

    def test_switch_tab_updates_ctx_page(self):
        s = self.mk_step(1, 'switch_tab', extra={'tab_id': 'tab_2'})
        ctx = StepContext(MagicMock(name='p1'))
        with patch('client_runtime.public.tools.switch_tab', return_value='PAGE2'):
            execute_step(ctx.page, s, ctx)
        self.assertEqual(ctx.page, 'PAGE2')

    def test_open_internal_protocol_noop(self):
        s = self.mk_step(1, 'open', value='chrome://newtab')
        page = MagicMock(name='page')
        out = execute_step(page, s, StepContext(page))
        self.assertTrue(out['ok'])
        page.goto.assert_not_called()

    def test_dialog_expectations_extract(self):
        self.mk_step(1, 'dialog', extra={'type': 'confirm', 'message': '确定吗',
                                         'action': 'accept', 'prompt_text': ''})
        self.mk_step(2, 'click', method='css selector', value='#a')
        exps = dialog_expectations_of(self.session.steps.all())
        self.assertEqual(len(exps), 1)
        self.assertEqual(exps[0]['type'], 'confirm')


class InterpreterActionFamilyTest(BaseDebugTest):
    """#122：#108/#109/#110/#112 动作族与生成端语义对齐。"""

    def _element(self, value='#new'):
        return Element.objects.create(
            project=self.project, name='目标元素', method='css selector', value=value)

    def test_page_assertion_actions_and_wait_config(self):
        page = MagicMock(name='page')
        for index, action in enumerate(('assert_url', 'assert_title'), start=1):
            with self.subTest(action=action, form='default'):
                step = self.mk_step(index * 2 - 1, action, input_value='frontend')
                with patch(f'client_runtime.public.tools.{action}') as mock_assert:
                    execute_step(page, step, StepContext(page))
                mock_assert.assert_called_once_with(
                    page, 'frontend', operator='contains', elem=None)
            with self.subTest(action=action, form='custom'):
                step = self.mk_step(index * 2, action, input_value='frontend',
                                    extra={'operator': 'eq', 'timeout_ms': 2500, 'nowait': True})
                with patch(f'client_runtime.public.tools.{action}') as mock_assert:
                    execute_step(page, step, StepContext(page))
                mock_assert.assert_called_once_with(
                    page, 'frontend', operator='eq',
                    elem={'extra': {'timeout_ms': 2500, 'nowait': True}})

    def test_assert_hidden_inline_and_linked(self):
        page = MagicMock(name='page')
        inline = self.mk_step(
            1, 'assert_hidden', method='css selector', value='#old',
            tag_html='<button id="old">旧</button>', extra={'timeout_ms': 1200})
        with patch('client_runtime.public.tools.assert_hidden') as mock_hidden:
            execute_step(page, inline, StepContext(page))
        target = mock_hidden.call_args.args[1]
        self.assertEqual(target['tag_html'], '<button id="old">旧</button>')
        self.assertEqual(target['extra'], {'timeout_ms': 1200})

        el = self._element()
        linked = self.mk_step(2, 'assert_hidden', method='css selector', value='#old',
                              element=el, extra={'nowait': True})
        with patch('client_runtime.public.tools.assert_hidden') as mock_hidden:
            execute_step(page, linked, StepContext(page))
        target = mock_hidden.call_args.args[1]
        self.assertEqual(target['value'], '#new')
        self.assertEqual(target['extra'], {'nowait': True})

    def test_assert_attribute_inline_and_linked(self):
        page = MagicMock(name='page')
        extra = {'attribute': 'disabled', 'operator': 'eq', 'timeout_ms': 900}
        inline = self.mk_step(1, 'assert_attribute', method='css selector', value='#old',
                              input_value='true', extra=extra)
        with patch('client_runtime.public.tools.assert_attribute') as mock_attribute:
            execute_step(page, inline, StepContext(page))
        self.assertEqual(mock_attribute.call_args.args[1]['extra'], extra)
        self.assertEqual(mock_attribute.call_args.args[2], 'true')

        el = self._element()
        linked = self.mk_step(2, 'assert_attribute', method='css selector', value='#old',
                              input_value='false', element=el, extra=extra)
        with patch('client_runtime.public.tools.assert_attribute') as mock_attribute:
            execute_step(page, linked, StepContext(page))
        target = mock_attribute.call_args.args[1]
        self.assertEqual(target['value'], '#new')
        self.assertEqual(target['extra'], extra)
        self.assertEqual(mock_attribute.call_args.args[2], 'false')

    def test_select_option_inline_and_linked(self):
        page = MagicMock(name='page')
        inline = self.mk_step(1, 'select_option', method='css selector', value='#size',
                              input_value='50/page', extra={'option_value': '50'})
        with patch('client_runtime.public.tools.find_element') as mock_find, \
                patch('client_runtime.public.tools.select_option_smart') as mock_select:
            execute_step(page, inline, StepContext(page))
        mock_select.assert_called_once_with(mock_find.return_value, '50/page', '50')

        el = self._element('#size')
        linked = self.mk_step(2, 'select_option', method='css selector', value='#size',
                              input_value='20/page', element=el, extra={'option_value': '20'})
        ctx = StepContext(page, run_id=8, case_id=9)
        with patch('client_runtime.public.tools.healed_select_option') as mock_select:
            execute_step(page, linked, ctx)
        mock_select.assert_called_once_with(
            page, ctx.client, el.id, '20/page', option_value='20', run_id=8, case_id=9)

    def test_legacy_input_select_uses_select_semantics(self):
        page = MagicMock(name='page')
        step = self.mk_step(1, 'input', method='css selector', value='#size',
                            input_value='50', tag_html='<select id="size"></select>')
        with patch('client_runtime.public.tools.find_element') as mock_find, \
                patch('client_runtime.public.tools.select_option_smart') as mock_select:
            execute_step(page, step, StepContext(page))
        mock_select.assert_called_once_with(mock_find.return_value, '50', None)
        mock_find.return_value.fill.assert_not_called()

    def test_hover_inline_and_linked(self):
        page = MagicMock(name='page')
        inline = self.mk_step(1, 'hover', method='css selector', value='#trigger')
        with patch('client_runtime.public.tools.find_element') as mock_find:
            execute_step(page, inline, StepContext(page))
        mock_find.return_value.hover.assert_called_once_with()

        el = self._element('#trigger')
        linked = self.mk_step(2, 'hover', method='css selector', value='#trigger', element=el)
        ctx = StepContext(page, run_id=8, case_id=9)
        with patch('client_runtime.public.tools.healed_hover') as mock_hover:
            execute_step(page, linked, ctx)
        mock_hover.assert_called_once_with(page, ctx.client, el.id, run_id=8, case_id=9)

    def test_existing_assertions_keep_operator_wait_and_tag_html(self):
        page = MagicMock(name='page')
        el = self._element('#msg')
        text = self.mk_step(1, 'assert_text', method='css selector', value='#old',
                            input_value='保存', element=el,
                            extra={'operator': 'regex', 'nowait': True})
        with patch('client_runtime.public.tools.assert_text') as mock_text:
            execute_step(page, text, StepContext(page))
        self.assertEqual(mock_text.call_args.args[1]['extra'],
                         {'operator': 'regex', 'nowait': True})

        count = self.mk_step(2, 'assert_count', method='css selector', value='#msg',
                             input_value='3', element=el, extra={'operator': 'ge'})
        with patch('client_runtime.public.tools.assert_count') as mock_count:
            execute_step(page, count, StepContext(page))
        self.assertEqual(mock_count.call_args.args[1]['extra'], {'operator': 'ge'})

        visible = self.mk_step(3, 'assert_visible', method='css selector', value='#msg',
                               tag_html='<div id="msg">保存</div>', extra={'timeout_ms': 800})
        with patch('client_runtime.public.tools.assert_visible') as mock_visible:
            execute_step(page, visible, StepContext(page))
        target = mock_visible.call_args.args[1]
        self.assertEqual(target['tag_html'], '<div id="msg">保存</div>')
        self.assertEqual(target['extra'], {'timeout_ms': 800})

    def test_key_press_count_propagates_all_focus_forms(self):
        page = MagicMock(name='page')
        el = self._element('#field')
        steps = (
            self.mk_step(1, 'key_press', method='css selector', value='#field',
                         extra={'key': 'ArrowDown', 'press_count': 3}),
            self.mk_step(2, 'key_press', method='', value='',
                         extra={'key': 'ArrowDown', 'press_count': 3}),
            self.mk_step(3, 'key_press', method='css selector', value='#field', element=el,
                         extra={'key': 'ArrowDown', 'press_count': 3}),
        )
        for step in steps:
            with self.subTest(step_id=step.id):
                with patch('client_runtime.public.tools.press_key') as mock_press:
                    execute_step(page, step, StepContext(page))
                self.assertEqual(mock_press.call_args.kwargs['press_count'], 3)


class DebugClientShimTest(BaseDebugTest):
    def test_get_element_and_self_heal(self):
        el = Element.objects.create(
            project=self.project, name='e', method='css selector', value='#a',
            tag_html='<button id="a">A</button>')
        c = DebugPlatformClient()
        d = c.get_element(el.id)
        self.assertEqual(d['value'], '#a')
        self.assertEqual(d['tag_html'], '<button id="a">A</button>')
        c.self_heal(el.id, 'xpath', '(//button)[1]', 0.91)
        el.refresh_from_db()
        self.assertEqual(el.method, 'xpath')
        self.assertEqual(el.value, '(//button)[1]')
        self.assertEqual(el.tag_html, '<button id="a">A</button>')  # 缺省空串不动旧值

    def test_self_heal_bumps_version_and_writes_audit(self):
        """D3：本地 debug/前置回写与 Client/Agent 同源——定位版本自增 + 审计留痕。"""
        el = Element.objects.create(
            project=self.project, name='e', method='css selector', value='#a',
            tag_html='<button id="a">A</button>')
        result = DebugPlatformClient().self_heal(
            el.id, 'xpath', '(//button)[1]', 0.91, tag_html='<button id="b">B</button>')
        self.assertTrue(result['updated'])
        el.refresh_from_db()
        self.assertEqual(el.locators_version, 1)
        self.assertEqual(el.tag_html, '<button id="b">B</button>')
        log = ElementChangeLog.objects.get(element=el)
        self.assertEqual(log.action, 'update')
        self.assertEqual((log.old_method, log.old_value), ('css selector', '#a'))
        self.assertEqual((log.new_method, log.new_value), ('xpath', '(//button)[1]'))
        self.assertEqual(log.confidence, 0.91)
        self.assertIsNone(log.run_id)       # 前置/ debug 无正式 run，不伪造运行记录
        self.assertIsNone(log.created_by)   # 系统通道无用户

    def test_self_heal_locator_conflict_keeps_library_and_reports_conflict(self):
        """D4：新定位与项目内既有元素重复（uq_element_project_locator）→ 不静默、不改库。"""
        el = Element.objects.create(
            project=self.project, name='e', method='css selector', value='#a',
            tag_html='<button id="a">A</button>')
        Element.objects.create(
            project=self.project, name='dup', method='css selector', value='#b')
        result = DebugPlatformClient().self_heal(
            el.id, 'css selector', '#b', 0.95, tag_html='<button id="b">B</button>')
        self.assertIs(result['updated'], False)
        self.assertEqual(result['code'], 409)
        self.assertIn('自愈回写未采纳', result['conflict'])
        el.refresh_from_db()
        self.assertEqual((el.method, el.value), ('css selector', '#a'))
        self.assertEqual(el.locators_version, 0)                      # 冲突不涨版本
        self.assertEqual(el.tag_html, '<button id="a">A</button>')    # 基准快照不动
        self.assertFalse(ElementChangeLog.objects.filter(element=el).exists())

    def test_self_heal_missing_element_no_write(self):
        """元素不存在沿用旧语义（updated=0），不抛错、不伪造审计。"""
        result = DebugPlatformClient().self_heal(999999, 'css selector', '#x', 0.9)
        self.assertEqual(result['updated'], 0)
        self.assertFalse(ElementChangeLog.objects.exists())

    def test_self_heal_tag_html_updates_snapshot(self):
        """契约与 HTTP PlatformClient 对齐（#42）：tag_html 随行刷新基准快照——
        healed_* 通路恒带 tag_html 实参，缺形参会 TypeError 必崩（回归锚）"""
        el = Element.objects.create(
            project=self.project, name='e', method='css selector', value='#a',
            tag_html='<button id="a">A</button>')
        c = DebugPlatformClient()
        c.self_heal(el.id, 'xpath', '(//button)[1]', 0.91,
                    tag_html='<button id="b">B</button>')
        el.refresh_from_db()
        self.assertEqual(el.value, '(//button)[1]')
        self.assertEqual(el.tag_html, '<button id="b">B</button>')


class DebugServiceLifecycleTest(TransactionTestCase):
    """mock 浏览器全链路：创建 → 单步 → run → restart → stop。

    TransactionTestCase（非 TestCase）：worker 线程跨线程读写 SQLite，
    TestCase 的事务包装会锁表（"database table is locked" 实证）。"""

    def setUp(self):
        make_fixtures(self)

    def mk_step(self, seq, action, **kw):
        return mk_step(self.session, seq, action, **kw)

    @patch('apps.ui_auto.services.debug_service.sync_playwright')
    def test_full_lifecycle(self, mock_pw):
        page, cm = _mock_playwright()
        mock_pw.return_value = cm
        self.mk_step(1, 'open', value='http://x.com/login')
        self.mk_step(2, 'click', method='css selector', value='#a')
        svc = DebugSessionService()

        did = svc.create(self.session, {'登录密码': 'pw'})
        self.assertEqual(svc.get(did)['state']['status'], 'ready')

        r1 = svc.command(did, 'step')      # open
        self.assertTrue(r1['ok'])
        r2 = svc.command(did, 'step')      # click（mock locator 成功）
        self.assertTrue(r2['ok'])
        self.assertEqual(svc.get(did)['state']['cursor'], 2)

        r3 = svc.command(did, 'step')      # 到末尾
        self.assertTrue(r3.get('done'))

        r4 = svc.command(did, 'restart')   # 复位（先清登录态再导航）
        self.assertTrue(r4['restarted'])
        page.context.clear_cookies.assert_called_once()
        page.evaluate.assert_any_call('try { localStorage.clear(); sessionStorage.clear(); } catch (e) {}')
        self.assertEqual(svc.get(did)['state']['cursor'], 0)
        self.assertEqual(svc.get(did)['state']['step_results'], {})

        svc.stop(did)
        state = svc.get(did)['state']
        self.assertEqual(state['status'], 'ended')
        self.assertEqual(state['secrets'], {})   # BR-5：结束即弃
        self.assertIsNone(svc.get_by_record(self.session.id))  # 映射已清

    @patch('client_runtime.public.tools._inject_storage_state')
    @patch('apps.ui_auto.services.debug_service.sync_playwright')
    def test_restart_reinjects_configured_auth_state(self, mock_pw, mock_inject):
        page, cm = _mock_playwright()
        mock_pw.return_value = cm
        storage_state = {'cookies': [{'name': 'sid', 'value': 'test-session'}], 'origins': []}
        profile = AuthProfile.objects.create(
            project=self.project, name='默认登录态', host=self.session.host,
            storage_state=storage_state, last_refreshed_at=timezone.now(), is_default=True)
        self.session.auth_profile = profile
        self.session.save(update_fields=['auth_profile'])
        self.mk_step(1, 'open', value='http://x.com/login')
        svc = DebugSessionService()
        did = svc.create(self.session, None)
        self.assertEqual(mock_inject.call_count, 1)

        result = svc.command(did, 'restart')

        self.assertTrue(result['restarted'])
        self.assertEqual(mock_inject.call_count, 2)
        mock_inject.assert_called_with(page.context, storage_state)
        page.context.clear_cookies.assert_called_once()
        svc.stop(did)

    @patch('apps.ui_auto.services.debug_service.sync_playwright')
    def test_worker_injects_webdriver_stealth(self, mock_pw):
        """BR-7 三通道同口径：debug worker 的 context 注入 webdriver 指纹覆盖
        （漏注入会让 navigator.webdriver 断言在 debug 回放必挂——会话 147 第 39 步实测）。"""
        from client_runtime.public.tools import WEBDRIVER_STEALTH_SCRIPT
        _, cm = _mock_playwright()
        mock_pw.return_value = cm
        self.mk_step(1, 'open', value='http://x.com/')
        svc = DebugSessionService()
        did = svc.create(self.session, None)
        self.assertEqual(svc.get(did)['state']['status'], 'ready')
        context = cm.start.return_value.chromium.launch.return_value.new_context.return_value
        context.add_init_script.assert_any_call(WEBDRIVER_STEALTH_SCRIPT)
        svc.stop(did)

    def test_failure_keeps_cursor_and_records_screenshot(self):
        self.mk_step(1, 'open', value='http://x.com/')
        svc = DebugSessionService()
        svc._sessions[7] = {
            'state': {'status': 'ready', 'cursor': 0, 'step_results': {},
                      'running_continuous': False, 'paused': True,
                      'page_url': 'http://x.com/', 'secrets': {},
                      'last_activity': 0, 'created_at': '2026-01-01T00:00:00',
                      'record_session_id': self.session.id},
            'cmd_queue': [], 'queue_lock': threading.Lock(),
        }
        ctx = StepContext(MagicMock(name='page'))
        with patch('client_runtime.public.tools.find_element') as mock_fe:
            mock_fe.return_value.click.side_effect = TimeoutError('定位超时')
            s = self.mk_step(2, 'click', method='css selector', value='#gone')
            r = svc._exec_one(7, svc._sessions[7]['state'], s, ctx, advance=True)
        self.assertFalse(r['ok'])
        self.assertIn('定位超时', r['error'])
        self.assertEqual(svc._sessions[7]['state']['cursor'], 0)  # 失败不推进
        self.assertFalse(svc._sessions[7]['state']['step_results'][s.id]['ok'])

    @patch.object(DebugSessionService, '_shot', return_value='data:image/jpeg;base64,bGl2ZQ==')
    def test_live_shot_updates_and_is_exposed_only_during_continuous(self, mock_shot):
        step = self.mk_step(1, 'open', value='http://x.com/')
        svc = DebugSessionService()
        state = {'status': 'ready', 'cursor': 0, 'step_results': {},
                 'running_continuous': False, 'paused': True,
                 'page_url': 'http://x.com/', 'secrets': {},
                 'last_activity': 0, 'created_at': '2026-01-01T00:00:00',
                 'record_session_id': self.session.id}
        svc._sessions[7] = {
            'state': state, 'cmd_queue': [], 'queue_lock': threading.Lock(),
        }
        page = MagicMock(name='page')
        page.url = 'http://x.com/'

        result = svc._exec_one(7, state, step, StepContext(page), advance=True)

        self.assertTrue(result['ok'])
        self.assertEqual(state['live_shot'], 'data:image/jpeg;base64,bGl2ZQ==')
        self.assertEqual(svc.snapshot(7)['live_shot'], '')
        state['running_continuous'] = True
        self.assertEqual(svc.snapshot(7)['live_shot'], 'data:image/jpeg;base64,bGl2ZQ==')
        svc._strip_step_screenshots(state)
        self.assertEqual(state['live_shot'], '')

    def test_snapshot_stale_after_step_edit(self):
        step = self.mk_step(1, 'click', method='css selector', value='#a')
        past = '2026-01-01T00:00:00+00:00'
        svc = DebugSessionService()
        svc._sessions[9] = {
            'state': {'status': 'ready', 'cursor': 1, 'running_continuous': False,
                      'paused': True, 'page_url': 'http://x.com/', 'secrets': {},
                      'last_activity': 0, 'created_at': past,
                      'record_session_id': self.session.id,
                      'step_results': {step.id: {'ok': True, 'executed_at': past}}},
            'cmd_queue': [], 'queue_lock': threading.Lock(),
        }
        step.value = '#b'  # 执行后修改 → stale
        step.save(update_fields=['value'])
        snap = svc.snapshot(9)
        self.assertTrue(snap['results'][0]['stale'])
        self.assertNotIn('secrets', snap)  # BR-5：快照不含敏感值


class DebugEndpointTest(TransactionTestCase):
    """端点校验面（含线程的创建路径，同 TransactionTestCase 理由）。"""

    def setUp(self):
        make_fixtures(self)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/debug/'
        self.step = mk_step(self.session, 1, 'click', method='css selector', value='#a')

    def test_recording_forbidden(self):
        self.session.status = 'recording'
        self.session.save(update_fields=['status'])
        res = self.client.post(self.url, {}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_no_host_forbidden(self):
        s2 = RecordSession.objects.create(
            project=self.project, name='S2', host='', status='stopped',
            created_by=self.user)
        RecordStep.objects.create(session=s2, seq=1, action='click', method='css selector', value='#a')
        res = self.client.post(f'/api/v1/ui/record-sessions/{s2.id}/debug/', {}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('未配置目标环境', res.json()['message'])

    def test_no_steps_forbidden(self):
        s2 = RecordSession.objects.create(
            project=self.project, name='S3', host='http://x.com', status='stopped',
            created_by=self.user)
        res = self.client.post(f'/api/v1/ui/record-sessions/{s2.id}/debug/', {}, format='json')
        self.assertEqual(res.status_code, 400)

    @patch('apps.ui_auto.services.debug_service.sync_playwright')
    def test_create_idempotent_409_and_status(self, mock_pw):
        page, cm = _mock_playwright()
        mock_pw.return_value = cm
        res1 = self.client.post(self.url, {'secrets': {'登录密码': 'x'}}, format='json')
        self.assertEqual(res1.status_code, 200)
        did = res1.json()['data']['debug_id']

        res2 = self.client.post(self.url, {}, format='json')   # 重复创建 → 409 带 id
        self.assertEqual(res2.status_code, 409)
        self.assertEqual(res2.json()['data']['debug_id'], did)

        res3 = self.client.get(self.url)                        # GET 查进行中
        self.assertEqual(res3.json()['data']['debug_id'], did)

        res4 = self.client.get(f'/api/v1/ui/debug-sessions/{did}/')
        self.assertEqual(res4.status_code, 200)
        self.assertEqual(res4.json()['data']['status'], 'ready')
        self.assertNotIn('secrets', res4.json()['data'])

        self.client.post(f'/api/v1/ui/debug-sessions/{did}/stop/', {}, format='json')

    def test_rerun_step_not_in_session_400(self):
        other = RecordSession.objects.create(
            project=self.project, name='S4', host='http://x.com', status='stopped',
            created_by=self.user)
        other_step = RecordStep.objects.create(
            session=other, seq=1, action='click', method='css selector', value='#z')
        svc = DebugSessionService()
        svc._sessions[11] = {
            'state': {'status': 'ready', 'cursor': 0, 'step_results': {},
                      'running_continuous': False, 'paused': True,
                      'page_url': 'http://x.com/', 'secrets': {},
                      'last_activity': 0, 'created_at': '2026-01-01T00:00:00',
                      'record_session_id': self.session.id},
            'cmd_queue': [], 'queue_lock': threading.Lock(),
        }
        with self.assertRaises(RuntimeError):
            svc.command(11, 'rerun', {'step_id': other_step.id})
