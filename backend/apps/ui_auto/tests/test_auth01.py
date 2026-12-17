"""登录态捕获与存储测试（US-AUTH-01）。

覆盖：模型维度唯一/upsert 覆盖/默认标记条件唯一；捕获生命周期（mock headed
浏览器：发起→完成导出→取消→超时自取消）；重放提取（mock playwright + 真实
解释器：成功/步失败/secrets 双来源/一次性密码即用即弃）；序列化红线
（storage_state 永不回显）；权限 403；端点校验面。
"""
import os
import threading
import time
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import AuthProfile, RecordSession, RecordStep, TestCase as UiTestCase
from apps.ui_auto.services.auth_service import (
    AuthCaptureService, CaptureUnavailable, _upsert_profile, headed_interactive,
)


def _mock_playwright(storage_state=None):
    page = MagicMock(name='page')
    page.url = 'http://x.com/login'
    context = MagicMock(name='context')
    context.new_page.return_value = page
    context.storage_state.return_value = storage_state or {'cookies': [{'name': 'sid'}], 'origins': []}
    browser = MagicMock(name='browser')
    browser.new_context.return_value = context
    pw = MagicMock(name='playwright')
    pw.chromium.launch.return_value = browser
    cm = MagicMock(name='sync_playwright_cm')
    cm.start.return_value = pw
    return page, context, cm


def make_fixtures(tc):
    tc.user = User.objects.create_user(username='testuser', password='12345')
    tc.project = Project.objects.create(
        name='P', owner=tc.user, environments=['http://x.com'])
    tc.session = RecordSession.objects.create(
        project=tc.project, name='S', host='http://x.com/login', status='stopped',
        created_by=tc.user)


class AuthProfileModelTest(TestCase):
    def setUp(self):
        make_fixtures(self)

    def test_upsert_overwrite_refreshes(self):
        p1 = _upsert_profile(self.project, 'http://x.com', 'admin', {'cookies': [{'n': 1}]})
        self.assertTrue(AuthProfile.objects.filter(
            project=self.project, host='http://x.com', name='admin').exists())
        p2 = _upsert_profile(self.project, 'http://x.com', 'admin', {'cookies': [{'n': 2}]})
        self.assertEqual(p1.id, p2.id)  # 同维度覆盖同一条（无历史版本）
        self.assertEqual(AuthProfile.objects.filter(
            project=self.project, host='http://x.com', name='admin').count(), 1)
        p2.refresh_from_db()
        self.assertEqual(p2.storage_state['cookies'][0]['n'], 2)
        self.assertGreaterEqual(p2.last_refreshed_at, p1.last_refreshed_at)

    def test_default_per_env_unique(self):
        _upsert_profile(self.project, 'http://x.com', 'a', {})
        _upsert_profile(self.project, 'http://x.com', 'b', {})
        pa = AuthProfile.objects.get(name='a')
        pb = AuthProfile.objects.get(name='b')
        pa.is_default = True
        pa.save(update_fields=['is_default'])
        pb.is_default = True
        from django.db import IntegrityError
        with self.assertRaises(IntegrityError):
            pb.save(update_fields=['is_default'])  # 同环境双默认 → 条件唯一拦截


