"""US-ELEM-04：步骤中文化与元素库真引用（直回放拉库 + 停用阻断 + 人话描述 + 单步绑定）。

覆盖：Element.disabled 字段与 PATCH 审计（T1-T3）、debug/auth 回放通路停用阻断与
拉库回归（T5/T7/T8 实质）、SET_NULL 降级（T9）、locator_describe 规则族（T10）、
RecordStepSerializer.locator_desc 与列表 N+1（T11/E6）、N2 单步反查绑定（T12-T14/E3）、
enrich_steps 失败行 locator_desc 同源（T15）、A5 全量模式零回归（E5）。

口径说明：tech-plan B1 的「Agent 步骤回放下发侧」经代码图谱核验不存在（execute_action
仅批量拾取使用，Agent 上跑的是脚本通路）——真引用注入落点收敛为 debug_interpreter
（ORM 内联 client）与 tools.py（HTTP PlatformClient）两条真实通路，T4/T6 的
「已绑步骤用库新值」由 T8 与脚本通路既有行为承载。
"""
import json
import shutil
import tempfile
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import Element, ElementChangeLog, RecordSession, RecordStep
from apps.ui_auto.serializers import RecordStepSerializer
from apps.ui_auto.services.debug_interpreter import DebugPlatformClient
from apps.ui_auto.services.locator_describe import describe, describe_target
from apps.ui_auto.services.report_labels import enrich_steps

# 项目创建信号会预建 clients/client_<id>/，重定向临时目录避免污染仓库运行目录
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_elem04_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class Elem04Base(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='elem04_owner', password='12345')
        self.project = Project.objects.create(name='中文化项目', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='录制会话', status='stopped', created_by=self.user)
        self.client_api = APIClient()
        self.client_api.force_authenticate(user=self.user)

    def _element(self, name='登录按钮', method='css selector', value='#login', **kwargs):
        return Element.objects.create(
            project=self.project, name=name, method=method, value=value, **kwargs)

    def _step(self, seq=1, action='click', method='css selector', value='#login',
              tag_html='<button id="login">登录</button>', element=None, **kwargs):
        return RecordStep.objects.create(
            session=self.session, seq=seq, action=action, method=method, value=value,
            tag_html=tag_html, element=element, **kwargs)


