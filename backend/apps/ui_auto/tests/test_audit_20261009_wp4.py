"""2026-10-09 审计批次 P0 修复回归——录制会话族（issue #33 / #35 / #36，WP4）。

#33 放弃重录：POST abandon-rerecord 解绑 bound_case + 清理重录试跑残留；
#35 debug 内存泄漏：_teardown 终态剥离 step_results 大截图 + TTL 到期驱逐出 _sessions；
#36 会话删除残留：DELETE 级联清 _dryrun 临时用例/报告/磁盘脚本/报告目录，
   cleanup_recorded_scripts 扫描覆盖 cases/_dryrun/ 目录。
"""
import shutil
import tempfile
import threading
import time
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import RecordSession, RecordStep
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport
from apps.ui_auto.services.debug_service import DebugSessionService


class AbandonRerecordTest(TestCase):
    """#33：POST /ui/record-sessions/<sid>/abandon-rerecord/ —— 解绑 + 清重录残留。"""

    def setUp(self):
        self.client = APIClient()
        # 隔离：临时 CLIENT_ROOT，不触碰真实 clients/ 目录（P4-C 教训同族）；
        # 先于建项目开启——Project 信号会落 client_<id>/cases 目录
        self.tmp_root = tempfile.mkdtemp()
        self.override = override_settings(CLIENT_ROOT=self.tmp_root)
        self.override.enable()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='登录', created_by=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='登录-重录', host='https://e.com', status='stopped',
            created_by=self.user, bound_case=self.case)
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/abandon-rerecord/'
        self.dryrun_dir = (Path(self.tmp_root) / f'client_{self.project.id}'
                           / 'cases' / '_dryrun')

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    def _make_dryrun_residue(self):
        """造试跑残留：临时用例 + 终态报告 + 磁盘脚本（对齐 dry-run 产物形态）。"""
        temp_case = UiTestCase.objects.create(
            project=self.project, name=f'_dryrun_s{self.session.id}', is_temp=True,
            script_name=f'_dryrun/dryrun_{self.session.id}.py', created_by=self.user)
        report = TestReport.objects.create(
            project=self.project, case=temp_case, host='https://e.com', status='success')
        self.dryrun_dir.mkdir(parents=True, exist_ok=True)
        script = self.dryrun_dir / f'dryrun_{self.session.id}.py'
        script.write_text('def run(page, client=None):\n    return True\n', encoding='utf-8')
        return temp_case, report, script

    def test_abandon_unbinds_and_purges_residue(self):
        """放弃重录：bound_case 置空 + 临时用例/报告/磁盘脚本清理，会话保留为普通会话"""
        temp_case, report, script = self._make_dryrun_residue()
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 200)
        self.session.refresh_from_db()
        self.assertIsNone(self.session.bound_case)                 # 解绑
        self.assertIsNone(response.data['data']['bound_case'])
        self.assertFalse(UiTestCase.objects.filter(id=temp_case.id).exists())   # 临时用例已清
        self.assertFalse(TestReport.objects.filter(id=report.id).exists())      # 试跑报告已清
        self.assertFalse(script.exists())                                       # 磁盘脚本已清
        self.assertTrue(UiTestCase.objects.filter(id=self.case.id).exists())    # 原用例不动

    def test_abandon_unbound_session_400(self):
        """未绑定用例的普通会话 → 400（非重录语境，不误清）"""
        unbound = RecordSession.objects.create(
            project=self.project, name='普通录制', host='https://e.com', status='stopped',
            created_by=self.user)
        self.client.force_authenticate(user=self.user)
        response = self.client.post(
            f'/api/v1/ui/record-sessions/{unbound.id}/abandon-rerecord/', {}, format='json')
        self.assertEqual(response.status_code, 400)
        unbound.refresh_from_db()
        self.assertEqual(unbound.status, 'stopped')  # 状态不受影响

    @patch('apps.ui_auto.recorder_views.recorder_service.stop_session')
    def test_abandon_recording_session_stops_first(self, mock_stop):
        """录制中的重录会话：先停止录制再解绑（与删除端点同口径）"""
        mock_stop.return_value = True
        self.session.status = 'recording'
        self.session.save(update_fields=['status'])
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 200)
        mock_stop.assert_called_once_with(self.session.id)
        self.session.refresh_from_db()
        self.assertIsNone(self.session.bound_case)

    def test_abandon_non_member_403(self):
        self.client.force_authenticate(user=self.other)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 403)
        self.session.refresh_from_db()
        self.assertEqual(self.session.bound_case_id, self.case.id)  # 未解绑


