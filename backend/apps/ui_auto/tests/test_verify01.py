"""US-VERIFY-01 先试跑后保存测试。

覆盖：dry-run 触发（临时用例/脚本隔离/属性继承/409/前置校验/secrets 暂存/
US-REUSE-02 参数占位录制原值兜底数据表）、轮询端点（状态/步骤流/失败截图/鉴权/
非试跑拒绝）、report_result 清临时 secrets、用例/报告列表 is_temp 过滤。
"""
import json
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import RecordSession, RecordStep, TestCase as UiTestCase, TestReport


class DryRunTriggerTest(TestCase):
    """POST /ui/record-sessions/<sid>/dry-run/"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com', status='stopped',
            mode='manual', created_by=self.user, screenshot_all=True, retry_count=3)
        RecordStep.objects.create(session=self.session, seq=1, action='open',
                                  value='https://e.com')
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/dry-run/'
        self.case_dir = (Path(settings.CLIENT_ROOT) / f'client_{self.project.id}'
                         / 'cases' / '_dryrun')

    def tearDown(self):
        import shutil
        shutil.rmtree(self.case_dir, ignore_errors=True)

    @patch('apps.ui_auto.views.executor.enqueue')
    def test_trigger_creates_temp_case_and_run(self, mock_enqueue):
        """触发成功：is_temp 临时用例（属性继承会话）+ 脚本落 _dryrun/ + run queued + 入队"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 202)
        run_id = response.data['data']['run_id']
        case = UiTestCase.objects.get(name=f'_dryrun_s{self.session.id}')
        self.assertTrue(case.is_temp)
        self.assertEqual(case.retry_counts, 3)          # 继承会话
        self.assertEqual(case.screenshot_all, True)
        self.assertTrue(case.script_name.startswith('_dryrun/'))
        self.assertTrue((self.case_dir / f'dryrun_{self.session.id}.py').exists())
        report = TestReport.objects.get(id=run_id)
        self.assertEqual(report.case_id, case.id)
        self.assertEqual(report.status, 'queued')
        self.assertEqual(report.host, 'https://e.com')
        mock_enqueue.assert_called_once()

    @patch('apps.ui_auto.views.executor.enqueue')
    def test_trigger_with_secrets_placeholder_script(self, mock_enqueue):
        """带 secrets：临时脚本写占位符（不落明文），secrets 暂存临时用例（BR-6）"""
        script = ('def run(page, client=None):\n'
                  "    find_element(page, {'method': 'css selector', 'value': '#p'}).fill('***')  # TODO: 录制时已脱敏（掩码为 ***），请手工填入真实密码\n"
                  '    return True\n')
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {
            'script': script, 'secrets': {'登录密码': 'Admin@123456'},
        }, format='json')
        self.assertEqual(response.status_code, 202)
        case = UiTestCase.objects.get(name=f'_dryrun_s{self.session.id}')
        text = (self.case_dir / f'dryrun_{self.session.id}.py').read_text(encoding='utf-8')
        self.assertIn('{{SECRET:登录密码}}', text)
        self.assertNotIn('Admin@123456', text)
        self.assertEqual(case.secrets, {'登录密码': 'Admin@123456'})  # 暂存待执行器拉取

    @patch('apps.ui_auto.views.executor.enqueue')
    def test_trigger_inherits_session_auth_profile(self, mock_enqueue):
        """会话指定档案随临时用例；会话三态策略同步复制"""
        from django.utils import timezone

        from apps.ui_auto.models import AuthProfile
        profile = AuthProfile.objects.create(
            project=self.project, name='非默认登录态', host='https://e.com',
            storage_state={'cookies': [], 'origins': []}, created_by=self.user,
            last_refreshed_at=timezone.now())
        self.session.auth_profile = profile
        self.session.save(update_fields=['auth_profile'])
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 202)
        case = UiTestCase.objects.get(name=f'_dryrun_s{self.session.id}')
        self.assertEqual(case.auth_profile_id, profile.id)

    @patch('apps.ui_auto.views.executor.enqueue')
    def test_trigger_copies_session_anonymous_mode(self, mock_enqueue):
        self.session.auth_mode = 'anonymous'
        self.session.save(update_fields=['auth_mode'])
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 202)
        case = UiTestCase.objects.get(name=f'_dryrun_s{self.session.id}')
        self.assertEqual(case.auth_mode, 'anonymous')
        self.assertIsNone(case.auth_profile)

    @patch('apps.ui_auto.views.executor.enqueue')
    def test_trigger_param_placeholder_gets_recorded_value_fallback_sheet(self, mock_enqueue):
        """US-REUSE-02：脚本含 {{param.x}} 占位 → 临时用例数据表兜底为「录制原值」单行
        （否则执行端「空表+占位直接失败」校验会让参数标记脚本永远试跑不了，会话 208 实证）"""
        RecordStep.objects.create(session=self.session, seq=2, action='input',
                                  method='css selector', value='#u', input_value='张三',
                                  extra={'param_name': 'user'})
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 202)
        case = UiTestCase.objects.get(name=f'_dryrun_s{self.session.id}')
        self.assertEqual(case.data_sheet, [{'user': '张三'}])

    @patch('apps.ui_auto.views.executor.enqueue')
    def test_trigger_no_placeholder_resets_stale_fallback_sheet(self, mock_enqueue):
        """无参数占位的试跑：清空临时用例上残留的旧兜底数据表，防旧行干扰后续试跑"""
        case = UiTestCase.objects.create(
            project=self.project, name=f'_dryrun_s{self.session.id}', is_temp=True,
            data_sheet=[{'user': '旧值'}], created_by=self.user)
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 202)
        case.refresh_from_db()
        self.assertEqual(case.data_sheet, [])

    @patch('apps.ui_auto.views.executor.enqueue')
    def test_trigger_409_returns_active_run_id(self, mock_enqueue):
        """同会话进行中试跑 → 409 附带 run_id（AC-4 恢复挂载）"""
        self.client.force_authenticate(user=self.user)
        first = self.client.post(self.url, {}, format='json')
        self.assertEqual(first.status_code, 202)
        run_id = first.data['data']['run_id']
        second = self.client.post(self.url, {}, format='json')
        self.assertEqual(second.status_code, 409)
        self.assertEqual(second.data['data']['run_id'], run_id)
        self.assertEqual(mock_enqueue.call_count, 1)  # 不重复入队

    def test_trigger_recording_400(self):
        self.session.status = 'recording'
        self.session.save(update_fields=['status'])
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_trigger_no_host_400(self):
        self.session.host = ''
        self.session.save(update_fields=['host'])
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_trigger_bad_host_400(self):
        self.session.host = 'https://.com'
        self.session.save(update_fields=['host'])
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_trigger_syntax_error_400(self):
        """AC-6：编辑引入的语法错误在试跑启动前拦截"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {'script': 'def broken(:'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_trigger_non_member_403(self):
        self.client.force_authenticate(user=self.other)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 403)


class DryRunStatusTest(TestCase):
    """GET /ui/dry-runs/<run_id>/"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.temp_case = UiTestCase.objects.create(
            project=self.project, name='_dryrun_s1', is_temp=True, created_by=self.user)
        self.report = TestReport.objects.create(
            project=self.project, case=self.temp_case, host='https://e.com',
            status='running', created_by=self.user)
        self.url = f'/api/v1/ui/dry-runs/{self.report.id}/'
        self.run_dir = Path(settings.BASE_DIR) / 'client_runtime' / 'reports' / f'run_{self.report.id}'

    def tearDown(self):
        import shutil
        shutil.rmtree(self.run_dir, ignore_errors=True)

    def _write_steps(self, records):
        self.run_dir.mkdir(parents=True, exist_ok=True)
        with open(self.run_dir / 'steps.jsonl', 'w', encoding='utf-8') as f:
            for r in records:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

    def test_status_with_steps(self):
        """轮询返回状态 + 步骤流（BR-2 复用动作记录）"""
        self._write_steps([
            {'seq': 1, 'action': 'open', 'target': 'https://e.com', 'result': '成功', 'ok': True, 'screenshot': '', 'time': '10:00:00'},
            {'seq': 2, 'action': 'click', 'target': '#btn', 'result': '成功', 'ok': True, 'screenshot': '', 'time': '10:00:01'},
        ])
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['status'], 'running')
        self.assertEqual(len(data['steps']), 2)
        self.assertEqual(data['steps'][1]['target'], '#btn')

    def test_failed_with_error_and_screenshot(self):
        """失败：错误信息 + 失败截图 base64（AC-2）"""
        shot = self.run_dir / 'screenshots'
        shot.mkdir(parents=True, exist_ok=True)
        png = shot / 'fail.png'
        png.write_bytes(b'\x89PNG\r\n\x1a\n fake')
        self.report.status = 'failed'
        self.report.save(update_fields=['status'])
        self._write_steps([
            {'seq': 1, 'action': 'click', 'target': '#x', 'result': '失败: Timeout 30000ms', 'ok': False, 'screenshot': str(png), 'time': '10:00:00'},
        ])
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.url)
        data = response.data['data']
        self.assertEqual(data['status'], 'failed')
        self.assertIn('Timeout', data['error'])
        self.assertTrue(data['failure_screenshot'].startswith('data:image/png;base64,'))

    def test_timeout_default_error(self):
        """超时且无失败步骤：默认超时错误文案"""
        self.report.status = 'timeout'
        self.report.save(update_fields=['status'])
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.url)
        self.assertIn('超时', response.data['data']['error'])

    def test_non_temp_report_400(self):
        """正式 run 走本端点 → 400（试跑/正式通道隔离）"""
        real_case = UiTestCase.objects.create(project=self.project, name='R', created_by=self.user)
        real_report = TestReport.objects.create(
            project=self.project, case=real_case, host='https://e.com', status='running')
        self.client.force_authenticate(user=self.user)
        response = self.client.get(f'/api/v1/ui/dry-runs/{real_report.id}/')
        self.assertEqual(response.status_code, 400)

    def test_non_member_403(self):
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)

    def test_not_found_404(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.get('/api/v1/ui/dry-runs/99999/')
        self.assertEqual(response.status_code, 404)


class DryRunLatestTest(TestCase):
    """GET /ui/record-sessions/<sid>/dry-run/latest/（US-SESSION-01 状态签持久口径）"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com', status='stopped',
            mode='manual', created_by=self.user)
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/dry-run/latest/'

    def test_latest_none_when_never_run(self):
        """无试跑记录 → data=None（前端回退「尚未试跑」）"""
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data['data'])

    def test_latest_returns_most_recent_run(self):
        """按 _dryrun_s<sid> 临时用例取最新 run，载荷与轮询端点同结构"""
        case = UiTestCase.objects.create(
            project=self.project, name=f'_dryrun_s{self.session.id}',
            is_temp=True, created_by=self.user)
        TestReport.objects.create(project=self.project, case=case, host='https://e.com',
                                  status='failed', created_by=self.user)
        newer = TestReport.objects.create(project=self.project, case=case, host='https://e.com',
                                          status='success', total=3, passed=3, failed=0,
                                          created_by=self.user)
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['run_id'], newer.id)
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['total'], 3)
        self.assertEqual(data['steps'], [])

    def test_latest_ignores_other_session_temp_case(self):
        """命名约定隔离：别的会话的临时用例不误取"""
        UiTestCase.objects.create(
            project=self.project, name='_dryrun_s999999', is_temp=True,
            created_by=self.user)
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.url)
        self.assertIsNone(response.data['data'])

    def test_latest_non_member_403(self):
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)


class TempDataIsolationTest(TestCase):
    """is_temp 过滤（BR-8）+ report_result 清临时 secrets（BR-6）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.real_case = UiTestCase.objects.create(project=self.project, name='正式用例',
                                                   created_by=self.user)
        self.temp_case = UiTestCase.objects.create(
            project=self.project, name='_dryrun_s1', is_temp=True, created_by=self.user,
            secrets={'登录密码': 'Admin@123456'})
        TestReport.objects.create(project=self.project, case=self.real_case,
                                  host='https://e.com', status='success')
        self.temp_report = TestReport.objects.create(
            project=self.project, case=self.temp_case, host='https://e.com', status='running')

    def test_case_list_excludes_temp(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.get(f'/api/v1/ui/projects/{self.project.id}/cases/')
        names = [r['name'] for r in response.data['data']['results']]
        self.assertEqual(names, ['正式用例'])
        self.assertEqual(response.data['data']['total'], 1)

    def test_report_list_excludes_temp(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.get(f'/api/v1/ui/projects/{self.project.id}/reports/')
        case_names = [r['case_name'] for r in response.data['data']['results']]
        self.assertNotIn('_dryrun_s1', case_names)
        self.assertEqual(response.data['data']['total'], 1)

    def test_report_result_clears_temp_secrets(self):
        """BR-6：试跑终态回传后临时用例 secrets 清空（结束即弃）"""
        import hashlib
        from django.utils import timezone
        from apps.core.models import ApiToken
        raw = 'tok-dryrun'
        ApiToken.objects.create(
            token_hash=hashlib.sha256(raw.encode()).hexdigest(), project=self.project,
            subsystem='ui', is_active=True,
            expired_at=timezone.now() + timezone.timedelta(days=90))
        token_client = APIClient()
        token_client.defaults['HTTP_X_CLIENT_TOKEN'] = raw
        response = token_client.post(
            f'/api/v1/ui/client/runs/{self.temp_report.id}/result/',
            {'total': 1, 'passed': 1, 'failed': 0}, format='json')
        self.assertEqual(response.status_code, 200)
        self.temp_case.refresh_from_db()
        self.assertEqual(self.temp_case.secrets, {})
