"""#53 Token 生命周期（ui_auto 侧）：run 进终态即时吊销绑定 Token；
敏感端点（secrets / storage-state）校验 Token 绑定活跃 run；
兼容性——report_result 主回传通道不受吊销影响（回传完成后才进终态）；
前置 run / 试跑 run 的执行临时 Token 同带 run_id 绑定（终态吊销全覆盖）。"""
import shutil
from pathlib import Path
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import ApiToken, Project
from apps.core.token_service import generate_token, verify_token
from apps.ui_auto.models import AuthProfile, RecordSession, RecordStep
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import executor
from apps.ui_auto.services.pre_case_runner import run_with_pre_cases

HOST = 'https://example.com'
RUNNER = 'apps.ui_auto.services.pre_case_runner'


class TerminalRevokeTest(TestCase):
    """ExecutionService.transition_status 进终态 → 即时吊销随该 run 签发的 Token。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='C1', created_by=self.user)
        self.report = ExecutionService.create_run(self.case.id, HOST)
        self.raw = generate_token(self.project.id, subsystem='ui',
                                  deactivate_existing=False, run_id=self.report.id)

    def test_running_transition_keeps_token(self):
        """非终态（queued → running）不吊销：执行全程 secrets/storage-state 依赖该 Token"""
        self.assertIsNotNone(verify_token(self.raw))
        ExecutionService.transition_status(self.report.id, 'running')
        self.assertIsNotNone(verify_token(self.raw))

    def test_terminal_transition_revokes_immediately(self):
        """进终态（success）→ 绑定 Token 立即失效"""
        ExecutionService.transition_status(self.report.id, 'running')
        ExecutionService.transition_status(self.report.id, 'success')
        self.assertIsNone(verify_token(self.raw))
        self.assertFalse(ApiToken.objects.get(run_id=self.report.id).is_active)

    def test_failed_and_timeout_also_revoke(self):
        for terminal in ('failed', 'timeout'):
            report = ExecutionService.create_run(
                UiTestCase.objects.create(
                    project=self.project, name=f'C-{terminal}', created_by=self.user).id,
                HOST)
            raw = generate_token(self.project.id, subsystem='ui',
                                 deactivate_existing=False, run_id=report.id)
            ExecutionService.transition_status(report.id, 'running')
            ExecutionService.transition_status(report.id, terminal)
            self.assertIsNone(verify_token(raw), f'{terminal} 未吊销')

    def test_blocked_also_revokes(self):
        """blocked（前置未过）同为终态：queued → blocked 直接吊销"""
        ExecutionService.transition_status(self.report.id, 'blocked')
        self.assertIsNone(verify_token(self.raw))

    def test_other_tokens_untouched(self):
        """只吊销本 run 绑定 Token：其他 run 的临时 Token 与项目长期 Token 不受影响"""
        # 长期 Token 滚动签发会置失效同项目全部活跃 Token，必须先铸
        raw_long = generate_token(self.project.id, subsystem='ui')
        raw_main = generate_token(self.project.id, subsystem='ui',
                                  deactivate_existing=False, run_id=self.report.id)
        other_report = ExecutionService.create_run(
            UiTestCase.objects.create(project=self.project, name='C2',
                                      created_by=self.user).id, HOST)
        raw_other = generate_token(self.project.id, subsystem='ui',
                                   deactivate_existing=False, run_id=other_report.id)
        ExecutionService.transition_status(self.report.id, 'running')
        ExecutionService.transition_status(self.report.id, 'success')
        self.assertIsNone(verify_token(raw_main))
        self.assertIsNotNone(verify_token(raw_other))
        self.assertIsNotNone(verify_token(raw_long))


class SensitiveEndpointRunBindingTest(TestCase):
    """secrets / storage-state：run 绑定 Token 仅在绑定 run 活跃（queued/running）时放行。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='C1', created_by=self.user,
            secrets={'登录密码': 'Admin@123456'})
        self.profile = AuthProfile.objects.create(
            project=self.project, host=HOST, name='admin', is_default=True,
            storage_state={'cookies': [{'name': 'sid', 'value': 'v'}], 'origins': []},
            last_refreshed_at=timezone.now())
        self.report = ExecutionService.create_run(self.case.id, HOST)
        ExecutionService.transition_status(self.report.id, 'running')
        self.raw = generate_token(self.project.id, subsystem='ui',
                                  deactivate_existing=False, run_id=self.report.id)
        self.client = APIClient()
        self.client.defaults['HTTP_X_CLIENT_TOKEN'] = self.raw
        self.secrets_url = f'/api/v1/ui/client/cases/{self.case.id}/secrets/'
        self.storage_url = f'/api/v1/ui/client/auth-profiles/{self.profile.id}/storage-state/'

    def _set_report_status(self, status):
        """直接改库置状态（绕过 transition_status，隔离吊销逻辑单测端点校验）。"""
        TestReport.objects.filter(id=self.report.id).update(
            status=status, finished_at=timezone.now())

    def test_bound_token_active_run_200(self):
        """执行中（running）：secrets 与 storage-state 正常放行"""
        res = self.client.get(self.secrets_url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['data']['secrets'], {'登录密码': 'Admin@123456'})
        res = self.client.get(self.storage_url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['data']['storage_state']['cookies'][0]['name'], 'sid')

    def test_bound_token_queued_run_200(self):
        """queued（客户端已拉起、状态尚未推进）同样算活跃，不误伤执行窗口"""
        self._set_report_status('queued')
        self.assertEqual(self.client.get(self.secrets_url).status_code, 200)
        self.assertEqual(self.client.get(self.storage_url).status_code, 200)

    def test_bound_token_terminal_run_403(self):
        """绑定 run 已终态（Token 尚未被吊销的窗口）→ 敏感端点 403"""
        self._set_report_status('success')
        self.assertEqual(self.client.get(self.secrets_url).status_code, 403)
        self.assertEqual(self.client.get(self.storage_url).status_code, 403)

    def test_bound_token_missing_run_403(self):
        """绑定 run 不存在（记录被清理）→ 403"""
        raw = generate_token(self.project.id, subsystem='ui',
                             deactivate_existing=False, run_id=99999)
        client = APIClient()
        client.defaults['HTTP_X_CLIENT_TOKEN'] = raw
        self.assertEqual(client.get(self.secrets_url).status_code, 403)
        self.assertEqual(client.get(self.storage_url).status_code, 403)

    def test_unbound_long_token_unaffected(self):
        """未绑定 run 的长期 Token（客户端下载通道）不受活跃 run 校验限制"""
        raw_long = generate_token(self.project.id, subsystem='ui')
        client = APIClient()
        client.defaults['HTTP_X_CLIENT_TOKEN'] = raw_long
        self.assertEqual(client.get(self.secrets_url).status_code, 200)
        self.assertEqual(client.get(self.storage_url).status_code, 200)

    def test_expired_token_401(self):
        """过期 Token 认证层拒访（平台口径：无 Token 头 → 401；无效/过期 → DRF 403）"""
        ApiToken.objects.filter(run_id=self.report.id).update(
            expired_at=timezone.now() - timezone.timedelta(minutes=1))
        self.assertEqual(self.client.get(self.secrets_url).status_code, 403)


