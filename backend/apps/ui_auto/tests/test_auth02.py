import uuid
"""登录态三通道消费与失效刷新测试（US-AUTH-02）。

覆盖：解析矩阵（用例覆盖/环境默认/无/跨环境/尾斜杠归一）；注入实现
（add_cookies + origin localStorage init script）；登录页判定启发式；
录制 auth_status 失效标记（mock 浏览器）；B1 端点校验；执行队列
--auth-profile-id 透传；refresh 重放/手工回落；B8 Token 红线；
SET_NULL 覆盖解除；执行器注入与失效收口（mock client+browser）。
"""
import hashlib
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import ApiToken, Project
from apps.ui_auto.models import AuthProfile, RecordSession, TestCase as UiTestCase
from apps.ui_auto.serializers import TestCaseSerializer
from apps.ui_auto.services.auth_resolve import resolve_auth_profile, resolve_session_auth_profile

def _op() -> str:
    """#128 D1 批二：每个创建/重录请求携带唯一 operation_id（D-3 无 id 400）。"""
    return str(uuid.uuid4())



def make_fixtures(tc):
    tc.user = User.objects.create_user(username='testuser', password='12345')
    tc.project = Project.objects.create(
        name='P', owner=tc.user, environments=['http://x.com'])
    tc.profile_default = AuthProfile.objects.create(
        project=tc.project, host='http://x.com/', name='admin', is_default=True,
        storage_state={'cookies': [{'name': 'sid', 'value': 'v'}],
                       'origins': [{'origin': 'http://x.com',
                                    'localStorage': [{'name': 'token', 'value': 'T'}]}]},
        last_refreshed_at=timezone.now())
    tc.profile_other = AuthProfile.objects.create(
        project=tc.project, host='http://y.com', name='other', is_default=False,
        storage_state={'cookies': []}, last_refreshed_at=timezone.now())
    tc.case = UiTestCase.objects.create(project=tc.project, name='C', created_by=tc.user)


class ResolveMatrixTest(TestCase):
    def setUp(self):
        make_fixtures(self)

    def test_env_default_match_with_trailing_slash(self):
        p = resolve_auth_profile(case=self.case, host='http://x.com/')
        self.assertEqual(p.id, self.profile_default.id)  # 尾斜杠归一命中

    def test_case_override_wins(self):
        self.case.auth_profile = self.profile_other
        self.case.save(update_fields=['auth_profile'])
        p = resolve_auth_profile(case=self.case, host='http://y.com')
        self.assertEqual(p.id, self.profile_other.id)

    def test_override_host_mismatch_falls_to_default(self):
        self.case.auth_profile = self.profile_other
        self.case.save(update_fields=['auth_profile'])
        p = resolve_auth_profile(case=self.case, host='http://x.com')
        self.assertEqual(p.id, self.profile_default.id)  # 覆盖跨环境 → 回落环境默认

    def test_no_default_no_match_returns_none(self):
        self.profile_default.host = 'http://z.com'
        self.profile_default.save(update_fields=['host'])
        self.assertIsNone(resolve_auth_profile(case=self.case, host='http://x.com'))

    def test_cross_env_default_not_injected(self):
        self.assertIsNone(resolve_auth_profile(case=self.case, host='http://other.com'))

    def test_unmarked_not_default(self):
        self.profile_default.is_default = False
        self.profile_default.save(update_fields=['is_default'])
        self.assertIsNone(resolve_auth_profile(case=self.case, host='http://x.com'))

    def test_anonymous_blocks_suite_and_environment_default(self):
        self.case.auth_mode = 'anonymous'
        self.assertIsNone(resolve_auth_profile(
            case=self.case, host='http://x.com', suite_profile=self.profile_other))

    def test_profile_with_deleted_profile_falls_back_to_inherit(self):
        self.case.auth_mode = 'profile'
        self.case.auth_profile = None
        self.assertEqual(
            resolve_auth_profile(case=self.case, host='http://x.com'), self.profile_default)

    def test_session_anonymous_blocks_bound_case_and_environment_default(self):
        self.case.auth_mode = 'inherit'
        session = RecordSession.objects.create(
            project=self.project, name='匿名登录', host='http://x.com', status='stopped',
            created_by=self.user, bound_case=self.case, auth_mode='anonymous')
        self.assertIsNone(resolve_session_auth_profile(session))