class SessionDeletePurgeTest(TestCase):
    """#36：DELETE /ui/record-sessions/<sid>/ 级联清试跑残留（临时用例/报告/脚本/报告目录）。"""

    def setUp(self):
        self.client = APIClient()
        self.tmp_root = tempfile.mkdtemp()
        self.override = override_settings(CLIENT_ROOT=self.tmp_root)
        self.override.enable()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com', status='stopped',
            created_by=self.user)
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/'
        self.dryrun_dir = (Path(self.tmp_root) / f'client_{self.project.id}'
                           / 'cases' / '_dryrun')
        self.reports_root = Path(settings.BASE_DIR) / 'client_runtime' / 'reports'
        self.run_dirs = []

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.tmp_root, ignore_errors=True)
        for d in self.run_dirs:
            shutil.rmtree(d, ignore_errors=True)

    def _make_full_residue(self):
        """造全量残留：临时用例 + 2 份报告（一份带 html_path）+ 磁盘脚本 + 报告目录。"""
        temp_case = UiTestCase.objects.create(
            project=self.project, name=f'_dryrun_s{self.session.id}', is_temp=True,
            script_name=f'_dryrun/dryrun_{self.session.id}.py', created_by=self.user)
        html_file = Path(self.tmp_root) / f'run_html_{self.session.id}.html'
        html_file.write_text('<html></html>', encoding='utf-8')
        r1 = TestReport.objects.create(
            project=self.project, case=temp_case, host='https://e.com', status='success',
            html_path=str(html_file))
        r2 = TestReport.objects.create(
            project=self.project, case=temp_case, host='https://e.com', status='failed')
        run_dirs = []
        for r in (r1, r2):
            d = self.reports_root / f'run_{r.id}'
            d.mkdir(parents=True, exist_ok=True)
            (d / 'steps.jsonl').write_text('{}\n', encoding='utf-8')
            run_dirs.append(d)
        self.run_dirs.extend(run_dirs)
        self.dryrun_dir.mkdir(parents=True, exist_ok=True)
        script = self.dryrun_dir / f'dryrun_{self.session.id}.py'
        script.write_text('def run(page, client=None):\n    return True\n', encoding='utf-8')
        return temp_case, (r1, r2), script, html_file, run_dirs

    def test_delete_purges_all_dryrun_residue(self):
        """删会话：临时用例 + 报告 + 磁盘脚本 + run_<id> 报告目录 + html 文件全清"""
        temp_case, (r1, r2), script, html_file, run_dirs = self._make_full_residue()
        self.client.force_authenticate(user=self.user)
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(RecordSession.objects.filter(id=self.session.id).exists())
        self.assertFalse(UiTestCase.objects.filter(id=temp_case.id).exists())
        self.assertFalse(TestReport.objects.filter(id__in=[r1.id, r2.id]).exists())
        self.assertFalse(script.exists())
        self.assertFalse(html_file.exists())
        for d in run_dirs:
            self.assertFalse(d.exists())

    def test_delete_session_without_residue_ok(self):
        """无试跑残留的会话删除正常（清理路径全容错不报错）"""
        self.client.force_authenticate(user=self.user)
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(RecordSession.objects.filter(id=self.session.id).exists())

    def test_delete_does_not_touch_other_sessions_residue(self):
        """级联按会话名约定精确匹配：其他会话的临时用例/脚本不受影响"""
        self._make_full_residue()
        other_session = RecordSession.objects.create(
            project=self.project, name='S2', host='https://e.com', status='stopped',
            created_by=self.user)
        other_case = UiTestCase.objects.create(
            project=self.project, name=f'_dryrun_s{other_session.id}', is_temp=True,
            script_name=f'_dryrun/dryrun_{other_session.id}.py', created_by=self.user)
        other_script = self.dryrun_dir / f'dryrun_{other_session.id}.py'
        other_script.write_text('# other\n', encoding='utf-8')
        self.client.force_authenticate(user=self.user)
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(UiTestCase.objects.filter(id=other_case.id).exists())
        self.assertTrue(other_script.exists())


class CleanupDryrunDirCommandTest(TestCase):
    """#36：cleanup_recorded_scripts 覆盖 cases/_dryrun/（孤儿归档/在册保留/预演）。"""

    def setUp(self):
        self.tmp_root = tempfile.mkdtemp()
        self.override = override_settings(CLIENT_ROOT=self.tmp_root)
        self.override.enable()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.dryrun_dir = (Path(self.tmp_root) / f'client_{self.project.id}'
                           / 'cases' / '_dryrun')
        self.dryrun_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    def _run_cmd(self, *args):
        out = StringIO()
        call_command('cleanup_recorded_scripts', *args, stdout=out)
        return out.getvalue()

    def test_orphan_dryrun_script_archived(self):
        """无临时用例指向的 dryrun_*.py（会话已删残留）→ 归档 cases/_archive/"""
        orphan = self.dryrun_dir / 'dryrun_999.py'
        orphan.write_text('# orphan dryrun\n', encoding='utf-8')
        out = self._run_cmd()
        self.assertFalse(orphan.exists())
        self.assertTrue((self.dryrun_dir.parent / '_archive' / 'dryrun_999.py').exists())
        self.assertIn('归档 1 个', out)

    def test_pointed_dryrun_script_kept(self):
        """临时用例 script_name 指向（_dryrun/dryrun_<sid>.py 相对路径口径）→ 不归档"""
        temp_case = UiTestCase.objects.create(
            project=self.project, name='_dryrun_s7', is_temp=True,
            script_name='_dryrun/dryrun_7.py', created_by=self.user)
        script = self.dryrun_dir / 'dryrun_7.py'
        script.write_text('def run(page, client=None):\n    return True\n', encoding='utf-8')
        self._run_cmd()
        self.assertTrue(script.exists())
        self.assertFalse((self.dryrun_dir.parent / '_archive').exists())
        temp_case.delete()

    def test_dry_run_mode_no_action(self):
        """--dry-run 预演：_dryrun 孤儿只列清单不归档"""
        orphan = self.dryrun_dir / 'dryrun_5.py'
        orphan.write_text('# orphan\n', encoding='utf-8')
        out = self._run_cmd('--dry-run')
        self.assertTrue(orphan.exists())
        self.assertFalse((self.dryrun_dir.parent / '_archive').exists())
        self.assertIn('预演', out)
        self.assertIn('归档 1 个', out)


