import uuid
"""US-ENV-02 viewport 分辨率配置化测试（录制侧+服务侧）。

覆盖：字段迁移默认值（NULL）；会话创建 viewport 持久化/序列化透出/缺省 None/
非法值 400（0/负数/超上限/非数字/缺键，提示含合法范围）/'WxH' 字符串兼容；
effective_viewport 回退/覆盖；录制 worker new_context 走会话有效 viewport；
保存用例透传 / 试跑临时用例随行（defaults + 更新分支）/ 重录继承用例值；
debug/体检/重新拾取/登录态重放提取 new_context viewport 按会话（捕获通道无会话回退默认）。
"""
import time
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import RecordSession, RecordStep, TestCase as UiTestCase
from apps.ui_auto.services.recorder_service import (
    DEFAULT_RECORD_VIEWPORT, RecordSessionService, effective_viewport,
)


def _op() -> str:
    """#128 D1 批二：每个创建/重录请求携带唯一 operation_id（D-3 无 id 400）。"""
    return str(uuid.uuid4())

VIEWPORT_A = {'width': 1440, 'height': 900}  # 合法自定义值（区别于双侧默认）


def _mock_playwright():
    """组装 sync_playwright().start() → chromium.launch → new_context → new_page 的 mock 链。"""
    page = MagicMock(name='page')
    page.url = 'http://x.com/'
    page.is_closed.return_value = False
    context = MagicMock(name='context')
    context.new_page.return_value = page
    context.storage_state.return_value = {'cookies': [], 'origins': []}
    browser = MagicMock(name='browser')
    browser.new_context.return_value = context
    pw = MagicMock(name='playwright')
    pw.chromium.launch.return_value = browser
    cm = MagicMock(name='sync_playwright_cm')
    cm.start.return_value = pw
    return page, context, browser, cm


def make_fixtures(tc):
    tc.user = User.objects.create_user(username='testuser', password='12345')
    tc.project = Project.objects.create(
        name='P', owner=tc.user, environments=['https://e.com'])


class Env02ModelTest(TestCase):
    """字段迁移默认值：两侧 NULL（录制端回退 1280x720 / 执行端回退 1920x1080）。"""

    def setUp(self):
        make_fixtures(self)

    def test_session_viewport_default_none(self):
        s = RecordSession.objects.create(project=self.project, name='S', created_by=self.user)
        self.assertIsNone(s.viewport)

    def test_case_viewport_default_none(self):
        c = UiTestCase.objects.create(project=self.project, name='C', created_by=self.user)
        self.assertIsNone(c.viewport)  # NULL=执行端回退 1920x1080（存量零回归）