class AuthModeSerializerTest(TestCase):
    def setUp(self):
        make_fixtures(self)

    def test_anonymous_rejects_non_empty_profile(self):
        serializer = TestCaseSerializer(
            self.case, data={'auth_mode': 'anonymous', 'auth_profile': self.profile_default.id},
            partial=True)
        self.assertFalse(serializer.is_valid())
        self.assertIn('auth_profile', serializer.errors)

    def test_legacy_profile_patch_derives_mode(self):
        serializer = TestCaseSerializer(
            self.case, data={'auth_profile': self.profile_default.id}, partial=True)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data['auth_mode'], 'profile')

    def test_profile_with_deleted_profile_allows_unrelated_partial_update(self):
        self.case.auth_mode = 'profile'
        self.case.auth_profile = None
        serializer = TestCaseSerializer(self.case, data={'name': ' renamed '}, partial=True)
        self.assertTrue(serializer.is_valid(), serializer.errors)


class InjectImplementationTest(TestCase):
    """_inject_storage_state 内容断言。"""

    def test_cookies_and_origin_init_scripts(self):
        from client_runtime.public.tools import _inject_storage_state
        context = MagicMock(name='context')
        _inject_storage_state(context, {
            'cookies': [{'name': 'sid', 'value': 'v'}],
            'origins': [
                {'origin': 'http://x.com', 'localStorage': [{'name': 'token', 'value': 'T'}]},
                {'origin': 'http://y.com', 'localStorage': []},  # 空 items 跳过
            ],
        })
        context.add_cookies.assert_called_once_with([{'name': 'sid', 'value': 'v'}])
        # 仅 1 条 origin init script（空 items 的不注册）
        self.assertEqual(context.add_init_script.call_count, 1)
        script = context.add_init_script.call_args[0][0]
        self.assertIn('http://x.com', script)
        self.assertIn('localStorage.setItem', script)
        self.assertIn('token', script)

    def test_empty_state_noop(self):
        from client_runtime.public.tools import _inject_storage_state
        context = MagicMock(name='context')
        _inject_storage_state(context, {})
        context.add_cookies.assert_not_called()
        context.add_init_script.assert_not_called()


