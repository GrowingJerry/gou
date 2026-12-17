"""定位体检测试（US-VERIFY-02）。

覆盖：端点校验面（无 host/非定位动作/不存在/无权/录制中浏览器回收）、停录形态
真实 headless 集成（data: URL 页面，命中数 0/1/2 三态口径 + BR-5 原始命中数 +
批量跳过滤波）、录制中 _drain_probe_queue 单元（MagicMock page）。
"""
import threading
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import AuthProfile, RecordSession, RecordStep
from apps.ui_auto.services.locator_probe import _probe_entry_url, probe_steps
from apps.ui_auto.services.recorder_service import RecordSessionService

PROBE_PAGE = 'data:text/html,<html><body>' \
             '<input id="u">' \
             '<div class="item">a</div><div class="item">b</div>' \
             '</body></html>'


class ProbeEndpointValidationTest(TestCase):
    """端点校验面（不触浏览器）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='http://x.com', status='stopped',
            created_by=self.user)
        self.step = RecordStep.objects.create(
            session=self.session, seq=1, action='click', method='css selector', value='#a')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/probe-locator/'

    def test_no_host_400(self):
        self.session.host = ''
        self.session.save(update_fields=['host'])
        res = self.client.post(self.url, {'step_id': self.step.id}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('未配置目标环境', res.json()['message'])

    def test_non_locatable_action_400(self):
        s = RecordStep.objects.create(session=self.session, seq=2, action='open', value='http://x.com')
        res = self.client.post(self.url, {'step_id': s.id}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('无元素定位语义', res.json()['message'])

    def test_step_not_in_session_400(self):
        other = RecordSession.objects.create(
            project=self.project, name='S2', host='http://x.com', status='stopped',
            created_by=self.user)
        res = self.client.post(
            f'/api/v1/ui/record-sessions/{other.id}/probe-locator/',
            {'step_id': self.step.id}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_session_not_found_404(self):
        res = self.client.post('/api/v1/ui/record-sessions/99999/probe-locator/', {}, format='json')
        self.assertEqual(res.status_code, 404)

    def test_recording_without_browser_409(self):
        self.session.status = 'recording'
        self.session.save(update_fields=['status'])
        res = self.client.post(self.url, {'step_id': self.step.id}, format='json')
        self.assertEqual(res.status_code, 409)
        self.assertIn('录制浏览器已关闭', res.json()['message'])

    def test_batch_no_locatable_steps_400(self):
        empty = RecordSession.objects.create(
            project=self.project, name='S3', host='http://x.com', status='stopped',
            created_by=self.user)
        RecordStep.objects.create(session=empty, seq=1, action='open', value='http://x.com')
        res = self.client.post(f'/api/v1/ui/record-sessions/{empty.id}/probe-locator/',
                               {}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('无可体检', res.json()['message'])


class ProbeTempBrowserIntegrationTest(TestCase):
    """停录形态真实 headless 集成（host=data: URL 页面；BR-5 原始命中数）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='u', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host=PROBE_PAGE, status='stopped',
            created_by=self.user)

    def test_hit_count_semantics(self):
        s1 = RecordStep.objects.create(
            session=self.session, seq=1, action='input', method='css selector', value='#u')
        s2 = RecordStep.objects.create(
            session=self.session, seq=2, action='click', method='css selector', value='.item')
        s3 = RecordStep.objects.create(
            session=self.session, seq=3, action='click', method='css selector', value='#missing')
        out = probe_steps(self.session, [s1, s2, s3])
        hits = {r['step_id']: r['hit_count'] for r in out['results']}
        self.assertEqual(hits[s1.id], 1)   # 绿
        self.assertEqual(hits[s2.id], 2)   # 黄（BR-5：nth 前原始数；多命中出得来）
        self.assertEqual(hits[s3.id], 0)   # 红
        self.assertTrue(out['page_url'].startswith('data:text/html'))

    def test_env_unreachable_error(self):
        self.session.host = 'http://127.0.0.1:59999/'
        self.session.save(update_fields=['host'])
        s = RecordStep.objects.create(
            session=self.session, seq=1, action='click', method='css selector', value='#a')
        with self.assertRaises(RuntimeError) as ctx:
            probe_steps(self.session, [s])
        self.assertIn('不可达', str(ctx.exception))


class ProbeEntryUrlTest(TestCase):
    """停录体检入口页：录制起始同源 open 优先，跨源/无 open 回退 host。"""

    def setUp(self):
        self.user = User.objects.create_user(username='ub', password='12345')
        self.project = Project.objects.create(name='PB', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='SB', host='http://example.com',
            status='stopped', created_by=self.user)

    def test_uses_same_origin_open_before_first_probed_step(self):
        RecordStep.objects.create(session=self.session, seq=1, action='open',
                                  value='http://example.com/projects')
        step = RecordStep.objects.create(
            session=self.session, seq=2, action='click',
            method='css selector', value='#a')
        self.assertEqual(_probe_entry_url(self.session, [step]),
                         'http://example.com/projects')

    def test_cross_origin_open_ignored(self):
        RecordStep.objects.create(session=self.session, seq=1, action='open',
                                  value='http://other.example.com/projects')
        step = RecordStep.objects.create(
            session=self.session, seq=2, action='click',
            method='css selector', value='#a')
        self.assertEqual(_probe_entry_url(self.session, [step]), 'http://example.com')

    def test_no_open_falls_back_to_host(self):
        step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#a')
        self.assertEqual(_probe_entry_url(self.session, [step]), 'http://example.com')