class DisabledFieldTest(Elem04Base):
    """PBI-01：disabled 字段默认值 / PATCH 停用启用 / 审计注记（T1-T3）。"""

    def test_default_disabled_false(self):
        """T1：新增元素默认未停用（存量零回填口径由迁移 default=False 承载）"""
        self.assertFalse(self._element().disabled)

    def test_patch_disable_writes_audit_without_version_bump(self):
        """T2：PATCH disabled=true 落库；locators_version 不涨；审计 detail={'disabled': true}"""
        element = self._element()
        version_before = element.locators_version
        res = self.client_api.patch(f'/api/v1/ui/elements/{element.id}/',
                                    {'disabled': True}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        element.refresh_from_db()
        self.assertTrue(element.disabled)
        self.assertEqual(element.locators_version, version_before)
        log = ElementChangeLog.objects.get(element=element, action='update')
        self.assertEqual(log.detail, {'disabled': True})
        self.assertEqual(log.source, 'manual')
        self.assertEqual(log.operator, self.user)
        self.assertEqual(res.data['data']['disabled'], True)

    def test_reenable_writes_second_audit(self):
        """T3：停用后再启用即时恢复，再写一条 detail={'disabled': false} 注记"""
        element = self._element(disabled=True)
        res = self.client_api.patch(f'/api/v1/ui/elements/{element.id}/',
                                    {'disabled': False}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        element.refresh_from_db()
        self.assertFalse(element.disabled)
        logs = list(ElementChangeLog.objects.filter(
            element=element, action='update').order_by('id'))
        # setUp 无日志；仅本次 false 注记（disabled=True 是 ORM 直建，不经 PATCH）
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].detail, {'disabled': False})

    def test_disable_non_member_forbidden(self):
        """非项目成员停用他人元素 403（权限口径不变）"""
        other = User.objects.create_user(username='elem04_other', password='12345')
        element = self._element()
        self.client_api.force_authenticate(user=other)
        res = self.client_api.patch(f'/api/v1/ui/elements/{element.id}/',
                                    {'disabled': True}, format='json')
        self.assertEqual(res.status_code, 403)
        element.refresh_from_db()
        self.assertFalse(element.disabled)

    def test_disable_with_locator_change_independent(self):
        """E4：disabled 与定位同 PATCH——定位涨版本，disabled 走注记，互不干扰"""
        element = self._element()
        res = self.client_api.patch(
            f'/api/v1/ui/elements/{element.id}/',
            {'disabled': True, 'value': '#login-v2'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        element.refresh_from_db()
        self.assertTrue(element.disabled)
        self.assertEqual(element.value, '#login-v2')
        self.assertEqual(element.locators_version, 1)  # 定位变更涨 1
        self.assertTrue(ElementChangeLog.objects.filter(
            element=element, detail={'disabled': True}).exists())


class DebugDisabledTest(Elem04Base):
    """PBI-02：debug/auth 回放通路（DebugPlatformClient）停用阻断与拉库回归（T5/T7/T8）。"""

    def test_disabled_element_blocks_get_element(self):
        """T5/T7 实质：已绑+disabled → 拉库即抛「已停用，请改绑」（步骤失败停步收口在 worker）"""
        element = self._element(disabled=True)
        client = DebugPlatformClient()
        with self.assertRaisesRegex(RuntimeError, '元素『登录按钮』已停用，请改绑'):
            client.get_element(element.id)

    def test_execute_step_bound_disabled_fails_before_page(self):
        """已绑+disabled 的 click 步骤：execute_step 在触页面前抛阻断错误"""
        element = self._element(disabled=True)
        step = self._step(element=element)
        from apps.ui_auto.services.debug_interpreter import StepContext, execute_step
        ctx = StepContext(page=mock.MagicMock())
        with self.assertRaisesRegex(RuntimeError, '已停用，请改绑'):
            execute_step(ctx.page, step, ctx)
        ctx.page.click.assert_not_called()

    def test_bound_step_pulls_fresh_library_locator(self):
        """T8/T4 红利锚：库改定位后，已绑步骤拉库取新值（旧直存值不出现）"""
        element = self._element()
        self._step(element=element, value='#login-stale')  # 步骤直存值故意留旧
        Element.objects.filter(id=element.id).update(value='#login-new')
        got = DebugPlatformClient().get_element(element.id)
        self.assertEqual(got['value'], '#login-new')

    def test_unbound_step_unaffected(self):
        """T6 零回归锚：未绑定步骤不触库（execute_step 走直存值，无 disabled 概念）"""
        step = self._step(element=None)
        self.assertIsNone(step.element_id)
        # 直存透传由 execute_step is_linked=False 分支承载（既有行为，此处锚定序列化口径）
        data = RecordStepSerializer(step).data
        self.assertEqual(data['element'], None)


class SetNullFallbackTest(Elem04Base):
    """T9：元素被删（SET_NULL）后步骤回退直存值语义，不静默失败。"""

    def test_element_delete_set_null_falls_back(self):
        element = self._element()
        step = self._step(element=element)
        # 视图层删除防呆（_find_element_references）阻断正常删除；此处直删验证 SET_NULL 时序兜底
        Element.objects.filter(id=element.id).delete()
        step.refresh_from_db()
        self.assertIsNone(step.element_id)
        data = RecordStepSerializer(step).data
        self.assertEqual(data['locator_desc'], 'ID「login」')  # 回退人话描述，不留空


class LocatorDescribeTest(Elem04Base):
    """T10：locator_describe 规则族（纯函数）。"""

    def test_css_id(self):
        self.assertEqual(describe('css selector', '#submit'), 'ID「submit」')

    def test_text(self):
        self.assertEqual(describe('text', '保存'), '文字「保存」')

    def test_role_button(self):
        self.assertEqual(describe('role', 'button:保存'), '按钮「保存」')
        self.assertEqual(describe('role', 'textbox:用户名'), '输入框「用户名」')

    def test_placeholder(self):
        self.assertEqual(describe('placeholder', '请输入用户名'), '输入框，提示「请输入用户名」')
        self.assertEqual(describe('css selector', 'input[placeholder="请输入用户名"]'),
                         '输入框，提示「请输入用户名」')

    def test_xpath_text_extract(self):
        self.assertEqual(describe('xpath', '//button[text()="保存"]'), '文字「保存」')
        self.assertEqual(describe('xpath', "//span[contains(text(),'编辑')]"), '文字「编辑」')

    def test_uncovered_forms_fallback(self):
        self.assertEqual(describe('xpath', '//div[@class="x"]/span[2]'), '自定义定位')
        self.assertEqual(describe('css selector', 'div.a > span:nth-child(2)'), '自定义定位')
        self.assertEqual(describe('', ''), '自定义定位')
        self.assertEqual(describe('unknown-method', 'x'), '自定义定位')

    def test_describe_target_prefix_and_bare(self):
        """steps.jsonl target：前缀形态与裸值均可"""
        self.assertEqual(describe_target('text=保存'), '文字「保存」')
        self.assertEqual(describe_target('#btn'), 'ID「btn」')
        self.assertEqual(describe_target(''), '自定义定位')


class StepLocatorDescTest(Elem04Base):
    """T11/E6：RecordStepSerializer.locator_desc 与步骤列表查询数。"""

    def test_bound_shows_element_name_unbound_shows_desc(self):
        element = self._element()
        bound = self._step(seq=1, element=element)
        unbound = self._step(seq=2, method='placeholder', value='请输入密码')
        data = {row['id']: row for row in
                RecordStepSerializer([bound, unbound], many=True).data}
        self.assertEqual(data[bound.id]['locator_desc'], '登录按钮')
        self.assertEqual(data[unbound.id]['locator_desc'], '输入框，提示「请输入密码」')

    def test_list_endpoint_no_n_plus_1(self):
        """T11 性能口径：列表 select_related 后步骤数翻倍查询数不涨"""
        element = self._element()
        self._step(seq=1, element=element)
        self._step(seq=2, method='text', value='保存')
        url = f'/api/v1/ui/record-sessions/{self.session.id}/steps/'

        from django.test.utils import CaptureQueriesContext
        from django.db import connection
        with CaptureQueriesContext(connection) as ctx1:
            res = self.client_api.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.data['data']['results']), 2)

        self._step(seq=3, element=element)
        self._step(seq=4, method='text', value='取消')
        with CaptureQueriesContext(connection) as ctx2:
            res = self.client_api.get(url)
        self.assertEqual(len(res.data['data']['results']), 4)
        self.assertEqual(len(ctx2), len(ctx1))