class LoginPageHeuristicTest(TestCase):
    def test_redirect_plus_keyword(self):
        from client_runtime.public.tools import _looks_like_login_page
        page = MagicMock()
        page.url = 'http://x.com/login'
        self.assertTrue(_looks_like_login_page(page))

    def test_redirect_plus_password_box(self):
        from client_runtime.public.tools import _looks_like_login_page
        page = MagicMock()
        page.url = 'http://x.com/welcome'  # 无关键词
        page.locator.return_value.count.return_value = 1
        self.assertTrue(_looks_like_login_page(page))

    def test_same_url_login_feature_true(self):
        from client_runtime.public.tools import _looks_like_login_page
        # issue #29：不再要求 URL 相对初始跳转——起始即 /login 也命中特征（候选）。
        # 「显式导航登录页不误判」的保护上移到 _wait_login_redirect 稳定窗口（见下）
        page = MagicMock()
        page.url = 'http://x.com/login'
        self.assertTrue(_looks_like_login_page(page))

    def test_keyword_only_in_path_not_domain(self):
        from client_runtime.public.tools import _looks_like_login_page
        page = MagicMock()
        page.url = 'http://auth.x.com/dashboard'  # 关键词在域名而非路径 → 不命中
        page.locator.return_value.count.return_value = 0
        self.assertFalse(_looks_like_login_page(page))

    def test_redirect_no_feature_false(self):
        from client_runtime.public.tools import _looks_like_login_page
        page = MagicMock()
        page.url = 'http://x.com/dashboard'
        page.locator.return_value.count.return_value = 0
        self.assertFalse(_looks_like_login_page(page))

    def test_segment_substring_no_false_positive(self):
        """审核 P3：路径段精确匹配——/author/admin、/sso-success 业务路径不误命中"""
        from client_runtime.public.tools import _looks_like_login_page
        for url in ('http://x.com/author/admin', 'http://x.com/sso-success',
                    'http://x.com/authentication-center'):
            page = MagicMock()
            page.url = url
            page.locator.return_value.count.return_value = 0
            self.assertFalse(_looks_like_login_page(page), f'{url} 不应误判为登录页')

    def test_segment_exact_match_hits(self):
        """路径段等值/去扩展名命中：/login、/auth/login、/login.html 都命中"""
        from client_runtime.public.tools import _looks_like_login_page
        for url in ('http://x.com/login', 'http://x.com/auth/login', 'http://x.com/login.html'):
            page = MagicMock()
            page.url = url
            page.locator.return_value.count.return_value = 0
            self.assertTrue(_looks_like_login_page(page), f'{url} 应命中登录页')


class WaitLoginRedirectTest(TestCase):
    """SPA 路由守卫重定向晚于 networkidle 的轮询判定（人工验收实测单次检查漏判）。"""

    def _page(self, urls):
        from unittest.mock import PropertyMock
        page = MagicMock()
        it = iter(urls)
        type(page).url = PropertyMock(side_effect=lambda: next(it, urls[-1]))
        page.locator.return_value.count.return_value = 0
        return page

    def test_delayed_redirect_detected(self):
        from client_runtime.public.tools import _wait_login_redirect
        # 前两次访问仍停留初始地址，第三次跳到 /login（守卫晚到）
        page = self._page(['http://x.com/', 'http://x.com/', 'http://x.com/login'])
        self.assertTrue(_wait_login_redirect(page, 'http://x.com/', timeout_ms=6000, interval_ms=1))

    def test_redirect_to_normal_page_early_false(self):
        from client_runtime.public.tools import _wait_login_redirect
        page = self._page(['http://x.com/portal'])  # 跳正常页 → 提前判有效，不挂满超时
        self.assertFalse(_wait_login_redirect(page, 'http://x.com/', timeout_ms=60000, interval_ms=1))

    def test_stays_initial_timeout_false(self):
        from client_runtime.public.tools import _wait_login_redirect
        page = self._page(['http://x.com/'])  # 始终停留初始地址 → 超时判无法确定，偏正常
        self.assertFalse(_wait_login_redirect(page, 'http://x.com/', timeout_ms=50, interval_ms=1))