class ProbeAuthInjectionTest(TestCase):
    """停录体检：临时浏览器注入会话/环境登录态（否则落在 /login，全部步骤误判失效）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='ua', password='12345')
        self.project = Project.objects.create(name='PA', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='SA', host='http://example.com',
            status='stopped', created_by=self.user)

    def _mock_pw(self):
        mock_page = MagicMock()
        mock_page.url = 'http://example.com/home'
        mock_locator = MagicMock()
        mock_locator.count.return_value = 0
        mock_page.locator.return_value = mock_locator
        mock_ctx = MagicMock()
        mock_ctx.new_page.return_value = mock_page
        mock_browser = MagicMock()
        mock_browser.new_context.return_value = mock_ctx
        mock_pw = MagicMock()
        mock_pw.return_value.start.return_value.chromium.launch.return_value = mock_browser
        return mock_pw, mock_ctx, mock_page

    @patch('client_runtime.public.tools._inject_storage_state')
    @patch('apps.ui_auto.services.locator_probe.sync_playwright')
    def test_injects_session_auth_profile(self, mock_pw, mock_inject):
        storage = {'cookies': [{'name': 'sid', 'value': 'x'}], 'origins': []}
        profile = AuthProfile.objects.create(
            project=self.project, name='登录态', host='http://example.com',
            storage_state=storage, last_refreshed_at=timezone.now())
        self.session.auth_profile = profile
        self.session.save(update_fields=['auth_profile'])
        step = RecordStep.objects.create(
            session=self.session, seq=1, action='click', method='css selector', value='#a')
        _, mock_ctx, _ = self._mock_pw()
        mock_pw.return_value.start.return_value.chromium.launch.return_value \
            .new_context.return_value = mock_ctx

        out = probe_steps(self.session, [step])

        mock_inject.assert_called_once_with(mock_ctx, storage)
        self.assertEqual(out['results'][0]['hit_count'], 0)  # 注入后仍按真实命中数呈现

    @patch('client_runtime.public.tools._inject_storage_state')
    @patch('apps.ui_auto.services.auth_resolve.resolve_auth_profile')
    @patch('apps.ui_auto.services.locator_probe.sync_playwright')
    def test_falls_back_to_environment_profile(self, mock_pw, mock_resolve, mock_inject):
        storage = {'cookies': [{'name': 'sid', 'value': 'y'}], 'origins': []}
        mock_resolve.return_value = MagicMock(id=9, storage_state=storage)
        step = RecordStep.objects.create(
            session=self.session, seq=1, action='click', method='css selector', value='#a')
        _, mock_ctx, _ = self._mock_pw()
        mock_pw.return_value.start.return_value.chromium.launch.return_value \
            .new_context.return_value = mock_ctx

        probe_steps(self.session, [step])

        mock_inject.assert_called_once_with(mock_ctx, storage)


class ProbeRecordingDrainTest(TestCase):
    """录制中形态：泵循环排干 probe 队列（worker 线程内执行，逐 probe 容错）。"""

    def setUp(self):
        self.svc = RecordSessionService()

    def test_drain_executes_and_sets_event(self):
        page = MagicMock(name='page')
        page.url = 'http://x.com/'
        page.locator.return_value.count.return_value = 2
        with self.svc._lock:
            self.svc._browsers[1] = {'page': page}
            queue = self.svc._probe_queues.setdefault(1, [])
        probe = {'spec': {'method': 'css selector', 'value': '#a', 'elem_index': 0,
                          'frame_chain': []},
                 'event': threading.Event(), 'result': None}
        queue.append(probe)

        self.svc._drain_probe_queue(1)
        self.assertTrue(probe['event'].is_set())
        self.assertEqual(probe['result']['hit_count'], 2)
        page.locator.assert_called_once_with('#a')  # 原始 locator（未 nth），BR-5

    def test_drain_per_probe_fault_tolerant(self):
        page = MagicMock(name='page')
        page.url = 'http://x.com/'
        page.locator.side_effect = [Exception('bad locator'), MagicMock(count=lambda: 1)]
        # 第二个 probe 的 locator 调用返回带 count 的 mock
        loc = MagicMock()
        loc.count.return_value = 1
        page.locator.side_effect = [Exception('bad'), loc]
        with self.svc._lock:
            self.svc._browsers[2] = {'page': page}
            queue = self.svc._probe_queues.setdefault(2, [])
        p1 = {'spec': {'method': 'css selector', 'value': '#bad', 'elem_index': 0,
                       'frame_chain': []},
              'event': threading.Event(), 'result': None}
        p2 = {'spec': {'method': 'css selector', 'value': '#ok', 'elem_index': 0,
                       'frame_chain': []},
              'event': threading.Event(), 'result': None}
        queue.extend([p1, p2])

        self.svc._drain_probe_queue(2)
        self.assertIsInstance(p1['result'], Exception)   # 单个失败不拖垮其它
        self.assertEqual(p2['result']['hit_count'], 1)
        self.assertTrue(p1['event'].is_set() and p2['event'].is_set())

    def test_probe_in_recording_no_browser_raises(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.svc.probe_in_recording(999, {'method': 'css selector', 'value': '#a',
                                              'elem_index': 0, 'frame_chain': []})
        self.assertIn('录制浏览器已关闭', str(ctx.exception))

    def test_probe_target_page_follows_last_tab(self):
        main = MagicMock(name='main')
        tab2 = MagicMock(name='tab2')
        with self.svc._lock:
            self.svc._tab_state[3] = {'pages': {main: 'tab_1', tab2: 'tab_2'},
                                      'next_tab': 3, 'last_tab': 'tab_2'}
        self.assertIs(self.svc._probe_target_page(3, main), tab2)  # 跟随用户实时 tab
        self.assertIs(self.svc._probe_target_page(999, main), main)  # 无状态回主 page