class Env02SessionCreateTest(TestCase):
    """会话创建 API：viewport 持久化 + 序列化透出；缺省 None；非法值 400 含范围提示。"""

    def setUp(self):
        make_fixtures(self)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.url = f'/api/v1/ui/projects/{self.project.id}/record-sessions/'

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_with_viewport_dict(self, mock_start):
        mock_start.return_value = True
        response = self.client.post(self.url, {'operation_id': _op(),
            'name': 'S', 'host': 'https://e.com', 'viewport': VIEWPORT_A,
        }, format='json')
        self.assertEqual(response.status_code, 201)
        session = RecordSession.objects.get(id=response.data['data']['id'])
        self.assertEqual(session.viewport, VIEWPORT_A)              # 持久化
        self.assertEqual(response.data['data']['viewport'], VIEWPORT_A)  # 序列化透出

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_with_viewport_wxh_string(self, mock_start):
        """'WxH' 字符串兼容解析（含空白/x 大小写）。"""
        mock_start.return_value = True
        response = self.client.post(self.url, {'operation_id': _op(),
            'name': 'S', 'host': 'https://e.com', 'viewport': ' 1440x900 ',
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['data']['viewport'], VIEWPORT_A)

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_without_viewport_is_none(self, mock_start):
        mock_start.return_value = True
        response = self.client.post(self.url, {'operation_id': _op(), 'name': 'S', 'host': 'https://e.com'}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(RecordSession.objects.get(id=response.data['data']['id']).viewport)
        self.assertIsNone(response.data['data']['viewport'])

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_invalid_viewport_400(self, mock_start):
        """非法值族：0 / 负数 / 超上限 / 非数字 / 缺键 / 布尔 → 400，提示含合法范围。"""
        mock_start.return_value = True
        bad_payloads = [
            {'width': 0, 'height': 720},          # 0（低于下限）
            {'width': -100, 'height': 720},       # 负数
            {'width': 4000, 'height': 720},       # 宽超上限 3840
            {'width': 1280, 'height': 4000},      # 高超上限 2160
            {'width': 'abc', 'height': 720},      # 非数字
            {'width': 1280.5, 'height': 720},     # 非整数
            {'width': True, 'height': 720},       # 布尔（int 子类但语义非法）
            {'width': 1280},                      # 缺键
            '1280*720',                           # 字符串形态非法
        ]
        for bad in bad_payloads:
            with self.subTest(viewport=bad):
                response = self.client.post(self.url, {'operation_id': _op(),
                    'name': 'S', 'host': 'https://e.com', 'viewport': bad,
                }, format='json')
                self.assertEqual(response.status_code, 400)
                self.assertIn('320', response.data['message'])   # 提示含合法范围
                self.assertIn('3840', response.data['message'])
                self.assertIn('2160', response.data['message'])
        self.assertFalse(RecordSession.objects.exists())  # 全部未落库
        mock_start.assert_not_called()


class Env02EffectiveViewportTest(TestCase):
    """effective_viewport 直测：NULL/无会话回退录制端默认 1280x720；会话配置覆盖。"""

    def setUp(self):
        make_fixtures(self)

    def test_none_session_falls_back_default(self):
        self.assertEqual(effective_viewport(None), {'width': 1280, 'height': 720})

    def test_session_null_falls_back_default(self):
        s = RecordSession.objects.create(project=self.project, name='S', created_by=self.user)
        self.assertEqual(effective_viewport(s), {'width': 1280, 'height': 720})

    def test_session_viewport_overrides(self):
        s = RecordSession.objects.create(project=self.project, name='S', created_by=self.user,
                                         viewport=VIEWPORT_A)
        self.assertEqual(effective_viewport(s), VIEWPORT_A)

    def test_returns_copy_not_stored_reference(self):
        s = RecordSession.objects.create(project=self.project, name='S', created_by=self.user,
                                         viewport=VIEWPORT_A)
        vp = effective_viewport(s)
        self.assertIsNot(vp, s.viewport)
        vp['width'] = 1
        s.refresh_from_db()
        self.assertEqual(s.viewport, VIEWPORT_A)  # 串改返回值不污染库存值


@patch('apps.ui_auto.services.recorder_service.sync_playwright')
class Env02RecorderWorkerTest(TestCase):
    """录制 worker new_context 走会话有效 viewport（start_session 定型传入）。"""

    def setUp(self):
        make_fixtures(self)
        self.service = RecordSessionService()

    def test_worker_uses_session_viewport(self, mock_sync_playwright):
        _, _, mock_browser, cm = _mock_playwright()
        mock_sync_playwright.return_value = cm
        session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com', status='recording',
            created_by=self.user, viewport=VIEWPORT_A)
        self.assertTrue(self.service.start_session(session.id))
        self.assertEqual(mock_browser.new_context.call_args.kwargs['viewport'], VIEWPORT_A)
        self.service.stop_session(session.id)

    def test_worker_falls_back_default(self, mock_sync_playwright):
        _, _, mock_browser, cm = _mock_playwright()
        mock_sync_playwright.return_value = cm
        session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com', status='recording',
            created_by=self.user)
        self.assertTrue(self.service.start_session(session.id))
        self.assertEqual(mock_browser.new_context.call_args.kwargs['viewport'],
                         dict(DEFAULT_RECORD_VIEWPORT))  # NULL → 1280x720
        self.service.stop_session(session.id)