class WaitLoginRedirectBlindSpotTest(TestCase):
    """issue #29 盲区修复：去掉 URL 必须跳转的前置条件 + 稳定命中窗口防误报。"""

    def _page(self, urls, password_count=0):
        from unittest.mock import PropertyMock
        page = MagicMock()
        it = iter(urls)
        type(page).url = PropertyMock(side_effect=lambda: next(it, urls[-1]))
        page.locator.return_value.count.return_value = password_count
        return page

    def test_initial_url_is_login_stays_invalid(self):
        from client_runtime.public.tools import _wait_login_redirect
        # ① 录制起始 URL 即 /login，注入失效凭证后被钉在登录页（URL 始终不变）
        page = self._page(['http://x.com/login'])
        self.assertTrue(_wait_login_redirect(page, 'http://x.com/login',
                                             timeout_ms=6000, interval_ms=1))

    def test_spa_inplace_login_dom_hit_invalid(self):
        from client_runtime.public.tools import _wait_login_redirect
        # ② SPA 原地渲染登录页：URL 不变（仍 /dashboard），DOM 出现密码框
        page = self._page(['http://x.com/dashboard'], password_count=1)
        self.assertTrue(_wait_login_redirect(page, 'http://x.com/dashboard',
                                             timeout_ms=6000, interval_ms=1))

    def test_valid_token_transit_login_no_false_positive(self):
        from client_runtime.public.tools import _wait_login_redirect
        # ③ 有效登录态直达 /login 后由站点正常跳走：仅瞬时命中一次，
        # 连续命中凑不满 → 不翻转（防误报；每轮循环读 url 两次，序列按此排）
        page = self._page(['http://x.com/login', 'http://x.com/login',
                           'http://x.com/portal'])
        self.assertFalse(_wait_login_redirect(page, 'http://x.com/login',
                                              timeout_ms=6000, interval_ms=1))

    def test_normal_business_page_no_false_positive(self):
        from client_runtime.public.tools import _wait_login_redirect
        # ③b 正常登录后落业务页：无关键词无密码框 → 提前判有效
        page = self._page(['http://x.com/portal'])
        self.assertFalse(_wait_login_redirect(page, 'http://x.com/',
                                              timeout_ms=60000, interval_ms=1))


class RecordingAuthStatusTest(TransactionTestCase):
    """录制 auth_status（worker 线程跨线程读写 SQLite，TransactionTestCase 防锁表）。"""
    def setUp(self):
        make_fixtures(self)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='http://x.com/', status='recording',
            created_by=self.user, auth_profile=self.profile_default)

    @patch('apps.ui_auto.services.recorder_service.sync_playwright')
    def test_invalid_login_state_marks_auth_status(self, mock_pw):
        from apps.ui_auto.services.recorder_service import RecordSessionService
        # mock 浏览器：goto 后 URL 被踢回登录页
        page = MagicMock(name='page')
        page.url = 'http://x.com/login'
        context = MagicMock(name='context')
        context.new_page.return_value = page
        context.on = MagicMock()
        context.expose_binding = MagicMock()
        context.expose_function = MagicMock()
        browser = MagicMock(name='browser')
        browser.new_context.return_value = context
        pw = MagicMock()
        pw.chromium.launch.return_value = browser
        cm = MagicMock()
        cm.start.return_value = pw
        mock_pw.return_value = cm

        svc = RecordSessionService()
        ok = svc.start_session(self.session.id)
        self.assertTrue(ok)
        self.session.refresh_from_db()
        self.assertEqual(self.session.auth_status, 'invalid')
        svc.stop_session(self.session.id)


