"""自愈留痕 + 报告页一键改库测试（US-REPAIR-03）。

覆盖：客户端留痕上报端点（201 落库/confidence 取最佳相似度/401/归属 403/校验 400/404）；
报告留痕列表 GET（字段 + 截图 base64 内嵌/读失败空串/404/403/空结果/元素已删兜底）；
一键改库 apply（改库四件套：主定位更新 + locators 降级（旧主定位降首位 + 未选中候选，
去重截断 3 条）+ 审计 source='report_manual'/confidence/run_id + 影响摘要计数；
幂等同值不写审计；404/403/400）。
"""
import base64
import hashlib
import os
import tempfile

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import ApiToken, Project
from apps.ui_auto.models import (
    Element, ElementChangeLog, HealCandidate, RecordSession, RecordStep, TestReport,
)

CANDIDATES = [
    {'method': 'css selector', 'value': '#new', 'similarity': 0.9},
    {'method': 'xpath', 'value': '//old', 'similarity': 0.85},  # 与旧主定位重复 → 降级时去重
    {'method': 'xpath', 'value': '//b', 'similarity': 0.8},
    {'method': 'text', 'value': '登录', 'similarity': 0.7},
]


def _make_token(project, raw='tok-repair03'):
    ApiToken.objects.create(
        token_hash=hashlib.sha256(raw.encode()).hexdigest(), project=project,
        subsystem='ui', is_active=True,
        expired_at=timezone.now() + timezone.timedelta(days=90))