class Env02SaveAsCaseTest(TestCase):
    """保存为用例透传 viewport（与 retry_counts/screenshot_all 同族）。"""

    def setUp(self):
        make_fixtures(self)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com', status='stopped',
            created_by=self.user, viewport=VIEWPORT_A)
        RecordStep.objects.create(session=self.session, seq=1, action='open',
                                  value='https://e.com')

    def test_save_as_case_passthrough_viewport(self):
        response = self.client.post(
            f'/api/v1/ui/record-sessions/{self.session.id}/save-as-case/',
            {'name': '登录流程'}, format='json')
        self.assertEqual(response.status_code, 200)
        case = UiTestCase.objects.get(id=response.data['data']['case_id'])
        self.assertEqual(case.viewport, VIEWPORT_A)

    def test_save_as_case_null_passthrough(self):
        self.session.viewport = None
        self.session.save(update_fields=['viewport'])
        response = self.client.post(
            f'/api/v1/ui/record-sessions/{self.session.id}/save-as-case/',
            {'name': '空视口流程'}, format='json')
        self.assertEqual(response.status_code, 200)
        case = UiTestCase.objects.get(id=response.data['data']['case_id'])
        self.assertIsNone(case.viewport)  # NULL 透传（执行端回退 1920x1080）


class Env02DryRunTest(TestCase):
    """试跑临时用例带 viewport：get_or_create defaults + 更新分支 update_fields 均随行。"""

    def setUp(self):
        make_fixtures(self)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com', status='stopped',
            created_by=self.user, viewport=VIEWPORT_A)
        RecordStep.objects.create(session=self.session, seq=1, action='open',
                                  value='https://e.com')
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/dry-run/'

    def _temp_case(self):
        return UiTestCase.objects.get(project_id=self.project.id,
                                      name=f'_dryrun_s{self.session.id}', is_temp=True)

    @patch('apps.ui_auto.views.executor.enqueue')
    def test_dry_run_temp_case_defaults_carry_viewport(self, mock_enqueue):
        response = self.client.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self._temp_case().viewport, VIEWPORT_A)

    @patch('apps.ui_auto.views.executor.enqueue')
    def test_dry_run_update_branch_syncs_viewport(self, mock_enqueue):
        from apps.ui_auto.models import TestReport
        response = self.client.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 202)
        # 首轮 run 置终态放行第二次试跑（409 幂等针对进行中 run）
        TestReport.objects.filter(case=self._temp_case()).update(status='success')
        # 会话 viewport 变更后再次试跑 → 更新分支随行新值
        self.session.viewport = {'width': 1024, 'height': 768}
        self.session.save(update_fields=['viewport'])
        response = self.client.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self._temp_case().viewport, {'width': 1024, 'height': 768})

    @patch('apps.ui_auto.views.executor.enqueue')
    def test_dry_run_enqueue_carries_viewport(self, mock_enqueue):
        """实测缺口回归：试跑入队必须带 case.viewport（此前 enqueue 漏参导致
        视口没到客户端——800x600 会话回放成 1920x1080）"""
        response = self.client.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 202)
        mock_enqueue.assert_called_once()
        self.assertEqual(mock_enqueue.call_args.kwargs.get('viewport'), VIEWPORT_A)

    @patch('apps.ui_auto.views.executor.enqueue')
    def test_dry_run_main_case_not_chain_generate(self, mock_enqueue):
        """#105：主用例试跑与正式执行同口径——未拿到链变量时同样报缺失，
        不允许试跑首引用即生成（否则试跑通过、正式执行失败）"""
        response = self.client.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 202)
        self.assertFalse(mock_enqueue.call_args.kwargs.get('chain_generate'))


