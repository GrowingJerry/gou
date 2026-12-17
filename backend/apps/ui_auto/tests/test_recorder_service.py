from datetime import timedelta
import time
from unittest.mock import MagicMock, patch

import psutil
from django.contrib.auth.models import User
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from apps.core.models import Project
from apps.ui_auto.models import RecordSession, RecordStep
from apps.ui_auto.services.recorder_service import RecordSessionService


def _make_mock_playwright(mock_sync_playwright):
    """组装 sync_playwright().start() → chromium.launch → new_context → new_page 的 mock 链。"""
    mock_pw = MagicMock()
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_sync_playwright.return_value.start.return_value = mock_pw
    mock_pw.chromium.launch.return_value = mock_browser
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page
    return mock_pw, mock_browser, mock_context, mock_page


@patch('apps.ui_auto.services.recorder_service.sync_playwright')
class RecordSessionServiceTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project,
            name='Test Session',
            host='https://example.com',
            created_by=self.user,
        )
        self.service = RecordSessionService()

    def test_start_session_success(self, mock_sync_playwright):
        """启动成功：context 级绑定/注入（US-RECORD-01 覆盖所有 tab）、goto、实例登记"""
        _, _, mock_context, mock_page = _make_mock_playwright(mock_sync_playwright)

        result = self.service.start_session(self.session.id)

        self.assertTrue(result)
        # saveStep 走 expose_binding（带 source.page 盖 tab 章）；logInfo/__notifyStop 走 expose_function
        bound = [c.args[0] for c in mock_context.expose_binding.call_args_list]
        self.assertEqual(bound, ['saveStep'])
        exposed = [c.args[0] for c in mock_context.expose_function.call_args_list]
        self.assertEqual(exposed, ['logInfo', '__notifyStop'])
        mock_context.add_init_script.assert_called()  # recorder.js（context 级）
        mock_context.on.assert_called()  # page 事件监听（新 tab 接管）
        mock_page.goto.assert_called_with('https://example.com', wait_until='networkidle')
        self.assertIn(self.session.id, self.service._browsers)

    def test_start_session_with_host_from_project(self, mock_sync_playwright):
        """session.host 为空时回退项目第一个环境地址"""
        self.session.host = ''
        self.session.save()
        self.project.environments = ['https://dev.example.com']
        self.project.save()
        _, _, _, mock_page = _make_mock_playwright(mock_sync_playwright)

        result = self.service.start_session(self.session.id)

        self.assertTrue(result)
        mock_page.goto.assert_called_with('https://dev.example.com', wait_until='networkidle')

    def test_start_session_already_stopped(self, mock_sync_playwright):
        """已停止的会话不能再次启动（不触碰 Playwright）"""
        self.session.status = 'stopped'
        self.session.save()
        result = self.service.start_session(self.session.id)
        self.assertFalse(result)
        mock_sync_playwright.assert_not_called()

    def test_start_session_failure_cleans_up(self, mock_sync_playwright):
        """启动中途失败：回收已启动资源（browser.close + playwright.stop），status 保持 recording 可重试"""
        mock_pw, mock_browser, _, mock_page = _make_mock_playwright(mock_sync_playwright)
        mock_page.goto.side_effect = Exception('net::ERR_CONNECTION_REFUSED')

        result = self.service.start_session(self.session.id)

        self.assertFalse(result)
        mock_browser.close.assert_called_once()
        mock_pw.stop.assert_called_once()
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'recording')
        self.assertNotIn(self.session.id, self.service._browsers)

    def test_save_step(self, mock_sync_playwright):
        """步骤写库：首条 seq=1，再次保存自增为 2，字段映射正确"""
        data = {
            'action': 'click',
            'method': 'xpath',
            'value': '//button[@id="login"]',
            'tag_html': '<button id="login">Login</button>',
        }
        self.service._save_step(self.session.id, data)
        self.service._save_step(self.session.id, {
            'action': 'input', 'method': 'id', 'value': 'username', 'input_value': 'admin',
        })

        steps = RecordStep.objects.filter(session=self.session).order_by('seq')
        self.assertEqual(steps.count(), 2)
        self.assertEqual(steps[0].seq, 1)
        self.assertEqual(steps[0].action, 'click')
        self.assertEqual(steps[0].value, '//button[@id="login"]')
        self.assertEqual(steps[1].seq, 2)
        self.assertEqual(steps[1].input_value, 'admin')

    def test_save_step_elem_index_passthrough(self, mock_sync_playwright):
        """elem_index 透传落库（US-SELECTOR-01：选项步骤的容器内序号）"""
        self.service._save_step(self.session.id, {
            'action': 'click', 'method': 'text', 'value': '全部', 'elem_index': 2,
            'extra': {'container': '.el-select-dropdown'},
        })
        step = RecordStep.objects.get(session=self.session)
        self.assertEqual(step.elem_index, 2)
        self.assertEqual(step.method, 'text')
        self.assertEqual(step.extra.get('container'), '.el-select-dropdown')