class ReportResultChannelCompatTest(TestCase):
    """兼容性硬约束：report_result 主回传通道不因吊销断掉（回传完成后才进终态）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='C1', created_by=self.user)
        self.report = ExecutionService.create_run(self.case.id, HOST)
        ExecutionService.transition_status(self.report.id, 'running')
        self.raw = generate_token(self.project.id, subsystem='ui',
                                  deactivate_existing=False, run_id=self.report.id)
        self.client = APIClient()
        self.client.defaults['HTTP_X_CLIENT_TOKEN'] = self.raw

    def test_report_result_ok_then_token_dead(self):
        """绑定 Token 回传成功（200）；回传进终态后同一 Token 即失效（认证层拒访 403）"""
        res = self.client.post(f'/api/v1/ui/client/runs/{self.report.id}/result/',
                               {'total': 1, 'passed': 1, 'failed': 0}, format='json')
        self.assertEqual(res.status_code, 200)
        self.report.refresh_from_db()
        self.assertEqual(self.report.status, 'success')
        self.assertFalse(ApiToken.objects.get(run_id=self.report.id).is_active)
        res = self.client.get(f'/api/v1/ui/client/cases/{self.case.id}/secrets/')
        self.assertEqual(res.status_code, 403)


class PreRunTokenBindingTest(TestCase):
    """前置 run 的执行临时 Token 绑定前置 run_id：终态即时吊销覆盖前置链。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.pre = UiTestCase.objects.create(
            project=self.project, name='公共登录', created_by=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='本用例', pre_cases=[self.pre.id],
            created_by=self.user)

    def test_pre_run_token_bound_and_revoked_on_terminal(self):
        """前置 run 铸 Token 绑定其 run_id；该 run 经状态机进终态后 Token 即时吊销"""
        main_report = ExecutionService.create_run(self.case.id, HOST, created_by=self.user)
        captured = {}

        def fake_enqueue(run_id, case_id, host, **kwargs):
            captured['pre_run_id'] = run_id
            # update 直写终态不经状态机钩子：先验证绑定成立，再走真实状态机验证吊销
            TestReport.objects.filter(id=run_id).update(
                status='success', finished_at=timezone.now())

        with patch(f'{RUNNER}.executor.enqueue', side_effect=fake_enqueue), \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0):
            result = run_with_pre_cases(
                self.case, HOST, self.user, Mock(return_value=main_report))

        pre_run_id = result.pre_runs[0]['run_id']
        self.assertEqual(pre_run_id, captured['pre_run_id'])
        token = ApiToken.objects.get(run_id=pre_run_id)
        self.assertTrue(token.is_active)
        # 走真实状态机进终态 → revoke_tokens_by_run 覆盖前置 run 绑定 Token
        TestReport.objects.filter(id=pre_run_id).update(status='running', finished_at=None)
        ExecutionService.transition_status(pre_run_id, 'success')
        self.assertFalse(ApiToken.objects.get(run_id=pre_run_id).is_active)