class Env02RerecordTest(TestCase):
    """重新录制：新会话继承用例 viewport（NULL 也行——录制端回退默认）。"""

    def setUp(self):
        make_fixtures(self)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_rerecord_inherits_case_viewport(self, mock_start):
        mock_start.return_value = True
        case = UiTestCase.objects.create(project=self.project, name='C',
                                         created_by=self.user, viewport=VIEWPORT_A)
        response = self.client.post(f'/api/v1/ui/cases/{case.id}/rerecord/',
                                    {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 201)
        session = RecordSession.objects.get(id=response.data['data']['id'])
        self.assertEqual(session.viewport, VIEWPORT_A)
        self.assertEqual(response.data['data']['viewport'], VIEWPORT_A)  # 序列化透出

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_rerecord_null_case_viewport(self, mock_start):
        mock_start.return_value = True
        case = UiTestCase.objects.create(project=self.project, name='C', created_by=self.user)
        response = self.client.post(f'/api/v1/ui/cases/{case.id}/rerecord/',
                                    {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(RecordSession.objects.get(id=response.data['data']['id']).viewport)


class Env02ServiceViewportTest(TestCase):
    """服务侧浏览器 viewport 化：体检（locator_probe）/ 重新拾取（repick）按会话有效值。"""

    def setUp(self):
        make_fixtures(self)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='http://x.com/', status='stopped',
            created_by=self.user, viewport=VIEWPORT_A)

    @patch('apps.ui_auto.services.locator_probe.sync_playwright')
    def test_locator_probe_uses_session_viewport(self, mock_pw):
        from apps.ui_auto.services.locator_probe import probe_steps
        _, _, mock_browser, cm = _mock_playwright()
        mock_pw.return_value = cm
        out = probe_steps(self.session, [])  # 空步骤：只验 new_context 通道取值
        self.assertEqual(out['results'], [])
        self.assertEqual(mock_browser.new_context.call_args.kwargs['viewport'], VIEWPORT_A)

    @patch('apps.ui_auto.services.locator_probe.sync_playwright')
    def test_locator_probe_falls_back_default(self, mock_pw):
        from apps.ui_auto.services.locator_probe import probe_steps
        _, _, mock_browser, cm = _mock_playwright()
        mock_pw.return_value = cm
        self.session.viewport = None
        self.session.save(update_fields=['viewport'])
        probe_steps(self.session, [])
        self.assertEqual(mock_browser.new_context.call_args.kwargs['viewport'],
                         dict(DEFAULT_RECORD_VIEWPORT))

    def test_repick_uses_session_viewport(self):
        from apps.ui_auto.services.repick_service import RepickService
        with patch('apps.ui_auto.services.repick_service.sync_playwright') as mock_pw, \
                patch('apps.ui_auto.services.repick_service._read_picker_scripts',
                      return_value=('CHAIN_JS', 'PICKER_JS')):
            _, _, mock_browser, cm = _mock_playwright()
            mock_pw.return_value = cm
            svc = RepickService()
            step = RecordStep.objects.create(session=self.session, seq=1, action='click',
                                             method='css selector', value='#a')
            repick_id = svc.start_repick(step)
            self.assertEqual(mock_browser.new_context.call_args.kwargs['viewport'], VIEWPORT_A)
            svc.cancel_repick(repick_id)


class Env02DebugViewportTest(TransactionTestCase):
    """debug worker new_context 按会话有效 viewport（worker 线程跨线程读写 SQLite，
    TransactionTestCase 防锁表——同 test_verify03 生命周期测试口径）。"""

    def setUp(self):
        make_fixtures(self)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='http://x.com/', status='stopped',
            created_by=self.user, viewport=VIEWPORT_A)
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='http://x.com/')

    @patch('apps.ui_auto.services.debug_service.sync_playwright')
    def test_debug_worker_uses_session_viewport(self, mock_pw):
        from apps.ui_auto.services.debug_service import DebugSessionService
        _, _, mock_browser, cm = _mock_playwright()
        mock_pw.return_value = cm
        svc = DebugSessionService()
        debug_id = svc.create(self.session)
        self.assertEqual(svc.get(debug_id)['state']['status'], 'ready')
        self.assertEqual(mock_browser.new_context.call_args.kwargs['viewport'], VIEWPORT_A)
        svc.stop(debug_id)

    @patch('apps.ui_auto.services.debug_service.sync_playwright')
    def test_debug_worker_falls_back_default(self, mock_pw):
        from apps.ui_auto.services.debug_service import DebugSessionService
        _, _, mock_browser, cm = _mock_playwright()
        mock_pw.return_value = cm
        self.session.viewport = None
        self.session.save(update_fields=['viewport'])
        svc = DebugSessionService()
        debug_id = svc.create(self.session)
        self.assertEqual(mock_browser.new_context.call_args.kwargs['viewport'],
                         dict(DEFAULT_RECORD_VIEWPORT))  # BR-2：回退=录制端默认 1280x720
        svc.stop(debug_id)