class DebugTerminalEvictTest(TestCase):
    """#35：终态保留 TTL 窗（可拉取）→ 到期驱逐；step_results 大截图终态即剥离。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='http://x.com', status='stopped',
            created_by=self.user)

    def _make_svc_with_entry(self, debug_id=7):
        svc = DebugSessionService()
        svc._sessions[debug_id] = {
            'state': {'status': 'ready', 'cursor': 1, 'step_results': {
                          11: {'ok': False, 'error': '定位超时',
                               'executed_at': '2026-01-01T00:00:00+00:00',
                               'screenshot': 'data:image/jpeg;base64,BIG'},
                          12: {'ok': True, 'executed_at': '2026-01-01T00:00:00+00:00'},
                      },
                      'running_continuous': False, 'paused': True,
                      'page_url': 'http://x.com/', 'secrets': {'登录密码': 'x'},
                      'last_activity': time.monotonic(), 'created_at': '2026-01-01T00:00:00+00:00',
                      'record_session_id': self.session.id},
            'cmd_queue': [], 'queue_lock': threading.Lock(),
        }
        svc._by_record[self.session.id] = debug_id
        return svc

    def test_teardown_strips_screenshots_but_keeps_terminal_snapshot(self):
        """终态标记：截图剥离 + secrets 即弃 + 登记保留（TTL 窗内快照仍可拉取，无截图）"""
        svc = self._make_svc_with_entry()
        svc._teardown(7, mark='ended')
        entry = svc.get(7)
        self.assertIsNotNone(entry)                       # 保留供前端拉取
        state = entry['state']
        self.assertEqual(state['status'], 'ended')
        self.assertEqual(state['secrets'], {})
        self.assertNotIn('screenshot', state['step_results'][11])   # 大截图已剥离
        self.assertIn('error', state['step_results'][11])           # 错误摘要保留
        self.assertIsNotNone(state.get('terminal_at'))
        self.assertIsNone(svc.get_by_record(self.session.id))       # 进行中映射已清
        snap = svc.snapshot(7)                        # TTL 窗内最后快照可拉
        self.assertEqual(snap['status'], 'ended')
        self.assertNotIn('screenshot', snap['results'][0])

    def test_lazy_evict_after_ttl(self):
        """TTL 到期后 get 惰性驱逐：返回 None 且登记项被 pop（内存释放）"""
        from apps.ui_auto.services.debug_service import TERMINAL_TTL_SECONDS
        svc = self._make_svc_with_entry()
        svc._teardown(7, mark='ended')
        self.assertIsNotNone(svc.get(7))                  # 窗内可拉取
        # 时间推到 TTL 之后（直接改写 terminal_at，等价于 monotonic 前进）
        svc._sessions[7]['state']['terminal_at'] = time.monotonic() - TERMINAL_TTL_SECONDS - 1
        self.assertIsNone(svc.get(7))
        self.assertNotIn(7, svc._sessions)                # 已驱逐
        self.assertIsNone(svc.snapshot(7))

    def test_timer_evict_after_ttl(self):
        """到期定时器主动 pop（无访问路径下也保证释放，双出口幂等）"""
        with patch('apps.ui_auto.services.debug_service.TERMINAL_TTL_SECONDS', 0.05):
            svc = self._make_svc_with_entry()
            svc._teardown(7, mark='ended')
            self.assertIsNotNone(svc.get(7))
            deadline = time.monotonic() + 2
            while 7 in svc._sessions and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertNotIn(7, svc._sessions)

    def test_teardown_without_mark_pops_immediately(self):
        """无 mark 路径（启动失败兜底）维持原语义：立即 pop"""
        svc = self._make_svc_with_entry()
        svc._teardown(7)
        self.assertNotIn(7, svc._sessions)
        self.assertIsNone(svc.get_by_record(self.session.id))

    def test_repeated_teardown_idempotent(self):
        """重复终态清理幂等：不重置 terminal_at、不重复挂驱逐（stop 重入安全）"""
        svc = self._make_svc_with_entry()
        svc._teardown(7, mark='ended')
        first_terminal_at = svc._sessions[7]['state']['terminal_at']
        svc._teardown(7, mark='ended')
        self.assertEqual(svc._sessions[7]['state']['terminal_at'], first_terminal_at)