class MatchSingleStepTest(Elem04Base):
    """N2：match-elements step_id 单步反查模式（T12-T14/E3）。"""

    def _post(self, payload):
        return self.client_api.post(
            f'/api/v1/ui/record-sessions/{self.session.id}/match-elements/',
            payload, format='json')

    def test_unique_exact_auto_apply_binds(self):
        """T12：唯一精确命中 + auto_apply → 回填空位，bound=true"""
        element = self._element()
        step = self._step()
        res = self._post({'step_id': step.id, 'auto_apply': True})
        self.assertEqual(res.status_code, 200, res.content)
        data = res.data['data']
        self.assertTrue(data['bound'])
        self.assertEqual(data['exact'][0]['id'], element.id)
        step.refresh_from_db()
        self.assertEqual(step.element_id, element.id)

    def test_disabled_exact_not_auto_bound(self):
        """E3：命中元素已停用 → 返回候选但不自动绑（执行链阻断前置提示）"""
        element = self._element(disabled=True)
        step = self._step()
        res = self._post({'step_id': step.id, 'auto_apply': True})
        data = res.data['data']
        self.assertFalse(data['bound'])
        self.assertTrue(data['exact'][0]['disabled'])
        step.refresh_from_db()
        self.assertIsNone(step.element_id)

    def test_no_exact_returns_suggestions(self):
        """T13 落地形：零精确命中 → 相似建议列表（人工挑，bound=false）"""
        self._element(name='相似按钮', method='css selector', value='#other',
                      tag_html='<button id="login">登录</button>')
        step = self._step(method='xpath', value='//span[1]')
        res = self._post({'step_id': step.id, 'auto_apply': True})
        data = res.data['data']
        self.assertFalse(data['bound'])
        self.assertEqual(data['exact'], [])
        self.assertGreaterEqual(len(data['suggestions']), 1)
        step.refresh_from_db()
        self.assertIsNone(step.element_id)

    def test_cross_session_step_400(self):
        """T14：step 不属于该会话 → 400"""
        other_session = RecordSession.objects.create(
            project=self.project, name='另一会话', status='stopped', created_by=self.user)
        foreign = RecordStep.objects.create(
            session=other_session, seq=1, action='click',
            method='css selector', value='#login')
        res = self._post({'step_id': foreign.id})
        self.assertEqual(res.status_code, 400)

    def test_invalid_step_id_400(self):
        """T14：step_id 不存在/非法 → 400"""
        self.assertEqual(self._post({'step_id': 999999}).status_code, 400)
        self.assertEqual(self._post({'step_id': 'abc'}).status_code, 400)

    def test_already_bound_idempotent(self):
        """已绑定步骤重复请求 → 幂等 bound=true，不改绑"""
        element = self._element()
        other = self._element(name='另一个', method='xpath', value='//a')
        step = self._step(element=element)
        res = self._post({'step_id': step.id, 'auto_apply': True})
        self.assertTrue(res.data['data']['bound'])
        step.refresh_from_db()
        self.assertEqual(step.element_id, element.id)  # 未被改成 other

    def test_batch_mode_zero_regression(self):
        """E5：不带 step_id 的既有批量模式行为不变"""
        element = self._element()
        step = self._step()
        res = self._post({'auto_apply': True})
        self.assertEqual(res.status_code, 200, res.content)
        data = res.data['data']
        self.assertEqual(data['exact_matched'], 1)
        step.refresh_from_db()
        self.assertEqual(step.element_id, element.id)