class Env02AuthViewportTest(TransactionTestCase):
    """登录态通道：重放提取（含一键刷新同引擎）按来源会话 viewport；
    半自动捕获无会话上下文 → 回退录制端默认 1280x720。"""

    def setUp(self):
        make_fixtures(self)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='http://x.com/login', status='stopped',
            created_by=self.user, viewport=VIEWPORT_A)
        RecordStep.objects.create(session=self.session, seq=1, action='open',
                                  value='http://x.com/login')

    def _wait_done(self, svc, extraction_id):
        deadline = time.time() + 10
        while time.time() < deadline:
            if svc.get_extraction(extraction_id)['state']['status'] != 'running':
                return
            time.sleep(0.2)

    @patch('apps.ui_auto.services.auth_service.sync_playwright')
    def test_extraction_uses_session_viewport(self, mock_pw):
        from apps.ui_auto.services.auth_service import AuthCaptureService
        _, _, mock_browser, cm = _mock_playwright()
        mock_pw.return_value = cm
        svc = AuthCaptureService()
        eid = svc.start_extraction(self.session, 'admin', password='OneTime@123')
        self._wait_done(svc, eid)
        self.assertEqual(svc.get_extraction(eid)['state']['status'], 'success')
        self.assertEqual(mock_browser.new_context.call_args.kwargs['viewport'], VIEWPORT_A)

    @patch('apps.ui_auto.services.auth_service.sync_playwright')
    def test_extraction_none_session_falls_back(self, mock_pw):
        """刷新通道 source_session 为空的兜底（视图层已拦截，服务层防御仍回退默认）。"""
        self.assertEqual(effective_viewport(None), dict(DEFAULT_RECORD_VIEWPORT))

    @patch('apps.ui_auto.services.auth_service.sync_playwright')
    def test_capture_falls_back_record_default(self, mock_pw):
        from apps.ui_auto.services.auth_service import AuthCaptureService
        _, _, mock_browser, cm = _mock_playwright()
        mock_pw.return_value = cm
        svc = AuthCaptureService()
        cid = svc.start_capture(self.project, 'http://x.com', 'admin')
        self.assertEqual(svc.get_capture(cid)['state']['status'], 'waiting_login')
        self.assertEqual(mock_browser.new_context.call_args.kwargs['viewport'],
                         dict(DEFAULT_RECORD_VIEWPORT))
        svc.cancel_capture(cid)