class SessionCreateAuthProfileTest(TestCase):
    def setUp(self):
        make_fixtures(self)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f'/api/v1/ui/projects/{self.project.id}/record-sessions/'

    @patch('apps.ui_auto.services.recorder_service.RecordSessionService.start_session',
           return_value=True)
    def test_create_with_auth_profile(self, _):
        res = self.client.post(self.url, {'operation_id': _op(),
            'name': 'S1', 'host': 'http://x.com/', 'auth_profile': self.profile_default.id,
        }, format='json')
        self.assertEqual(res.status_code, 201)
        sid = res.json()['data']['id']
        session = RecordSession.objects.get(id=sid)
        self.assertEqual(session.auth_profile_id, self.profile_default.id)
        self.assertEqual(session.auth_mode, 'profile')

    def test_host_mismatch_400(self):
        res = self.client.post(self.url, {'operation_id': _op(),
            'name': 'S2', 'host': 'http://x.com/', 'auth_profile': self.profile_other.id,
        }, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('不匹配', res.json()['message'])

    def test_other_project_profile_400(self):
        other_project = Project.objects.create(name='P2', owner=self.user)
        p2 = AuthProfile.objects.create(
            project=other_project, host='http://x.com', name='x', is_default=False,
            storage_state={}, last_refreshed_at=timezone.now())
        res = self.client.post(self.url, {'operation_id': _op(),
            'name': 'S3', 'host': 'http://x.com', 'auth_profile': p2.id,
        }, format='json')
        self.assertEqual(res.status_code, 400)

    @patch('apps.ui_auto.services.recorder_service.RecordSessionService.start_session',
           return_value=True)
    def test_no_auth_profile_unchanged(self, _):
        res = self.client.post(self.url, {'operation_id': _op(), 'name': 'S4', 'host': 'http://x.com'}, format='json')
        self.assertEqual(res.status_code, 201)
        sid = res.json()['data']['id']
        session = RecordSession.objects.get(id=sid)
        self.assertIsNone(session.auth_profile_id)
        self.assertEqual(session.auth_mode, 'anonymous')

    @patch('apps.ui_auto.services.recorder_service.RecordSessionService.start_session',
           return_value=True)
    def test_rerecord_clones_unbound_anonymous_session(self, _):
        source = RecordSession.objects.create(
            project=self.project, name='匿名会话', host='http://x.com', status='stopped',
            created_by=self.user, auth_mode='anonymous')
        res = self.client.post(
            f'/api/v1/ui/record-sessions/{source.id}/rerecord/',
            {'operation_id': _op()}, format='json')
        self.assertEqual(res.status_code, 201)
        cloned = RecordSession.objects.get(id=res.json()['data']['id'])
        self.assertIsNone(cloned.bound_case)
        self.assertEqual(cloned.auth_mode, 'anonymous')
        self.assertEqual(cloned.host, source.host)
        source.refresh_from_db()
        self.assertEqual(source.status, 'stopped')


class ExecutionQueueAuthTest(TestCase):
    def setUp(self):
        make_fixtures(self)
        self.case.script_name = 'cases/x.py'
        self.case.save(update_fields=['script_name'])
        from apps.ui_auto.models import TestReport
        self.report = TestReport.objects.create(
            project=self.project, case=self.case, host='http://x.com/', status='queued',
            html_path='')

    @patch('apps.ui_auto.services.execution_queue.subprocess.Popen')
    def test_cmd_carries_auth_profile_id_when_resolved(self, mock_popen):
        from apps.ui_auto.services.execution_queue import ExecutionQueue
        mock_popen.return_value.poll.return_value = None
        mock_popen.return_value.pid = 12345
        svc = ExecutionQueue()
        svc._execute_task({'run_id': self.report.id, 'case_id': self.case.id, 'host': 'http://x.com/'})
        cmd = mock_popen.call_args[0][0]
        self.assertIn('--auth-profile-id', cmd)
        idx = cmd.index('--auth-profile-id')
        self.assertEqual(cmd[idx + 1], str(self.profile_default.id))

    @patch('apps.ui_auto.services.execution_queue.subprocess.Popen')
    def test_cmd_no_auth_flag_when_unresolved(self, mock_popen):
        from apps.ui_auto.services.execution_queue import ExecutionQueue
        mock_popen.return_value.poll.return_value = None
        mock_popen.return_value.pid = 12345
        self.profile_default.is_default = False
        self.profile_default.save(update_fields=['is_default'])
        svc = ExecutionQueue()
        svc._execute_task({'run_id': self.report.id, 'case_id': self.case.id, 'host': 'http://x.com/'})
        cmd = mock_popen.call_args[0][0]
        self.assertNotIn('--auth-profile-id', cmd)

    @patch('apps.ui_auto.services.execution_queue.subprocess.Popen')
    def test_anonymous_never_carries_auth_profile_id(self, mock_popen):
        from apps.ui_auto.services.execution_queue import ExecutionQueue
        mock_popen.return_value.poll.return_value = None
        mock_popen.return_value.pid = 12345
        self.case.auth_mode = 'anonymous'
        self.case.save(update_fields=['auth_mode'])
        svc = ExecutionQueue()
        svc._execute_task({'run_id': self.report.id, 'case_id': self.case.id, 'host': 'http://x.com/'})
        self.assertNotIn('--auth-profile-id', mock_popen.call_args[0][0])


class RefreshEndpointTest(TestCase):
    def setUp(self):
        make_fixtures(self)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='http://x.com/', status='stopped',
            created_by=self.user)
        self.profile_default.source_session = self.session
        self.profile_default.save(update_fields=['source_session'])

    @patch('apps.ui_auto.auth_views.auth_service.start_extraction', return_value=9)
    def test_refresh_replay_with_source(self, mock_start):
        res = self.client.post(
            f'/api/v1/ui/auth-profiles/{self.profile_default.id}/refresh/', {}, format='json')
        self.assertEqual(res.status_code, 200)
        d = res.json()['data']
        self.assertEqual(d['mode'], 'replay')
        self.assertEqual(d['extraction_id'], 9)
        mock_start.assert_called_once()
        args, _ = mock_start.call_args
        self.assertEqual(args[0].id, self.session.id)
        self.assertEqual(args[1], 'admin')

    def test_refresh_manual_fallback_without_source(self):
        p = self.profile_other
        res = self.client.post(f'/api/v1/ui/auth-profiles/{p.id}/refresh/', {'operation_id': _op(), }, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['data']['mode'], 'manual')