@patch('apps.ui_auto.services.recorder_service.sync_playwright')
class RecordSessionServiceStopTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project,
            name='Test Session',
            host='https://example.com',
            created_by=self.user,
        )
        self.service = RecordSessionService()

    @patch.object(RecordSessionService, '_kill_stale_processes')
    def test_stop_session_success(self, mock_kill, mock_sync_playwright):
        """正常本地停止由 worker finally 清理一次，不重复执行标签清理。"""
        _, mock_browser, _, _ = _make_mock_playwright(mock_sync_playwright)
        self.service.start_session(self.session.id)
        self.assertIn(self.session.id, self.service._browsers)

        result = self.service.stop_session(self.session.id)

        self.assertTrue(result)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'stopped')
        self.assertNotIn(self.session.id, self.service._browsers)
        mock_browser.close.assert_called_once()
        mock_kill.assert_called_once_with(self.session.id)

    @patch.object(RecordSessionService, '_kill_stale_processes')
    def test_stop_session_already_stopped(self, mock_kill, mock_sync_playwright):
        """无本地 worker：状态置 stopped，并执行一次精确标签孤儿清理。"""
        self.session.status = 'stopped'
        self.session.save()
        result = self.service.stop_session(self.session.id)
        self.assertTrue(result)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'stopped')
        mock_sync_playwright.assert_not_called()
        mock_kill.assert_called_once_with(self.session.id)

    @patch.object(RecordSessionService, '_kill_stale_processes')
    def test_recycle_stale_sessions(self, mock_kill, mock_sync_playwright):
        """超时回收：40 分钟旧会话被停止，新会话不受影响"""
        old_session = RecordSession.objects.create(
            project=self.project, name='Old Session', status='recording', created_by=self.user,
        )
        # created_at 是 auto_now_add，create 传参无效，必须 update 改写
        RecordSession.objects.filter(id=old_session.id).update(
            created_at=timezone.now() - timedelta(minutes=40)
        )
        new_session = RecordSession.objects.create(
            project=self.project, name='New Session', status='recording', created_by=self.user,
        )

        count = self.service.recycle_stale_sessions(timeout_minutes=30)

        self.assertEqual(count, 1)
        old_session.refresh_from_db()
        self.assertEqual(old_session.status, 'stopped')
        new_session.refresh_from_db()
        self.assertEqual(new_session.status, 'recording')
        mock_kill.assert_called_once_with(old_session.id)

    def test_get_session_status(self, mock_sync_playwright):
        """会话状态字段完整（无浏览器时 browser_alive=False）"""
        status = self.service.get_session_status(self.session.id)
        self.assertEqual(status['id'], self.session.id)
        self.assertEqual(status['status'], 'recording')
        self.assertEqual(status['step_count'], 0)
        self.assertFalse(status['browser_alive'])
        self.assertIn('created_at', status)

    def test_save_step_deduplication(self, mock_sync_playwright):
        """完全相同步骤 2 秒内去重；同字段不同输入值不误丢"""
        data = {'action': 'click', 'value': '//button[@id="login"]'}
        self.service._save_step(self.session.id, data)
        self.service._save_step(self.session.id, data)  # 重复，应被过滤

        self.service._save_step(self.session.id, {
            'action': 'input', 'value': 'username', 'input_value': 'admin',
        })
        self.service._save_step(self.session.id, {
            'action': 'input', 'value': 'username', 'input_value': 'admin2',  # 值不同，应保留
        })

        steps = RecordStep.objects.filter(session=self.session).order_by('seq')
        self.assertEqual(steps.count(), 3)
        self.assertEqual([s.action for s in steps], ['click', 'input', 'input'])
        self.assertEqual(steps[2].input_value, 'admin2')

    def test_save_step_dedup_key_press_by_key(self, mock_sync_playwright):
        """#108：按键去重键含 extra.key——相邻不同键不被 2s 窗口吞掉"""
        self.service._save_step(self.session.id, {
            'action': 'key_press', 'value': '#kw', 'extra': {'key': 'Escape'},
        })
        self.service._save_step(self.session.id, {
            'action': 'key_press', 'value': '#kw', 'extra': {'key': 'ArrowDown'},
        })
        self.service._save_step(self.session.id, {
            'action': 'key_press', 'value': '#kw', 'extra': {'key': 'Escape'},  # 同键仍去重
        })
        steps = RecordStep.objects.filter(session=self.session).order_by('seq')
        self.assertEqual([s.extra.get('key') for s in steps], ['Escape', 'ArrowDown'])

    def test_save_step_dropped_when_not_recording(self, mock_sync_playwright):
        """会话非 recording 状态：步骤直接丢弃"""
        self.session.status = 'stopped'
        self.session.save()
        self.service._save_step(self.session.id, {'action': 'click', 'value': 'x'})
        self.assertEqual(RecordStep.objects.filter(session=self.session).count(), 0)

    @patch('apps.ui_auto.services.recorder_service.psutil')
    def test_kill_stale_processes_matches_tag(self, mock_psutil, mock_sync_playwright):
        """孤儿清理只终止双条件命中（ms-playwright chromium + 会话标签）的进程，防误杀"""
        tag = f'--uitest-record-session={self.session.id}'

        def fake_proc(cmdline):
            proc = MagicMock()
            proc.info = {'pid': 1, 'cmdline': cmdline.split()}
            return proc

        tagged = fake_proc(f'C:/ms-playwright/chromium-1200/chrome-win/chrome.exe --uitest-record-session={self.session.id}')
        other_session = fake_proc('C:/ms-playwright/chromium-1200/chrome-win/chrome.exe --uitest-record-session=999')
        user_chrome = fake_proc(f'C:/Program Files/Google/Chrome/chrome.exe https://a.com/{self.session.id}')
        mock_psutil.process_iter.return_value = [tagged, other_session, user_chrome]
        mock_psutil.NoSuchProcess = psutil.NoSuchProcess
        mock_psutil.AccessDenied = psutil.AccessDenied
        mock_psutil.TimeoutExpired = psutil.TimeoutExpired

        self.service._kill_stale_processes(self.session.id)

        tagged.terminate.assert_called_once()
        other_session.terminate.assert_not_called()
        user_chrome.terminate.assert_not_called()

    @patch('apps.ui_auto.services.recorder_service.psutil')
    def test_kill_stale_processes_requires_full_session_tag(self, mock_psutil, mock_sync_playwright):
        """会话 1 的完整 argv 标签不得误匹配会话 10/11/100。"""
        def fake_proc(session_id):
            proc = MagicMock()
            proc.info = {'pid': session_id, 'cmdline': [
                'C:/ms-playwright/chromium-1200/chrome-win/chrome.exe',
                f'--uitest-record-session={session_id}',
            ]}
            return proc

        target = fake_proc(1)
        prefix_matches = [fake_proc(session_id) for session_id in (10, 11, 100)]
        mock_psutil.process_iter.return_value = [target, *prefix_matches]
        mock_psutil.NoSuchProcess = psutil.NoSuchProcess
        mock_psutil.AccessDenied = psutil.AccessDenied
        mock_psutil.TimeoutExpired = psutil.TimeoutExpired

        self.service._kill_stale_processes(1)

        target.terminate.assert_called_once()
        for proc in prefix_matches:
            proc.terminate.assert_not_called()

    @patch.object(RecordSessionService, '_kill_stale_processes')
    def test_recycle_preserves_steps(self, mock_kill, mock_sync_playwright):
        """超时会话回收只停会话，已录制步骤数据保留（清单 5.4）"""
        stale = RecordSession.objects.create(
            project=self.project, name='Stale With Steps', status='recording', created_by=self.user,
        )
        RecordSession.objects.filter(id=stale.id).update(
            created_at=timezone.now() - timedelta(minutes=40)
        )
        RecordStep.objects.create(session=stale, seq=1, action='open', value='https://example.com')
        RecordStep.objects.create(session=stale, seq=2, action='click', method='id', value='btn')

        count = self.service.recycle_stale_sessions(timeout_minutes=30)

        self.assertEqual(count, 1)
        stale.refresh_from_db()
        self.assertEqual(stale.status, 'stopped')
        self.assertEqual(RecordStep.objects.filter(session=stale).count(), 2)  # 步骤保留

    def test_save_step_masks_sensitive_input(self, mock_sync_playwright):
        """敏感输入（extra.sensitive）落库脱敏为 ***（清单 6.2）"""
        self.service._save_step(self.session.id, {
            'action': 'input', 'method': 'id', 'value': 'password',
            'input_value': 'secret123', 'extra': {'sensitive': True},
        })
        step = RecordStep.objects.get(session=self.session)
        self.assertEqual(step.input_value, '***')
        self.assertTrue(step.extra['sensitive'])

    def test_save_step_masks_by_tag_html_signals(self, mock_sync_playwright):
        """BUG-031：无 extra 标但 tag_html 命中密码信号（type=password / autocomplete）也强制掩码并统一打标"""
        # 场景 1：tag_html 含 type="password"
        self.service._save_step(self.session.id, {
            'action': 'input', 'method': 'css selector', 'value': '#a',
            'input_value': 'secret1',
            'tag_html': '<input type="password" id="a">',
        })
        # 场景 2（真实回归）：眼睛图标切成 text 后 autocomplete=current-password
        self.service._save_step(self.session.id, {
            'action': 'input', 'method': 'css selector', 'value': '#b',
            'input_value': 'Test@123456',
            'tag_html': '<input class="el-input__inner" type="text" autocomplete="current-password" placeholder="请输入密码" id="b">',
        })
        steps = list(RecordStep.objects.filter(session=self.session).order_by('seq'))
        self.assertEqual(len(steps), 2)
        for st in steps:
            self.assertEqual(st.input_value, '***')
            self.assertTrue(st.extra['sensitive'])

    def test_save_step_assert_text_password_masked(self, mock_sync_playwright):
        """#113 安全兜底：带密码信号的 assert_text 断言值不落明文（新录制已在 JS 阻断）"""
        self.service._save_step(self.session.id, {
            'action': 'assert_text', 'method': 'css selector', 'value': '#pw1',
            'input_value': 'secret-assert',
            'tag_html': '<input type="password" id="pw1">',
        })
        step = RecordStep.objects.get(session=self.session, value='#pw1')
        self.assertEqual(step.input_value, '***')
        self.assertTrue(step.extra['sensitive'])

        # 空期望保持空（不制造 *** 假期望），但仍打敏感标
        self.service._save_step(self.session.id, {
            'action': 'assert_text', 'method': 'css selector', 'value': '#pw2',
            'input_value': '',
            'tag_html': '<input type="password" id="pw2">',
        })
        empty_step = RecordStep.objects.get(session=self.session, value='#pw2')
        self.assertEqual(empty_step.input_value, '')
        self.assertTrue(empty_step.extra['sensitive'])

    def test_save_step_normal_input_not_masked(self, mock_sync_playwright):
        """普通文本输入（无敏感信号）不误伤"""
        self.service._save_step(self.session.id, {
            'action': 'input', 'method': 'css selector', 'value': '#u',
            'input_value': 'testuser',
            'tag_html': '<input type="text" autocomplete="username" id="u">',
        })
        step = RecordStep.objects.get(session=self.session)
        self.assertEqual(step.input_value, 'testuser')
        self.assertNotIn('sensitive', step.extra)

    def test_save_step_click_not_masked(self, mock_sync_playwright):
        """click 步骤即使 tag_html 命中密码信号也不掩码（仅 input 步骤掩码）"""
        self.service._save_step(self.session.id, {
            'action': 'click', 'method': 'css selector',
            'value': 'input[placeholder="请输入密码"]', 'input_value': '',
            'tag_html': '<input class="el-input__inner" type="password" autocomplete="current-password">',
        })
        step = RecordStep.objects.get(session=self.session)
        self.assertEqual(step.input_value, '')  # 保持原值（空），不写 ***
        self.assertNotIn('sensitive', step.extra)


