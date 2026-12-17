"""US-REPAIR-01 备用定位链（服务端面）测试。

覆盖：_save_step 落库 locators / 非法退 []、save-as-element 创建沉淀 + 已存在不覆盖、
client_api 返回体含 locators、DebugPlatformClient.get_element 含 locators、
_elem_dict 非空并入 + 空不带。
"""
import hashlib

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import ApiToken, Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.debug_interpreter import DebugPlatformClient
from apps.ui_auto.services.recorder_service import RecordSessionService
from apps.ui_auto.services.script_generator import ScriptGenerator


class Repair01Test(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com',
            created_by=self.user)
        self.service = RecordSessionService()
        self.locators = [
            {'method': 'css selector', 'value': '#submit'},
            {'method': 'xpath', 'value': '//button[@type="submit"]', 'elem_index': 0},
            {'method': 'text', 'value': '提交'},
        ]

    # ---- _save_step 落库 ----

    def test_save_step_persists_locators(self):
        """录制步骤带候选定位：原样落库"""
        self.service._save_step(self.session.id, {
            'action': 'click', 'method': 'css selector', 'value': '#submit',
            'locators': self.locators,
        })
        step = RecordStep.objects.get(session=self.session)
        self.assertEqual(step.locators, self.locators)

    def test_save_step_without_locators_defaults_empty(self):
        """不带 locators 字段：落 []（向后兼容旧 recorder.js）"""
        self.service._save_step(self.session.id, {
            'action': 'click', 'method': 'css selector', 'value': '#a',
        })
        step = RecordStep.objects.get(session=self.session)
        self.assertEqual(step.locators, [])

    def test_save_step_invalid_locators_fallback_empty(self):
        """非法 locators（非 list / 缺字段 / 非字符串 / 空串）整体退 []，不阻断步骤保存"""
        invalid_cases = [
            'not-a-list',
            {'method': 'css selector', 'value': '#x'},
            [{'method': 'css selector'}],  # 缺 value
            [{'method': 123, 'value': '#x'}],  # 非字符串 method
            [{'method': '', 'value': '#x'}],  # 空 method
            [{'method': 'css selector', 'value': '#x'}, 'junk'],  # 混入非 dict
        ]
        for i, locators in enumerate(invalid_cases):
            self.service._save_step(self.session.id, {
                'action': 'click', 'method': 'css selector', 'value': f'#b{i}',
                'locators': locators,
            })
        steps = RecordStep.objects.filter(session=self.session).order_by('seq')
        self.assertEqual(steps.count(), len(invalid_cases))
        for step in steps:
            self.assertEqual(step.locators, [])

    # ---- save-as-element 沉淀 ----

    def test_save_as_element_persists_locators_on_create(self):
        """创建新元素时沉淀步骤候选定位"""
        step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#submit', locators=self.locators)
        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(
            f'/api/v1/ui/record-steps/{step.id}/save-as-element/',
            {'name': '提交按钮'}, format='json')
        self.assertEqual(response.status_code, 201)
        element = Element.objects.get(name='提交按钮')
        self.assertEqual(element.locators, self.locators)

    def test_save_as_element_existing_not_overwritten(self):
        """已存在同定位元素：仅关联不覆盖其 locators（保守口径）"""
        old_locators = [{'method': 'xpath', 'value': '//button[1]'}]
        element = Element.objects.create(
            project=self.project, name='旧按钮', method='css selector', value='#submit',
            locators=old_locators, created_by=self.user)
        step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#submit', locators=self.locators)
        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.post(
            f'/api/v1/ui/record-steps/{step.id}/save-as-element/', {}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['data']['created'])
        element.refresh_from_db()
        self.assertEqual(element.locators, old_locators)

    # ---- 下发通道 ----

    def test_client_api_returns_locators(self):
        """GET client/elements/{id}/ 返回体含 locators"""
        element = Element.objects.create(
            project=self.project, name='提交按钮', method='css selector', value='#submit',
            locators=self.locators, created_by=self.user)
        raw = 'tok-repair01'
        ApiToken.objects.create(
            token_hash=hashlib.sha256(raw.encode()).hexdigest(), project=self.project,
            subsystem='ui', is_active=True,
            expired_at=timezone.now() + timezone.timedelta(days=90))
        token_client = APIClient()
        token_client.defaults['HTTP_X_CLIENT_TOKEN'] = raw
        response = token_client.get(f'/api/v1/ui/client/elements/{element.id}/')
        self.assertEqual(response.status_code, 200)
        # US-REPAIR-04：每条候选附 weight（无统计记录=1.0），其余字段原样
        self.assertEqual(response.data['data']['locators'],
                         [dict(loc, weight=1.0) for loc in self.locators])

    def test_client_api_returns_locators_empty_default(self):
        """无候选元素返回空数组（旧数据兼容）"""
        element = Element.objects.create(
            project=self.project, name='旧按钮', method='css selector', value='#old',
            created_by=self.user)
        raw = 'tok-repair01-empty'
        ApiToken.objects.create(
            token_hash=hashlib.sha256(raw.encode()).hexdigest(), project=self.project,
            subsystem='ui', is_active=True,
            expired_at=timezone.now() + timezone.timedelta(days=90))
        token_client = APIClient()
        token_client.defaults['HTTP_X_CLIENT_TOKEN'] = raw
        response = token_client.get(f'/api/v1/ui/client/elements/{element.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['locators'], [])

    def test_debug_client_get_element_returns_locators(self):
        """debug 通道 get_element 含 locators"""
        element = Element.objects.create(
            project=self.project, name='提交按钮', method='css selector', value='#submit',
            locators=self.locators, created_by=self.user)
        data = DebugPlatformClient().get_element(element.id)
        self.assertEqual(data['locators'], self.locators)

    # ---- 脚本生成器内联下发 ----

    def test_elem_dict_merges_locators_when_non_empty(self):
        """_elem_dict：step.locators 非空并入内联 dict，生成脚本可解析"""
        step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#submit', locators=self.locators)
        d = ScriptGenerator._elem_dict(step)
        self.assertEqual(d['locators'], self.locators)

        result = ScriptGenerator.generate_for_session(self.session.id)
        # PostgreSQL 的 jsonb 会重排对象键序（SQLite 保留插入序），故用「从库里重读」的同源值断言，
        # 只校验 locators 被内联下发，不锁定键序。
        reloaded = ScriptGenerator._elem_dict(RecordStep.objects.get(id=step.id))
        self.assertIn(f"'locators': {repr(reloaded['locators'])}", result['script'])
        import ast
        ast.parse(result['script'])

    def test_elem_dict_empty_locators_not_included(self):
        """_elem_dict：locators 为空不带 locators 键（不污染协议）"""
        step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#submit')
        d = ScriptGenerator._elem_dict(step)
        self.assertNotIn('locators', d)