class StorageStateClientApiTest(TestCase):
    def setUp(self):
        make_fixtures(self)
        self.raw_token = 'test-token-auth02'
        ApiToken.objects.create(
            token_hash=hashlib.sha256(self.raw_token.encode()).hexdigest(),
            project=self.project, subsystem='ui', is_active=True,
            expired_at=timezone.now() + timezone.timedelta(days=90))
        self.url = f'/api/v1/ui/client/auth-profiles/{self.profile_default.id}/storage-state/'

    def test_no_token_401(self):
        res = APIClient().get(self.url)
        self.assertEqual(res.status_code, 401)

    def test_valid_token_returns_storage_state(self):
        c = APIClient()
        c.defaults['HTTP_X_CLIENT_TOKEN'] = self.raw_token
        res = c.get(self.url)
        self.assertEqual(res.status_code, 200)
        ss = res.json()['data']['storage_state']
        self.assertEqual(ss['cookies'][0]['name'], 'sid')

    def test_cross_project_403(self):
        other_project = Project.objects.create(name='P3', owner=self.user)
        ApiToken.objects.create(
            token_hash=hashlib.sha256(b'other-token').hexdigest(),
            project=other_project, subsystem='ui', is_active=True,
            expired_at=timezone.now() + timezone.timedelta(days=90))
        c = APIClient()
        c.defaults['HTTP_X_CLIENT_TOKEN'] = 'other-token'
        res = c.get(self.url)
        self.assertEqual(res.status_code, 403)


class SetNullSemanticsTest(TestCase):
    def setUp(self):
        make_fixtures(self)
        self.case.auth_profile = self.profile_default
        self.case.save(update_fields=['auth_profile'])

    def test_delete_profile_releases_override(self):
        pid = self.profile_default.id
        self.profile_default.delete()
        self.case.refresh_from_db()
        self.assertIsNone(self.case.auth_profile_id)