@patch('apps.ui_auto.services.recorder_service.sync_playwright')
class NotifyStopTest(TransactionTestCase):
    """__notifyStop 回调经 daemon 线程写库（跨连接），必须 TransactionTestCase 提交可见。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='NotifyStop Session',
            host='https://example.com', created_by=self.user,
        )
        self.service = RecordSessionService()

    def test_notify_stop_handler_stops_session(self, mock_sync_playwright):
        """JS 端停止回调：线程触发 stop_session → status=stopped、_browsers 清空"""
        _, _, mock_context, _ = _make_mock_playwright(mock_sync_playwright)
        self.service.start_session(self.session.id)

        handlers = {c.args[0]: c.args[1] for c in mock_context.expose_function.call_args_list}
        self.assertIn('__notifyStop', handlers)
        handlers['__notifyStop']()

        deadline = time.time() + 5
        while time.time() < deadline:
            self.session.refresh_from_db()
            if self.session.status == 'stopped':
                break
            time.sleep(0.1)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'stopped')
        self.assertNotIn(self.session.id, self.service._browsers)

    def test_worker_exit_marks_stopped_when_browser_closed(self, mock_sync_playwright):
        """BUG-030：浏览器被手关（泵循环 evaluate 抛异常 + page 已关闭）→ worker 退出即收口
        stopped（worker 线程跨连接写库，故放 TransactionTestCase 类下）"""
        _, mock_browser, _, mock_page = _make_mock_playwright(mock_sync_playwright)
        mock_page.evaluate.side_effect = Exception('Target closed')
        mock_page.is_closed.return_value = True
        self.service.start_session(self.session.id)

        thread = self.service._browsers[self.session.id].get('thread')
        thread.join(timeout=5)

        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'stopped')
        mock_browser.close.assert_called_once()

    def test_pump_survives_navigation_transient(self, mock_sync_playwright):
        """#102：整页导航瞬态异常不算浏览器死亡，会话继续录制"""
        _, mock_browser, _, mock_page = _make_mock_playwright(mock_sync_playwright)
        calls = {'count': 0}

        def evaluate(script, *args):
            if script == 'void 0':
                calls['count'] += 1
                if calls['count'] <= 3:
                    raise Exception(
                        'Execution context was destroyed, most likely because of a navigation')
            return None

        mock_page.evaluate.side_effect = evaluate
        mock_page.is_closed.return_value = False
        mock_browser.is_connected.return_value = True
        self.service.start_session(self.session.id)

        deadline = time.time() + 5
        while time.time() < deadline and calls['count'] < 5:
            time.sleep(0.1)

        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'recording')
        self.assertGreaterEqual(calls['count'], 5)
        mock_browser.close.assert_not_called()
        self.service.stop_session(self.session.id)

    def test_pump_exits_after_ten_consecutive_unknown_errors(self, mock_sync_playwright):
        """#102：浏览器仍存活但泵送连续异常 ≥10 次才收会话（防空转）"""
        _, mock_browser, _, mock_page = _make_mock_playwright(mock_sync_playwright)
        mock_page.evaluate.side_effect = Exception('unexpected boom')
        mock_page.is_closed.return_value = False
        mock_browser.is_connected.return_value = True
        self.service.start_session(self.session.id)

        thread = self.service._browsers[self.session.id].get('thread')
        thread.join(timeout=10)

        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'stopped')
        mock_browser.close.assert_called_once()


class ProjectDeleteRecordCleanupTest(TestCase):
    """项目删除广播（pre_delete_project）回收录制浏览器（1.4 审查 R2）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='Recording', status='recording', created_by=self.user)

    def test_project_delete_stops_record_sessions(self):
        from apps.ui_auto.recorder_views import recorder_service
        from apps.ui_auto.signals import cleanup_ui_auto_resources

        mock_browser = MagicMock()
        mock_pw = MagicMock()
        recorder_service._browsers[self.session.id] = {'browser': mock_browser, 'playwright': mock_pw}
        try:
            cleanup_ui_auto_resources(sender=Project, instance=self.project)

            mock_browser.close.assert_called_once()
            mock_pw.stop.assert_called_once()
            self.session.refresh_from_db()
            self.assertEqual(self.session.status, 'stopped')
            self.assertNotIn(self.session.id, recorder_service._browsers)
        finally:
            recorder_service._browsers.pop(self.session.id, None)  # 单例登记表防串测试
