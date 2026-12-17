"""#51：已关联元素库步骤的编辑二选一（仅改本步解绑 / 同步改库），不再静默丢弃。"""

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep


class RecordStepSyncElementTest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', status='stopped', created_by=self.user)
        self.element = Element.objects.create(
            project=self.project, name='submit_btn', method='css selector', value='#submit')
        self.linked_step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#submit', element=self.element)
        self.plain_step = RecordStep.objects.create(
            session=self.session, seq=2, action='click', method='css selector', value='#plain')
        self.client.force_authenticate(user=self.user)

    def _patch(self, step, data):
        return self.client.patch(f'/api/v1/ui/record-steps/{step.id}/', data, format='json')

    def test_linked_step_locator_edit_without_sync_element_400(self):
        """已关联元素库改定位但未指定 sync_element → 400，步骤与元素均不变（不再静默丢弃）"""
        response = self._patch(self.linked_step, {'value': '#new'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('sync_element', response.data['message'])
        self.linked_step.refresh_from_db()
        self.element.refresh_from_db()
        self.assertEqual(self.linked_step.value, '#submit')
        self.assertEqual(self.linked_step.element_id, self.element.id)
        self.assertEqual(self.element.value, '#submit')

    def test_sync_element_step_unbinds_and_applies(self):
        """sync_element=step：步骤定位更新 + 解绑元素库，元素本身不动"""
        response = self._patch(self.linked_step, {'value': '#new', 'sync_element': 'step'})
        self.assertEqual(response.status_code, 200)
        self.linked_step.refresh_from_db()
        self.element.refresh_from_db()
        self.assertEqual(self.linked_step.value, '#new')
        self.assertIsNone(self.linked_step.element_id)
        self.assertIsNone(response.data['data']['element'])
        self.assertEqual(self.element.value, '#submit')

    def test_sync_element_library_updates_element_in_transaction(self):
        """sync_element=library：步骤与关联 Element 定位同事务更新，关联保留"""
        response = self._patch(self.linked_step, {
            'method': 'xpath', 'value': '//button[@id="new"]', 'sync_element': 'library'})
        self.assertEqual(response.status_code, 200)
        self.linked_step.refresh_from_db()
        self.element.refresh_from_db()
        self.assertEqual(self.linked_step.method, 'xpath')
        self.assertEqual(self.linked_step.value, '//button[@id="new"]')
        self.assertEqual(self.linked_step.element_id, self.element.id)
        self.assertEqual(self.element.method, 'xpath')
        self.assertEqual(self.element.value, '//button[@id="new"]')

    def test_linked_step_input_value_only_edit_no_sync_required(self):
        """仅改 input_value（不触定位）不需 sync_element：行为不变，关联保留"""
        input_step = RecordStep.objects.create(
            session=self.session, seq=3, action='input',
            method='css selector', value='#name', input_value='old', element=self.element)
        response = self._patch(input_step, {'input_value': 'new'})
        self.assertEqual(response.status_code, 200)
        input_step.refresh_from_db()
        self.assertEqual(input_step.input_value, 'new')
        self.assertEqual(input_step.element_id, self.element.id)

    def test_unlinked_step_edit_unchanged(self):
        """未关联元素的步骤编辑行为不变（无需 sync_element）"""
        response = self._patch(self.plain_step, {'value': '#new-plain'})
        self.assertEqual(response.status_code, 200)
        self.plain_step.refresh_from_db()
        self.assertEqual(self.plain_step.value, '#new-plain')

    def test_invalid_sync_element_400(self):
        """非法 sync_element 取值 → 400"""
        response = self._patch(self.linked_step, {'value': '#new', 'sync_element': 'bogus'})
        self.assertEqual(response.status_code, 400)
        self.linked_step.refresh_from_db()
        self.assertEqual(self.linked_step.value, '#submit')

    def test_linked_step_unchanged_locator_with_sync_element_keeps_binding(self):
        """US-ELEM-04 审查修复：前端恒提交 method/value+sync_element，
        定位与现值逐字节相同（未实际改动）时保持绑定，sync_element 被忽略"""
        response = self._patch(self.linked_step, {
            'method': 'css selector', 'value': '#submit', 'sync_element': 'step'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['message'], '保存成功')
        self.linked_step.refresh_from_db()
        self.element.refresh_from_db()
        self.assertEqual(self.linked_step.element_id, self.element.id)
        self.assertEqual(self.element.value, '#submit')

    def test_linked_step_non_locator_edit_full_payload_keeps_binding(self):
        """US-ELEM-04 审查修复：仅改 input_value、随包带原 method/value 与
        sync_element=step（前端真实完整载荷）→ 200 且不解绑、不同步改库"""
        input_step = RecordStep.objects.create(
            session=self.session, seq=3, action='input',
            method='css selector', value='#name', input_value='old', element=self.element)
        response = self._patch(input_step, {
            'action': 'input', 'method': 'css selector', 'value': '#name',
            'input_value': 'new', 'extra': {}, 'sync_element': 'step'})
        self.assertEqual(response.status_code, 200)
        input_step.refresh_from_db()
        self.element.refresh_from_db()
        self.assertEqual(input_step.input_value, 'new')
        self.assertEqual(input_step.element_id, self.element.id)
        self.assertEqual(self.element.value, '#submit')

    def test_linked_step_changed_locator_still_requires_sync_element(self):
        """定位真改动仍强制二选一：回归 #51 原口径（防修复过度放宽）"""
        response = self._patch(self.linked_step, {
            'method': 'css selector', 'value': '#submit', 'input_value': 'x'})
        self.assertEqual(response.status_code, 200)  # 定位未变：不要求 sync_element
        response = self._patch(self.linked_step, {
            'method': 'css selector', 'value': '#changed'})
        self.assertEqual(response.status_code, 400)  # 定位变了：缺 sync_element 仍 400
