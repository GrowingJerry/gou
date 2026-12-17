"""一键刷新互斥作用域与提取僵死复位测试（issue #37）。

覆盖：互斥按 source_session 收窄（跨 profile 刷新互不阻塞、同 profile 仍 409）；
提取任务超时僵死自动复位（锁释放可再次发起、状态落 timeout）；服务级
has_running_extraction 全域/会话级判定与清扫口径。
"""
import time
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.auth_views import auth_service
from apps.ui_auto.models import AuthProfile, RecordSession
from apps.ui_auto.services.auth_service import EXTRACTION_TIMEOUT_SECONDS, AuthCaptureService


def _running_entry(session_id, started_at=None):
    return {'state': {'status': 'running', 'created_at': timezone.now().isoformat(),
                      'started_at': started_at if started_at is not None else time.monotonic(),
                      'session_id': session_id, 'name': 'x', 'error': '', 'profile_id': None}}


class RefreshMutexScopeTest(TestCase):
    def setUp(self):
        auth_service._extractions.clear()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(
            name='P', owner=self.user, environments=['http://x.com'])
        self.session1 = RecordSession.objects.create(
            project=self.project, name='S1', host='http://x.com/', status='stopped',
            created_by=self.user)
        self.session2 = RecordSession.objects.create(
            project=self.project, name='S2', host='http://x.com/', status='stopped',
            created_by=self.user)
        self.profile1 = AuthProfile.objects.create(
            project=self.project, host='http://x.com/', name='p1',
            storage_state={}, last_refreshed_at=timezone.now(),
            source_session=self.session1)
        self.profile2 = AuthProfile.objects.create(
            project=self.project, host='http://x.com/', name='p2',
            storage_state={}, last_refreshed_at=timezone.now(),
            source_session=self.session2)
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def tearDown(self):
        auth_service._extractions.clear()

    def _refresh(self, profile):
        return self.client.post(f'/api/v1/ui/auth-profiles/{profile.id}/refresh/', {}, format='json')

    @patch('apps.ui_auto.auth_views.auth_service.start_extraction', return_value=9)
    def test_other_profile_running_does_not_block(self, mock_start):
        auth_service._extractions[1] = _running_entry(self.session1.id)
        res = self._refresh(self.profile2)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['data']['mode'], 'replay')
        mock_start.assert_called_once()

    @patch('apps.ui_auto.auth_views.auth_service.start_extraction')
    def test_same_profile_running_blocked(self, mock_start):
        auth_service._extractions[1] = _running_entry(self.session1.id)
        res = self._refresh(self.profile1)
        self.assertEqual(res.status_code, 409)
        mock_start.assert_not_called()

    @patch('apps.ui_auto.auth_views.auth_service.start_extraction', return_value=9)
    def test_stale_running_auto_reset_then_allowed(self, mock_start):
        stale_at = time.monotonic() - (EXTRACTION_TIMEOUT_SECONDS + 120)
        auth_service._extractions[1] = _running_entry(self.session1.id, started_at=stale_at)
        res = self._refresh(self.profile1)
        self.assertEqual(res.status_code, 200)
        mock_start.assert_called_once()
        state = auth_service._extractions[1]['state']
        self.assertEqual(state['status'], 'timeout')
        self.assertIn('复位', state['error'])


class HasRunningExtractionTest(TestCase):
    def setUp(self):
        self.svc = AuthCaptureService()

    def test_session_scoped_match(self):
        self.svc._extractions[1] = _running_entry(session_id=11)
        self.assertTrue(self.svc.has_running_extraction(session_id=11))
        self.assertFalse(self.svc.has_running_extraction(session_id=22))
        self.assertTrue(self.svc.has_running_extraction())

    def test_non_running_not_counted(self):
        entry = _running_entry(session_id=11)
        entry['state']['status'] = 'success'
        self.svc._extractions[1] = entry
        self.assertFalse(self.svc.has_running_extraction(session_id=11))

    def test_stale_running_reset(self):
        stale_at = time.monotonic() - (EXTRACTION_TIMEOUT_SECONDS + 120)
        self.svc._extractions[1] = _running_entry(session_id=11, started_at=stale_at)
        self.assertFalse(self.svc.has_running_extraction(session_id=11))
        self.assertEqual(self.svc._extractions[1]['state']['status'], 'timeout')

    def test_fresh_running_not_reset(self):
        self.svc._extractions[1] = _running_entry(session_id=11)
        self.assertTrue(self.svc.has_running_extraction(session_id=11))
        self.assertEqual(self.svc._extractions[1]['state']['status'], 'running')