class DryRunTokenBindingTest(TestCase):
    """试跑（dry-run）铸 Token 绑定试跑 run_id：终态即时吊销覆盖试跑通道。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host=HOST, status='stopped',
            mode='manual', created_by=self.user)
        RecordStep.objects.create(session=self.session, seq=1, action='open', value=HOST)
        self.client.force_authenticate(user=self.user)
        self.client_dir = Path(settings.CLIENT_ROOT) / f'client_{self.project.id}'

    def tearDown(self):
        shutil.rmtree(self.client_dir, ignore_errors=True)

    @patch.object(executor, 'enqueue')
    def test_dry_run_token_bound_and_revoked_on_terminal(self, mock_enqueue):
        """试跑触发铸 Token 绑定本次 run_id；run 进终态后 Token 即时吊销"""
        response = self.client.post(
            f'/api/v1/ui/record-sessions/{self.session.id}/dry-run/', {}, format='json')
        self.assertEqual(response.status_code, 202)
        run_id = response.data['data']['run_id']
        mock_enqueue.assert_called_once()
        token = ApiToken.objects.get(run_id=run_id)
        self.assertTrue(token.is_active)
        ExecutionService.transition_status(run_id, 'running')
        ExecutionService.transition_status(run_id, 'success')
        self.assertFalse(ApiToken.objects.get(run_id=run_id).is_active)