class AuthCaptureLifecycleTest(TransactionTestCase):
    """捕获生命周期（worker 线程跨线程读写 SQLite，TransactionTestCase 防锁表）。"""

    def setUp(self):
        make_fixtures(self)

    @patch('apps.ui_auto.services.auth_service.sync_playwright')
    def test_start_complete_upsert(self, mock_pw):
        page, context, cm = _mock_playwright()
        mock_pw.return_value = cm
        svc = AuthCaptureService()
        cid = svc.start_capture(self.project, 'http://x.com', 'admin')
        self.assertEqual(svc.get_capture(cid)['state']['status'], 'waiting_login')

        profile = svc.complete_capture(cid)
        self.assertTrue(AuthProfile.objects.filter(id=profile.id).exists())
        self.assertEqual(profile.storage_state['cookies'][0]['name'], 'sid')
        self.assertEqual(svc.get_capture(cid)['state']['status'], 'completed')

        # 覆盖重捕：同维度再捕 → 同一条覆盖
        context.storage_state.return_value = {'cookies': [{'name': 'sid2'}], 'origins': []}
        cid2 = svc.start_capture(self.project, 'http://x.com', 'admin', profile_id=profile.id)
        p2 = svc.complete_capture(cid2)
        self.assertEqual(p2.id, profile.id)
        p2.refresh_from_db()
        self.assertEqual(p2.storage_state['cookies'][0]['name'], 'sid2')

    def test_start_duplicate_dimension_rejected(self):
        _upsert_profile(self.project, 'http://x.com', 'admin', {})
        svc = AuthCaptureService()
        with self.assertRaises(RuntimeError) as ctx:
            svc.start_capture(self.project, 'http://x.com', 'admin')
        self.assertIn('已存在', str(ctx.exception))

    def test_start_rejected_without_visible_desktop(self):
        """容器 Xvfb 虚拟桌面（UITEST_HEADED_VISIBLE=0）不得开无人可见的捕获浏览器。"""
        svc = AuthCaptureService()
        with patch.dict(os.environ, {'UITEST_HEADED_VISIBLE': '0'}):
            with self.assertRaises(CaptureUnavailable) as ctx:
                svc.start_capture(self.project, 'http://x.com', 'admin')
        self.assertIn('HEADED_DISPLAY', str(ctx.exception))
        self.assertEqual(svc._captures, {})

    def test_start_allowed_when_display_visible(self):
        """非容器运行（变量未设置）按可见处理，捕获不被拦下。"""
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(headed_interactive())

    @patch('apps.ui_auto.services.auth_service.sync_playwright')
    def test_cancel_idempotent(self, mock_pw):
        page, context, cm = _mock_playwright()
        mock_pw.return_value = cm
        svc = AuthCaptureService()
        cid = svc.start_capture(self.project, 'http://x.com', 'admin')
        self.assertTrue(svc.cancel_capture(cid))
        self.assertEqual(svc.get_capture(cid)['state']['status'], 'cancelled')
        self.assertTrue(svc.cancel_capture(99999))  # 不存在也幂等

    @patch('apps.ui_auto.services.auth_service.CAPTURE_WAIT_SECONDS', 1)
    @patch('apps.ui_auto.services.auth_service.sync_playwright')
    def test_waiting_timeout_auto_cancel(self, mock_pw):
        page, context, cm = _mock_playwright()
        mock_pw.return_value = cm
        svc = AuthCaptureService()
        cid = svc.start_capture(self.project, 'http://x.com', 'admin')
        deadline = time.time() + 10
        while time.time() < deadline:
            if svc.get_capture(cid)['state']['status'] == 'timeout':
                break
            time.sleep(0.3)
        self.assertEqual(svc.get_capture(cid)['state']['status'], 'timeout')
        with self.assertRaises(RuntimeError):
            svc.complete_capture(cid)  # 超时后不可导出


class AuthExtractionTest(TransactionTestCase):
    """重放提取（备选路径）。"""

    def setUp(self):
        make_fixtures(self)
        RecordStep.objects.create(session=self.session, seq=1, action='open',
                                  value='http://x.com/login')
        RecordStep.objects.create(session=self.session, seq=2, action='click',
                                  method='css selector', value='#a')

    @patch('apps.ui_auto.services.auth_service.sync_playwright')
    def test_extract_success_with_one_time_password(self, mock_pw):
        page, context, cm = _mock_playwright()
        page.url = 'http://x.com/portal'
        page.locator.return_value.count.return_value = 0
        mock_pw.return_value = cm
        svc = AuthCaptureService()
        eid = svc.start_extraction(self.session, 'admin', password='OneTime@123')
        deadline = time.time() + 10
        while time.time() < deadline:
            if svc.get_extraction(eid)['state']['status'] != 'running':
                break
            time.sleep(0.2)
        state = svc.get_extraction(eid)['state']
        self.assertEqual(state['status'], 'success')
        self.assertGreaterEqual(page.wait_for_timeout.call_count, 2)
        profile = AuthProfile.objects.get(id=state['profile_id'])
        self.assertEqual(profile.host, 'http://x.com/login')
        self.assertEqual(profile.name, 'admin')

    @patch('apps.ui_auto.services.auth_service.sync_playwright')
    def test_extract_success_with_bound_case_secrets(self, mock_pw):
        page, context, cm = _mock_playwright()
        page.url = 'http://x.com/portal'
        page.locator.return_value.count.return_value = 0
        mock_pw.return_value = cm
        case = UiTestCase.objects.create(
            project=self.project, name='C', secrets={'登录密码': 'Real@123'},
            created_by=self.user)
        self.session.bound_case = case
        self.session.save(update_fields=['bound_case'])
        svc = AuthCaptureService()
        eid = svc.start_extraction(self.session, 'admin')
        deadline = time.time() + 10
        while time.time() < deadline:
            if svc.get_extraction(eid)['state']['status'] != 'running':
                break
            time.sleep(0.2)
        self.assertEqual(svc.get_extraction(eid)['state']['status'], 'success')

    def test_extract_no_password_rejected(self):
        svc = AuthCaptureService()
        with self.assertRaises(RuntimeError) as ctx:
            svc.start_extraction(self.session, 'admin')
        self.assertIn('无可用密码', str(ctx.exception))

    def test_wait_authenticated_page_rejects_persistent_login_page(self):
        page = MagicMock()
        page.url = 'http://x.com/login'
        page.locator.return_value.count.return_value = 1
        with self.assertRaisesRegex(RuntimeError, '仍停留在登录页'):
            AuthCaptureService._wait_authenticated_page(page, timeout_ms=1)

    def test_wait_authenticated_page_requires_stable_non_login_page(self):
        page = MagicMock()
        page.url = 'http://x.com/portal'
        page.locator.return_value.count.return_value = 0
        AuthCaptureService._wait_authenticated_page(page, timeout_ms=100)
        self.assertEqual(page.wait_for_timeout.call_count, 1)

    def test_extract_recording_session_rejected(self):
        self.session.status = 'recording'
        self.session.save(update_fields=['status'])
        svc = AuthCaptureService()
        with self.assertRaises(RuntimeError) as ctx:
            svc.start_extraction(self.session, 'admin', password='x')
        self.assertIn('已停止', str(ctx.exception))

    @patch('apps.ui_auto.services.auth_service.sync_playwright')
    def test_extract_step_failure_reported(self, mock_pw):
        page, context, cm = _mock_playwright()
        page.goto.side_effect = TimeoutError('导航超时')
        mock_pw.return_value = cm
        svc = AuthCaptureService()
        eid = svc.start_extraction(self.session, 'admin', password='x')
        deadline = time.time() + 10
        while time.time() < deadline:
            if svc.get_extraction(eid)['state']['status'] != 'running':
                break
            time.sleep(0.2)
        state = svc.get_extraction(eid)['state']
        self.assertEqual(state['status'], 'failed')
        self.assertIn('步骤 1', state['error'])
        self.assertFalse(AuthProfile.objects.filter(name='admin').exists())  # 失败不落库