class EnrichStepsLocatorDescTest(Elem04Base):
    """T15：enrich_steps 失败行 locator_desc 与序列化同源（同函数产出）。"""

    def test_element_name_priority(self):
        steps = enrich_steps(self.project.id, [
            {'seq': 1, 'action': 'click', 'target': '#btn', 'result': '失败',
             'ok': False, 'screenshot': '', 'time': '10:00:01',
             'element_name': '登录按钮'},
        ])
        self.assertEqual(steps[0]['locator_desc'], '登录按钮')

    def test_unbound_falls_back_to_describe(self):
        steps = enrich_steps(self.project.id, [
            {'seq': 1, 'action': 'click', 'target': 'text=保存', 'result': '失败',
             'ok': False, 'screenshot': '', 'time': '10:00:01'},
            {'seq': 2, 'action': 'click', 'target': '//div[@class="x"]', 'result': '失败',
             'ok': False, 'screenshot': '', 'time': '10:00:02'},
        ])
        self.assertEqual(steps[0]['locator_desc'], '文字「保存」')
        self.assertEqual(steps[1]['locator_desc'], '自定义定位')

    def test_same_source_as_serializer(self):
        """同一定位经序列化与 enrich 两路径产出同一文案（locator_describe 单一源）"""
        step = self._step(method='placeholder', value='请输入用户名')
        via_serializer = RecordStepSerializer(step).data['locator_desc']
        via_enrich = enrich_steps(self.project.id, [
            {'seq': 1, 'action': 'click', 'target': 'placeholder=请输入用户名',
             'result': '失败', 'ok': False, 'screenshot': '', 'time': '10:00:01'},
        ])[0]['locator_desc']
        self.assertEqual(via_serializer, via_enrich)

    def test_empty_list_and_action_label_untouched(self):
        """既有行为零回归：空列表原样返回；action_label 仍由 step_labels 产出"""
        self.assertEqual(enrich_steps(self.project.id, []), [])
        steps = enrich_steps(self.project.id, [
            {'seq': 1, 'action': 'click', 'target': '#btn', 'result': '成功',
             'ok': True, 'screenshot': '', 'time': '10:00:01'},
        ])
        self.assertIn('点击', steps[0]['action_label'])
