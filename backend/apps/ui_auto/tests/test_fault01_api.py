"""US-FAULT-01 步骤级容错——PATCH extra.fault 配置校验测试。

覆盖：合法三元组写入 200 回显（含部分省略键）；timeout 越界/类型错误
（0/-1/301/"abc"/True）被拒；retry 越界/类型错误（-1/6/1.5/"x"/True）被拒；
continue_on_fail 非布尔被拒；多余键被拒；fault 非对象被拒；
dialog 步配容错被拒；open/switch_tab 步 continue_on_fail=True 被拒、
open 步仅 timeout/retry 放行；fault=None/空 dict 与无 fault 键的 extra
更新不受影响（零回归）；非项目成员 403。
"""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import RecordSession, RecordStep


class StepFaultConfigAPITest(TestCase):
    """RecordStepSerializer.validate_extra：extra.fault 三元组字段/动作约束。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='Test Session',
            host='https://example.com', created_by=self.user)
        self.step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#btn')
        self.client.force_authenticate(user=self.user)

    def _url(self, step):
        return f'/api/v1/ui/record-steps/{step.id}/'

    def _patch_fault(self, fault, step=None):
        return self.client.patch(self._url(step or self.step),
                                 {'extra': {'fault': fault}}, format='json')

    def _mk_step(self, seq, action, **kwargs):
        return RecordStep.objects.create(session=self.session, seq=seq, action=action, **kwargs)

    # ---------- 合法写入 ----------

    def test_valid_fault_saved_and_echoed(self):
        """完整三元组写入：落库 + 响应回显；部分省略键同样放行"""
        fault = {'timeout': 10, 'retry': 2, 'continue_on_fail': False}
        response = self._patch_fault(fault)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['extra']['fault'], fault)
        self.step.refresh_from_db()
        self.assertEqual(self.step.extra['fault'], fault)
        # 部分省略键（仅 timeout）
        response2 = self._patch_fault({'timeout': 5})
        self.assertEqual(response2.status_code, 200)
        self.step.refresh_from_db()
        self.assertEqual(self.step.extra['fault'], {'timeout': 5})

    def test_timeout_boundary_accepted(self):
        """timeout 边界 1/300 与浮点 1.5 放行"""
        for ok in (1, 300, 1.5):
            response = self._patch_fault({'timeout': ok})
            self.assertEqual(response.status_code, 200, f'timeout={ok!r} 应放行')

    # ---------- timeout ----------

    def test_timeout_invalid_rejected(self):
        """timeout 越界（0/-1/301）与类型错误（"abc"/True）→ 400 且不落库"""
        for bad in (0, -1, 301, 'abc', True):
            response = self._patch_fault({'timeout': bad})
            self.assertEqual(response.status_code, 400, f'timeout={bad!r} 应返回 400')
            self.assertEqual(response.data['message'], '参数错误')
            self.assertIn('超时需在 1~300 秒之间',
                          str(response.data['data']['extra']))
        self.step.refresh_from_db()
        self.assertEqual(self.step.extra, {})

    # ---------- retry ----------

    def test_retry_invalid_rejected(self):
        """retry 越界（-1/6）与类型错误（1.5/"x"/True）→ 400 且不落库"""
        for bad in (-1, 6, 1.5, 'x', True):
            response = self._patch_fault({'retry': bad})
            self.assertEqual(response.status_code, 400, f'retry={bad!r} 应返回 400')
            self.assertIn('重试次数需在 0~5 之间',
                          str(response.data['data']['extra']))
        self.step.refresh_from_db()
        self.assertEqual(self.step.extra, {})

    def test_retry_boundary_accepted(self):
        """retry 边界 0/5 放行"""
        for ok in (0, 5):
            response = self._patch_fault({'retry': ok})
            self.assertEqual(response.status_code, 200, f'retry={ok!r} 应放行')

    # ---------- continue_on_fail ----------

    def test_continue_on_fail_non_bool_rejected(self):
        """continue_on_fail 传 "yes"（非布尔）→ 400"""
        response = self._patch_fault({'continue_on_fail': 'yes'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('失败继续需为布尔值', str(response.data['data']['extra']))

    # ---------- 键名白名单 ----------

    def test_unknown_fault_key_rejected(self):
        """多余键 → 400 并点名不支持字段"""
        response = self._patch_fault({'timeout': 5, 'foo': 1})
        self.assertEqual(response.status_code, 400)
        self.assertIn('foo', str(response.data['data']['extra']))
        self.step.refresh_from_db()
        self.assertEqual(self.step.extra, {})

    def test_fault_non_dict_rejected(self):
        """fault 非对象（字符串/列表）→ 400"""
        for bad in ('abc', [1, 2]):
            response = self._patch_fault(bad)
            self.assertEqual(response.status_code, 400, f'fault={bad!r} 应返回 400')
            self.assertIn('容错配置需为对象', str(response.data['data']['extra']))

    # ---------- 动作约束 ----------

    def test_dialog_step_fault_rejected(self):
        """dialog 步（无可执行动作）配容错 → 400"""
        dialog_step = self._mk_step(2, 'dialog')
        response = self._patch_fault({'timeout': 5}, step=dialog_step)
        self.assertEqual(response.status_code, 400)
        self.assertIn('对话框步骤无可执行动作，不能配置容错',
                      str(response.data['data']['extra']))
        dialog_step.refresh_from_db()
        self.assertEqual(dialog_step.extra, {})

    def test_open_step_continue_on_fail_rejected(self):
        """open/switch_tab 步 continue_on_fail=True → 400（失败继续会让后续步骤悬空）"""
        open_step = self._mk_step(2, 'open', value='https://example.com')
        response = self._patch_fault({'timeout': 5, 'continue_on_fail': True}, step=open_step)
        self.assertEqual(response.status_code, 400)
        self.assertIn('导航/页态承载步骤不允许失败继续',
                      str(response.data['data']['extra']))
        switch_step = self._mk_step(3, 'switch_tab', extra={'tab_id': 'tab_2'})
        response2 = self._patch_fault({'continue_on_fail': True}, step=switch_step)
        self.assertEqual(response2.status_code, 400)
        self.assertIn('导航/页态承载步骤不允许失败继续',
                      str(response2.data['data']['extra']))

    def test_open_step_timeout_retry_allowed(self):
        """open 步仅配 timeout/retry（不带 continue_on_fail=True）→ 放行"""
        open_step = self._mk_step(2, 'open', value='https://example.com')
        fault = {'timeout': 15, 'retry': 1}
        response = self._patch_fault(fault, step=open_step)
        self.assertEqual(response.status_code, 200)
        open_step.refresh_from_db()
        self.assertEqual(open_step.extra['fault'], fault)

    # ---------- 零回归 ----------

    def test_extra_without_fault_unaffected(self):
        """无 fault 键的 extra 更新不受影响；fault=None/空 dict 同样放行"""
        response = self.client.patch(self._url(self.step),
                                     {'extra': {'param_name': 'project_name'}},
                                     format='json')
        self.assertEqual(response.status_code, 200)
        self.step.refresh_from_db()
        self.assertEqual(self.step.extra, {'param_name': 'project_name'})
        for empty in (None, {}):
            response = self._patch_fault(empty)
            self.assertEqual(response.status_code, 200, f'fault={empty!r} 应放行')

    # ---------- 权限 ----------

    def test_non_member_forbidden(self):
        """非项目成员 PATCH 步骤 → 403"""
        other = User.objects.create_user(username='outsider', password='12345')
        c2 = APIClient()
        c2.force_authenticate(other)
        response = c2.patch(self._url(self.step),
                            {'extra': {'fault': {'timeout': 5}}}, format='json')
        self.assertEqual(response.status_code, 403)