class AuthEndpointTest(TestCase):
    def setUp(self):
        make_fixtures(self)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.profile = _upsert_profile(
            self.project, 'http://x.com', 'admin',
            {'cookies': [{'name': 'sid', 'value': 'SECRET-VALUE-123'}], 'origins': []})

    def test_list_metadata_redline(self):
        res = self.client.get(f'/api/v1/ui/projects/{self.project.id}/auth-profiles/')
        self.assertEqual(res.status_code, 200)
        body = res.content.decode('utf-8')
        self.assertNotIn('SECRET-VALUE-123', body)   # 红线：值永不回显
        self.assertNotIn('storage_state', body)      # 字段名也不出现
        row = res.json()['data']['results'][0]
        self.assertEqual(set(row.keys()),
                         {'id', 'name', 'host', 'is_default', 'last_refreshed_at', 'created_at'})

    def test_non_member_forbidden(self):
        other = User.objects.create_user(username='outsider', password='12345')
        c2 = APIClient()
        c2.force_authenticate(other)
        res = c2.get(f'/api/v1/ui/projects/{self.project.id}/auth-profiles/')
        self.assertEqual(res.status_code, 403)
        res2 = c2.post(f'/api/v1/ui/projects/{self.project.id}/auth-profiles/captures/',
                       {'host': 'http://x.com', 'name': 'x'}, format='json')
        self.assertEqual(res2.status_code, 403)

    def test_capture_create_validation(self):
        res = self.client.post(
            f'/api/v1/ui/projects/{self.project.id}/auth-profiles/captures/',
            {'host': '', 'name': 'x'}, format='json')
        self.assertEqual(res.status_code, 400)
        res2 = self.client.post(
            f'/api/v1/ui/projects/{self.project.id}/auth-profiles/captures/',
            {'host': 'http://x.com', 'name': 'admin'}, format='json')
        self.assertEqual(res2.status_code, 400)  # 撞维度（已有 admin）
        self.assertIn('已存在', res2.json()['message'])

    def test_capture_create_rejected_without_visible_desktop(self):
        """容器无宿主桌面：明确 400 提示，而不是开一个谁都看不见的浏览器。"""
        with patch.dict(os.environ, {'UITEST_HEADED_VISIBLE': '0'}):
            res = self.client.post(
                f'/api/v1/ui/projects/{self.project.id}/auth-profiles/captures/',
                {'host': 'http://x.com', 'name': 'fresh'}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('HEADED_DISPLAY', res.json()['message'])

    def test_delete_and_default_toggle(self):
        url = f'/api/v1/ui/auth-profiles/{self.profile.id}/'
        res = self.client.post(f'{url}set-default/', {}, format='json')
        self.assertEqual(res.status_code, 200)
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.is_default)
        res2 = self.client.post(f'{url}unset-default/', {}, format='json')
        self.assertEqual(res2.status_code, 200)
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.is_default)
        res3 = self.client.delete(url)
        self.assertEqual(res3.status_code, 200)
        self.assertFalse(AuthProfile.objects.filter(id=self.profile.id).exists())

    def test_extract_endpoint_recording_session_400(self):
        s = RecordSession.objects.create(
            project=self.project, name='S2', host='http://x.com', status='recording',
            created_by=self.user)
        res = self.client.post(f'/api/v1/ui/record-sessions/{s.id}/extract-auth/',
                               {'name': 'x'}, format='json')
        self.assertEqual(res.status_code, 400)