class HealCandidateReportAPITest(TestCase):
    """客户端留痕上报端点（POST /api/v1/ui/client/heal-candidates/）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.element = Element.objects.create(
            project=self.project, name='登录按钮', method='xpath',
            value='//button[@id="login"]', created_by=self.user)
        self.report = TestReport.objects.create(project=self.project, host='https://e.com')
        _make_token(self.project)
        self.client = APIClient()
        self.client.defaults['HTTP_X_CLIENT_TOKEN'] = 'tok-repair03'
        self.url = '/api/v1/ui/client/heal-candidates/'
        self.payload = {
            'run_id': self.report.id,
            'element_id': self.element.id,
            'old_method': 'xpath',
            'old_value': '//button[@id="login"]',
            'candidates': CANDIDATES,
            'screenshot_path': 'shots/fail.png',
        }

    def test_report_created_201_and_fields_persisted(self):
        """正常上报：201 + 字段落库（confidence 取最佳候选相似度）"""
        response = self.client.post(self.url, self.payload, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['code'], 0)

        heal = HealCandidate.objects.get(id=response.data['data']['id'])
        self.assertEqual(heal.run_id, self.report.id)
        self.assertEqual(heal.element_id, self.element.id)
        self.assertEqual(heal.old_method, 'xpath')
        self.assertEqual(heal.old_value, '//button[@id="login"]')
        self.assertEqual(heal.candidates, CANDIDATES)
        self.assertEqual(heal.confidence, 0.9)
        self.assertEqual(heal.screenshot_path, 'shots/fail.png')
        self.assertIsNone(heal.created_by)

    def test_report_screenshot_path_optional(self):
        """screenshot_path 缺省落空串"""
        payload = dict(self.payload)
        payload.pop('screenshot_path')
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, 201)
        heal = HealCandidate.objects.get()
        self.assertEqual(heal.screenshot_path, '')

    def test_report_no_token_401(self):
        """未携带 Token 返回 401"""
        client = APIClient()
        response = client.post(self.url, self.payload, format='json')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(HealCandidate.objects.count(), 0)

    def test_report_run_other_project_403(self):
        """Token 项目与报告所属项目不符返回 403"""
        other_project = Project.objects.create(name='Other', owner=self.user)
        other_run = TestReport.objects.create(project=other_project)
        payload = dict(self.payload, run_id=other_run.id)
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(HealCandidate.objects.count(), 0)

    def test_report_element_other_project_403(self):
        """Token 项目与元素所属项目不符返回 403"""
        other_project = Project.objects.create(name='Other', owner=self.user)
        other_element = Element.objects.create(
            project=other_project, name='别人的按钮', method='id', value='x')
        payload = dict(self.payload, element_id=other_element.id)
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(HealCandidate.objects.count(), 0)

    def test_report_run_not_found_404(self):
        payload = dict(self.payload, run_id=99999)
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, 404)

    def test_report_element_not_found_404(self):
        payload = dict(self.payload, element_id=99999)
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, 404)

    def test_report_missing_fields_400(self):
        """缺必填字段 / candidates 非法返回 400 且不落库"""
        bad_payloads = [
            {k: v for k, v in self.payload.items() if k != 'run_id'},
            {k: v for k, v in self.payload.items() if k != 'element_id'},
            {k: v for k, v in self.payload.items() if k != 'old_method'},
            {k: v for k, v in self.payload.items() if k != 'old_value'},
            dict(self.payload, candidates=[]),
            dict(self.payload, candidates='not-a-list'),
            dict(self.payload, candidates=[{'method': 'xpath'}]),            # 缺 value
            dict(self.payload, candidates=[{'method': '', 'value': '#x'}]),  # 空 method
            dict(self.payload, candidates=['junk']),
        ]
        for payload in bad_payloads:
            response = self.client.post(self.url, payload, format='json')
            self.assertEqual(response.status_code, 400, msg=f'payload={payload}')
        self.assertEqual(HealCandidate.objects.count(), 0)


class HealCandidatesListAPITest(TestCase):
    """报告留痕列表（GET /api/v1/ui/reports/{id}/heal-candidates/）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.element = Element.objects.create(
            project=self.project, name='登录按钮', method='xpath',
            value='//button[@id="login"]', created_by=self.user)
        self.report = TestReport.objects.create(project=self.project, host='https://e.com')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f'/api/v1/ui/reports/{self.report.id}/heal-candidates/'

    def _make_heal(self, screenshot_path=''):
        return HealCandidate.objects.create(
            run=self.report, element=self.element,
            old_method='xpath', old_value='//button[@id="login"]',
            candidates=CANDIDATES, confidence=0.9, screenshot_path=screenshot_path)

    def test_list_results_with_screenshot_b64(self):
        """留痕行字段齐全 + 截图文件 base64 内嵌下发"""
        png_bytes = b'\x89PNG\r\n\x1a\n-fake-image'
        fd, path = tempfile.mkstemp(suffix='.png')
        with os.fdopen(fd, 'wb') as f:
            f.write(png_bytes)
        self.addCleanup(os.unlink, path)

        heal = self._make_heal(screenshot_path=path)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        results = response.data['data']['results']
        self.assertEqual(len(results), 1)
        row = results[0]
        self.assertEqual(row['id'], heal.id)
        self.assertEqual(row['element_id'], self.element.id)
        self.assertEqual(row['element_name'], '登录按钮')
        self.assertEqual(row['old_method'], 'xpath')
        self.assertEqual(row['old_value'], '//button[@id="login"]')
        # US-REPAIR-04：候选附 stats 字段（冷启动无记录=None），权重全 1.0 时相似度序不变
        self.assertEqual(row['candidates'], [dict(c, stats=None) for c in CANDIDATES])
        self.assertEqual(row['confidence'], 0.9)
        self.assertEqual(row['screenshot_b64'],
                         base64.b64encode(png_bytes).decode('ascii'))
        self.assertIn('created_at', row)

    def test_list_screenshot_read_failure_fallback_empty(self):
        """截图读盘失败退空串，不阻断列表"""
        self._make_heal(screenshot_path='nonexistent-dir/no-such.png')
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['results'][0]['screenshot_b64'], '')

    def test_list_element_deleted_graceful(self):
        """元素已删（SET_NULL）：element_id/element_name 置空，行仍可见"""
        heal = self._make_heal()
        self.element.delete()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        row = response.data['data']['results'][0]
        self.assertEqual(row['id'], heal.id)
        self.assertIsNone(row['element_id'])
        self.assertEqual(row['element_name'], '')

    def test_list_empty_results(self):
        """无留痕返回空数组"""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['results'], [])

    def test_list_report_not_found_404(self):
        response = self.client.get('/api/v1/ui/reports/99999/heal-candidates/')
        self.assertEqual(response.status_code, 404)

    def test_list_non_member_403(self):
        outsider = User.objects.create_user(username='outsider', password='12345')
        client = APIClient()
        client.force_authenticate(outsider)
        response = client.get(self.url)
        self.assertEqual(response.status_code, 403)