class ExecutorAuthFlowTest(TestCase):
    """执行器注入与失效收口（mock client + mock browser 全流程）。"""

    def setUp(self):
        # execute_platform_case 的「包模式」import 需要 client_runtime 在 sys.path（public 顶层包）
        import sys
        from django.conf import settings
        cr = str(settings.BASE_DIR / 'client_runtime')
        if cr not in sys.path:
            sys.path.insert(0, cr)

    def _run_executor(self, *, storage_state, page_url_after_goto):
        import tempfile
        from unittest.mock import patch as mpatch
        script = tempfile.NamedTemporaryFile('w', suffix='.py', delete=False)
        script.write('def run(page, client=None, run_id=None, case_id=None):\n    return True\n')
        script.close()

        client = MagicMock(name='client')
        client.get_auth_storage_state.return_value = storage_state
        client.get_case_secrets.return_value = {}

        page = MagicMock(name='page')
        page.url = page_url_after_goto
        page.locator.return_value.count.return_value = 0  # 无密码框（防 MagicMock 比较式误判）
        context = MagicMock(name='context')
        context.new_page.return_value = page
        browser = MagicMock(name='browser')
        browser.new_context.return_value = context
        pw = MagicMock(name='playwright')
        pw.chromium.launch.return_value = browser
        cm = MagicMock(name='sync_playwright_cm')
        cm.start.return_value = pw
        cm.__enter__.return_value = pw   # execute_platform_case 用 with sync_playwright() as p:
        cm.__exit__.return_value = None

        from public.html_runner import HTMLReportGenerator
        report_dir = tempfile.mkdtemp()

        from client_runtime.public import tools as tools_mod
        cfg = {'script': script.name, 'host': 'http://x.com/', 'run_id': None,
               'retry': 1, 'auth_profile_id': 7, 'screenshot_mode': 'off'}
        # 真实 reporter（写 tempdir 真实文件，避免 MagicMock 的 finalize/read_text 面）；
        # 类补丁只为把构造函数的 report_dir 换到 tempdir
        real_cls = HTMLReportGenerator
        with mpatch.object(tools_mod, 'sync_playwright', return_value=cm), \
             mpatch('public.html_runner.HTMLReportGenerator',
                    side_effect=lambda **kw: real_cls(report_dir=report_dir, run_id=None)):
            result = tools_mod.execute_platform_case(cfg, client)
        # 汇总报告产物文本（HTML/steps 文件）供断言
        texts = []
        from pathlib import Path
        for f in Path(report_dir).rglob('*'):
            if f.is_file():
                try:
                    texts.append(f.read_text(encoding='utf-8', errors='ignore'))
                except OSError:
                    pass
        return result, '\n'.join(texts), context, page

    def test_injection_and_success_passthrough(self):
        (result, report_text, context, page) = self._run_executor(
            storage_state={'cookies': [{'name': 'sid'}],
                           'origins': [{'origin': 'http://x.com',
                                        'localStorage': [{'name': 't', 'value': '1'}]}]},
            page_url_after_goto='http://x.com/portal')
        # cookies 注入 + origin init script 注册
        context.add_cookies.assert_called_once_with([{'name': 'sid'}])
        self.assertEqual(context.add_init_script.call_count, 2)  # drag 标记 1 + origin 1
        self.assertEqual(result['failed'], 0)

    def test_invalid_auth_fails_with_marker(self):
        (result, report_text, context, page) = self._run_executor(
            storage_state={'cookies': [{'name': 'sid'}], 'origins': []},
            page_url_after_goto='http://x.com/login')
        self.assertEqual(result['failed'], 1)
        self.assertIn('登录态失效', report_text)

    def test_injection_and_success_passthrough(self):
        (result, report_text, context, page) = self._run_executor(
            storage_state={'cookies': [{'name': 'sid'}],
                           'origins': [{'origin': 'http://x.com',
                                        'localStorage': [{'name': 't', 'value': '1'}]}]},
            page_url_after_goto='http://x.com/portal')
        # cookies 注入 + origin init script 注册
        context.add_cookies.assert_called_once_with([{'name': 'sid'}])
        self.assertEqual(context.add_init_script.call_count, 2)  # drag 标记 1 + origin 1
        self.assertEqual(result['failed'], 0)

    def test_invalid_auth_fails_with_marker(self):
        (result, report_text, context, page) = self._run_executor(
            storage_state={'cookies': [{'name': 'sid'}], 'origins': []},
            page_url_after_goto='http://x.com/login')
        self.assertEqual(result['failed'], 1)
        self.assertIn('登录态失效', report_text)