class Env02ApplyAndPatchPolicyTest(TestCase):
    """US-ENV-02 审核：apply 回传 viewport + 用例 viewport 更新策略收口。"""

    def setUp(self):
        make_fixtures(self)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com', status='stopped',
            created_by=self.user, viewport=VIEWPORT_A)
        RecordStep.objects.create(session=self.session, seq=1, action='open',
                                  value='https://e.com')
        self.case = UiTestCase.objects.create(project=self.project, name='C',
                                              created_by=self.user)  # viewport NULL

    def test_apply_carries_session_viewport(self):
        """审核必修：apply 回填以新会话重新定基线——case.viewport 随会话回传"""
        from apps.ui_auto.services.script_generator import ScriptGenerator
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        url = f'/api/v1/ui/record-sessions/{self.session.id}/apply/'
        response = self.client.post(url, {'case_id': self.case.id, 'script': script},
                                    format='json')
        self.assertEqual(response.status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(self.case.viewport, VIEWPORT_A)

    def test_patch_viewport_null_case_can_set_once(self):
        """NULL 存量用例允许补设一次基线"""
        response = self.client.patch(f'/api/v1/ui/cases/{self.case.id}/',
                                     {'viewport': VIEWPORT_A}, format='json')
        self.assertEqual(response.status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(self.case.viewport, VIEWPORT_A)

    def test_patch_viewport_change_rejected(self):
        """已有值拒绝变更（防基线漂移）；同值幂等放行"""
        self.case.viewport = VIEWPORT_A
        self.case.save(update_fields=['viewport'])
        url = f'/api/v1/ui/cases/{self.case.id}/'
        response = self.client.patch(url, {'viewport': {'width': 1920, 'height': 1080}},
                                     format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('不可修改', response.data['message'])
        # 同值放行
        response = self.client.patch(url, {'viewport': dict(VIEWPORT_A)}, format='json')
        self.assertEqual(response.status_code, 200)
        # WxH 同值字符串也放行（口径归一后解析同值）
        response = self.client.patch(url, {'viewport': '1440x900'}, format='json')
        self.assertEqual(response.status_code, 200)


class Env02RerecordViewportOverrideTest(TestCase):
    """US-ENV-02 审核：重录入口收新 viewport（「变更请重录」落到实处）。"""

    def setUp(self):
        make_fixtures(self)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='C',
                                              created_by=self.user, viewport=VIEWPORT_A)
        self.url = f'/api/v1/ui/cases/{self.case.id}/rerecord/'

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_rerecord_default_inherits_case_viewport(self, mock_start):
        mock_start.return_value = True
        response = self.client.post(self.url, {'operation_id': _op(), 'host': 'https://e.com'}, format='json')
        self.assertEqual(response.status_code, 201)
        s = RecordSession.objects.get(id=response.data['data']['id'])
        self.assertEqual(s.viewport, VIEWPORT_A)

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_rerecord_override_new_viewport(self, mock_start):
        mock_start.return_value = True
        response = self.client.post(self.url, {'operation_id': _op(), 'host': 'https://e.com',
                                               'viewport': {'width': 1920, 'height': 1080}},
                                    format='json')
        self.assertEqual(response.status_code, 201)
        s = RecordSession.objects.get(id=response.data['data']['id'])
        self.assertEqual(s.viewport, {'width': 1920, 'height': 1080})

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_rerecord_invalid_viewport_400(self, mock_start):
        response = self.client.post(self.url, {'operation_id': _op(), 'host': 'https://e.com',
                                               'viewport': {'width': 100, 'height': 600}},
                                    format='json')
        self.assertEqual(response.status_code, 400)


class Env02AIConfirmViewportTest(TestCase):
    """US-ENV-02 审核：AI 转正端点收 viewport（缺省 NULL 回退）。"""

    def setUp(self):
        make_fixtures(self)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        from apps.core.ai_service.models import AIGenerationTask
        self.task = AIGenerationTask.objects.create(
            project=self.project, user=self.user, task_type='intent_to_steps',
            provider='ollama', status='success',
            input_payload={'intent': '打开页面', 'host': 'https://e.com'},
            output_json={'steps': [{'action': 'open', 'value': 'https://e.com'}],
                         'confidence': 0.9, 'notes': '', 'warnings': []})
        self.url = f'/api/v1/ui/projects/{self.project.id}/ai-step-tasks/{self.task.id}/confirm/'

    def test_confirm_accepts_viewport(self):
        response = self.client.post(self.url, {'operation_id': _op(), 'viewport': VIEWPORT_A}, format='json')
        self.assertEqual(response.status_code, 201)
        s = RecordSession.objects.get(id=response.data['data']['session_id'])
        self.assertEqual(s.viewport, VIEWPORT_A)

    def test_confirm_default_null_viewport(self):
        response = self.client.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 201)
        s = RecordSession.objects.get(id=response.data['data']['session_id'])
        self.assertIsNone(s.viewport)

    def test_confirm_invalid_viewport_400(self):
        response = self.client.post(self.url, {'operation_id': _op(), 'viewport': {'width': 10, 'height': 10}},
                                    format='json')
        self.assertEqual(response.status_code, 400)