class ApplyHealCandidateAPITest(TestCase):
    """报告页一键改库（POST /api/v1/ui/elements/{id}/apply-heal-candidate/）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.element = Element.objects.create(
            project=self.project, name='登录按钮', method='xpath', value='//old',
            created_by=self.user)
        self.report = TestReport.objects.create(project=self.project, host='https://e.com')
        self.heal = HealCandidate.objects.create(
            run=self.report, element=self.element,
            old_method='xpath', old_value='//old',
            candidates=CANDIDATES, confidence=0.9)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com', created_by=self.user)
        # 影响摘要计数：两个步骤引用该元素
        for seq in (1, 2):
            RecordStep.objects.create(
                session=self.session, seq=seq, action='click',
                method='xpath', value='//old', element=self.element)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f'/api/v1/ui/elements/{self.element.id}/apply-heal-candidate/'
        self.payload = {
            'new_method': 'css selector', 'new_value': '#new',
            'confidence': 0.9, 'run_id': self.report.id,
        }

    def test_apply_updates_element_locators_audit_and_summary(self):
        """改库四件套：主定位 + locators 降级（旧主定位降首位、去重、截断 3 条）
        + 审计（source/confidence/run_id）+ 影响摘要计数"""
        response = self.client.post(self.url, self.payload, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['affected_steps'], 2)
        self.assertIn('该元素被 2 个步骤引用', response.data['message'])

        self.element.refresh_from_db()
        self.assertEqual(self.element.method, 'css selector')
        self.assertEqual(self.element.value, '#new')
        # 旧主定位降首位 + 未选中候选（//old 与旧主定位重复被去重），截断前 3 条
        self.assertEqual(self.element.locators, [
            {'method': 'xpath', 'value': '//old'},
            {'method': 'xpath', 'value': '//b'},
            {'method': 'text', 'value': '登录'},
        ])

        log = ElementChangeLog.objects.get(element=self.element)
        self.assertEqual((log.old_method, log.old_value), ('xpath', '//old'))
        self.assertEqual((log.new_method, log.new_value), ('css selector', '#new'))
        self.assertEqual(log.confidence, 0.9)
        self.assertEqual(log.run_id, self.report.id)
        self.assertEqual(log.source, 'report_manual')
        self.assertEqual(log.created_by, self.user)

    def test_apply_locators_truncated_to_3(self):
        """未选中候选超过 3 条时截断：旧主定位恒占首位"""
        self.heal.candidates = CANDIDATES + [
            {'method': 'css selector', 'value': '#d', 'similarity': 0.6},
            {'method': 'xpath', 'value': '//e', 'similarity': 0.5},
        ]
        self.heal.save(update_fields=['candidates'])
        response = self.client.post(self.url, self.payload, format='json')
        self.assertEqual(response.status_code, 200)
        self.element.refresh_from_db()
        self.assertEqual(len(self.element.locators), 3)
        self.assertEqual(self.element.locators[0], {'method': 'xpath', 'value': '//old'})

    def test_apply_without_run_id_only_old_demoted(self):
        """无 run_id：locators 仅降级旧主定位"""
        payload = dict(self.payload)
        payload.pop('run_id')
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, 200)
        self.element.refresh_from_db()
        self.assertEqual(self.element.locators, [{'method': 'xpath', 'value': '//old'}])
        log = ElementChangeLog.objects.get(element=self.element)
        self.assertIsNone(log.run_id)

    def test_apply_idempotent_same_values_no_audit(self):
        """新值与现状完全相同：提示且不写审计、不动 locators"""
        payload = {'new_method': 'xpath', 'new_value': '//old',
                   'confidence': 0.9, 'run_id': self.report.id}
        response = self.client.post(self.url, payload, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('已更新为相同定位', response.data['message'])
        self.assertTrue(response.data['data']['same'])
        self.assertEqual(response.data['data']['affected_steps'], 2)
        self.assertEqual(ElementChangeLog.objects.count(), 0)
        self.element.refresh_from_db()
        self.assertEqual(self.element.locators, [])

    def test_apply_element_not_found_404(self):
        response = self.client.post(
            '/api/v1/ui/elements/99999/apply-heal-candidate/', self.payload, format='json')
        self.assertEqual(response.status_code, 404)

    def test_apply_non_member_403(self):
        outsider = User.objects.create_user(username='outsider', password='12345')
        client = APIClient()
        client.force_authenticate(outsider)
        response = client.post(self.url, self.payload, format='json')
        self.assertEqual(response.status_code, 403)
        self.element.refresh_from_db()
        self.assertEqual(self.element.value, '//old')  # 未被改动
        self.assertEqual(ElementChangeLog.objects.count(), 0)

    def test_apply_duplicate_locator_409_rolls_back_candidate_and_audit(self):
        conflict = Element.objects.create(
            project=self.project, name='既有按钮', method='css selector', value='#new',
            created_by=self.user)
        response = self.client.post(self.url, self.payload, format='json')
        self.assertEqual(response.status_code, 409, response.data)
        self.assertEqual(response.data['code'], 409)
        data = response.data['data']
        self.assertEqual(data['reason'], 'locator_conflict')
        self.assertEqual(data['conflict_element']['id'], conflict.id)
        self.assertEqual(data['conflict_element']['name'], conflict.name)
        self.element.refresh_from_db()
        self.heal.refresh_from_db()
        self.assertEqual((self.element.method, self.element.value,
                          self.element.locators_version), ('xpath', '//old', 0))
        self.assertIsNone(self.heal.applied_at)
        self.assertIsNone(self.heal.applied_by)
        self.assertFalse(ElementChangeLog.objects.exists())

    def test_apply_missing_fields_400(self):
        """缺 new_method / new_value 返回 400"""
        for key in ('new_method', 'new_value'):
            payload = {k: v for k, v in self.payload.items() if k != key}
            response = self.client.post(self.url, payload, format='json')
            self.assertEqual(response.status_code, 400, msg=f'缺 {key}')
        self.assertEqual(ElementChangeLog.objects.count(), 0)
