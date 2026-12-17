import uuid
"""US-RECORD-05：服务端录制前置链（原地执行声明前置用例后再开录）。

覆盖：模型/迁移默认值与状态机、创建会话 pre_cases 校验族与「录制形态」过滤、
Agent 前置下发（preparing）、rerecord 继承、preparing/prep_failed 序列化（prep_progress 白名单）、
prep-retry 门禁、stop 中止预备、worker 预备链成功/失败留痕/链变量/超时/成功不录前置步骤、
dry-run 临时用例带 pre_cases（不写回）、is_pre_recordable 候选口径、无前置零回归。
WP1：本地前置改调共享步骤语义（声明式 extract_var、chain 空值不覆盖、生成端与共享核
同输入对拍、共享模块随 client ZIP 下发且无 Django 依赖）。
"""
import ast
import shutil
import tempfile
import threading
import time
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import (
    Agent, RecordSession, RecordStep, TestCase as UiTestCase, TestReport,
)
from apps.ui_auto.serializers import RecordSessionSerializer, TestCaseSerializer
from apps.ui_auto.services.debug_interpreter import StepContext, _paced_wait, step_payload
from apps.ui_auto.services.recorder_service import (
    RecordSessionService, build_pre_case_snapshot, steps_fingerprint)
from apps.ui_auto.services.script_generator import EXTRACTABLE_ACTIONS, ScriptGenerator
from client_runtime.public import step_executor

_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_record05_')
HOST = 'https://example.com'

def _op() -> str:
    """#128 D1 批二：每个创建/重录请求携带唯一 operation_id（D-3 无 id 400）。"""
    return str(uuid.uuid4())

PRE_HOST = 'https://pre.example.com'


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


def _make_mock_playwright(mock_sync_playwright, url=PRE_HOST):
    """组装 sync_playwright().start() → chromium.launch → new_context → new_page 链。"""
    mock_pw = MagicMock()
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_page.url = f'{url}/login'
    mock_page.screenshot.return_value = b'failshot'
    mock_sync_playwright.return_value.start.return_value = mock_pw
    mock_pw.chromium.launch.return_value = mock_browser
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page
    return mock_pw, mock_browser, mock_context, mock_page


def _make_recordable_pre(project, user, name='前置登录', host=PRE_HOST, steps=None):
    """录制形态前置：用例 + 来源录制会话（有步骤）。"""
    pre = UiTestCase.objects.create(project=project, name=name, created_by=user)
    source = RecordSession.objects.create(
        project=project, name=f'{name}-来源', host=host, status='stopped',
        bound_case=pre, created_by=user)
    for seq, data in enumerate(steps or [{'action': 'click', 'method': 'css selector',
                                          'value': '#login'}], start=1):
        RecordStep.objects.create(session=source, seq=seq, **data)
    return pre, source


class RecordPreChainModelApiTest(TestCase):
    """创建/序列化/rerecord：契约字段与校验族。"""

    def setUp(self):
        self.api = APIClient()
        self.user = User.objects.create_user(username='u1', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.api.force_authenticate(self.user)
        self.url = f'/api/v1/ui/projects/{self.project.id}/record-sessions/'
        self.pre, self.pre_source = _make_recordable_pre(self.project, self.user)

    # ---------- 模型默认值 / 状态机 ----------

    def test_model_defaults_and_status_choices(self):
        """新字段默认 list/dict；STATUS_CHOICES 含 preparing/prep_failed。"""
        session = RecordSession.objects.create(
            project=self.project, name='S', created_by=self.user)
        self.assertEqual(session.pre_cases, [])
        self.assertEqual(session.pre_chain_vars, {})
        self.assertEqual(session.prep_state, {})
        statuses = dict(RecordSession.STATUS_CHOICES)
        self.assertEqual(statuses['preparing'], '预备中')
        self.assertEqual(statuses['prep_failed'], '预备失败')

    # ---------- 创建 ----------

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_with_pre_cases_enters_preparing(self, mock_start):
        mock_start.return_value = True
        res = self.api.post(self.url, {'operation_id': _op(),
            'name': '带前置录制', 'host': HOST, 'pre_cases': [self.pre.id],
        }, format='json')
        self.assertEqual(res.status_code, 201, res.json())
        self.assertEqual(res.data['data']['status'], 'preparing')
        self.assertEqual(res.data['data']['pre_cases'], [self.pre.id])
        self.assertEqual(res.data['data']['prep_progress']['total'], 1)
        self.assertIsNone(res.data['data']['prep_progress']['error'])
        self.assertEqual(res.data['data']['pre_case_items'][0]['id'], self.pre.id)
        self.assertEqual(
            res.data['data']['pre_case_items'][0]['name'], '前置登录')
        session = RecordSession.objects.get(id=res.data['data']['id'])
        self.assertEqual(session.pre_cases, [self.pre.id])

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_with_pre_cases_writes_snapshot(self, mock_start):
        """H5：绑定时写来源快照（来源会话/步骤数/指纹）。"""
        mock_start.return_value = True
        res = self.api.post(self.url, {'operation_id': _op(),
            'name': '带前置快照', 'host': HOST, 'pre_cases': [self.pre.id],
        }, format='json')
        self.assertEqual(res.status_code, 201, res.json())
        session = RecordSession.objects.get(id=res.data['data']['id'])
        entry = session.pre_case_snapshot[str(self.pre.id)]
        self.assertEqual(entry['source_session_id'], self.pre_source.id)
        self.assertEqual(entry['step_count'], 1)
        self.assertEqual(entry['steps_fingerprint'], steps_fingerprint(
            self.pre_source.steps.all().order_by('seq')))

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_ai_with_pre_cases_enters_preparing(self, mock_start):
        """AI 录制与 manual 同权：带前置同样先预备（此前用例名声称同权但只测 manual）。"""
        mock_start.return_value = True
        res = self.api.post(self.url, {'operation_id': _op(),
            'name': 'AI带前置', 'host': HOST, 'mode': 'ai',
            'pre_cases': [self.pre.id],
        }, format='json')
        self.assertEqual(res.status_code, 201, res.json())
        self.assertEqual(res.data['data']['status'], 'preparing')
        self.assertEqual(res.data['data']['pre_cases'], [self.pre.id])

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_without_pre_cases_stays_recording(self, mock_start):
        """无前置零回归：status=recording、pre_cases=[]。"""
        mock_start.return_value = True
        res = self.api.post(self.url, {'operation_id': _op(), 'name': '普通录制', 'host': HOST}, format='json')
        self.assertEqual(res.status_code, 201, res.json())
        self.assertEqual(res.data['data']['status'], 'recording')
        self.assertEqual(res.data['data']['pre_cases'], [])
        self.assertEqual(res.data['data']['prep_progress'], {
            'current_index': 0, 'current_case_id': None, 'current_case_name': '',
            'completed': [], 'total': 0, 'estimated_ms': None, 'error': None,
            'drift': None,
        })

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_rejects_script_shaped_pre_case(self, mock_start):
        """无来源会话的脚本用例不能作为录制前置（400 中文说明，不落会话）。"""
        script_case = UiTestCase.objects.create(
            project=self.project, name='脚本用例', script_name='x.py', created_by=self.user)
        res = self.api.post(self.url, {'operation_id': _op(),
            'name': '非法前置', 'host': HOST, 'pre_cases': [script_case.id],
        }, format='json')
        self.assertEqual(res.status_code, 400, res.json())
        self.assertIn('不是录制形态用例', res.data['message'])
        mock_start.assert_not_called()
        self.assertFalse(RecordSession.objects.filter(name='非法前置').exists())

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_rejects_source_session_without_steps(self, mock_start):
        """有来源会话但无步骤 → 同样不是可回放的录制前置。"""
        empty_pre = UiTestCase.objects.create(
            project=self.project, name='空会话前置', created_by=self.user)
        RecordSession.objects.create(
            project=self.project, name='空来源', host=PRE_HOST, status='stopped',
            bound_case=empty_pre, created_by=self.user)
        res = self.api.post(self.url, {'operation_id': _op(),
            'name': '空步骤前置', 'host': HOST, 'pre_cases': [empty_pre.id],
        }, format='json')
        self.assertEqual(res.status_code, 400, res.json())
        self.assertIn('不是录制形态用例', res.data['message'])

    @patch('apps.ui_auto.recorder_views.AGENT_PRE_CHAIN_ENABLED', True)
    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    @patch('apps.ui_auto.services.agent_service.start_agent_session')
    def test_create_agent_with_pre_cases_dispatches_to_agent(
            self, mock_dispatch, mock_start):
        """开通路径（门禁默认关闭，任务书 0.2）：Agent 录制 + 前置 → 走 Agent 前置协调。"""
        mock_dispatch.return_value = {'request_seq': 17}
        agent = Agent.objects.create(
            project=self.project, user=self.user, name='A1', status='online')
        res = self.api.post(self.url, {'operation_id': _op(),
            'name': 'Agent前置', 'host': HOST, 'agent': agent.id,
            'pre_cases': [self.pre.id],
        }, format='json')
        self.assertEqual(res.status_code, 201, res.json())
        data = res.data['data']
        self.assertEqual(data['status'], 'preparing')
        self.assertEqual(data['agent'], agent.id)
        self.assertEqual(data['pre_cases'], [self.pre.id])
        self.assertEqual(data['request_seq'], 17)
        mock_dispatch.assert_called_once()
        self.assertEqual(mock_dispatch.call_args.args[0].id, agent.id)
        self.assertEqual(mock_dispatch.call_args.args[1].id, data['id'])
        mock_start.assert_not_called()

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_pre_cases_validation_family(self, mock_start):
        """校验族沿用 _validate_pre_cases：不存在/跨项目 → 400 逐字文案。"""
        other_project = Project.objects.create(name='P2', owner=self.user)
        outsider, _ = _make_recordable_pre(other_project, self.user, name='外项目')
        res = self.api.post(self.url, {'operation_id': _op(),
            'name': '跨项目', 'host': HOST, 'pre_cases': [outsider.id],
        }, format='json')
        self.assertEqual(res.status_code, 400, res.json())
        self.assertEqual(res.data['message'],
                         f'前置用例 {outsider.id} 不存在或不属于本项目')

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_start_failure_marks_prep_failed(self, mock_start):
        """前置链会话浏览器启动失败 → 500 且 prep_failed（前端可 prep-retry）。"""
        mock_start.return_value = False
        res = self.api.post(self.url, {'operation_id': _op(),
            'name': '启动失败', 'host': HOST, 'pre_cases': [self.pre.id],
        }, format='json')
        self.assertEqual(res.status_code, 500, res.json())
        self.assertEqual(res.data['data']['status'], 'prep_failed')
        self.assertTrue(res.data['data']['prep_progress']['error']['error'])

    # ---------- 序列化 ----------

    def test_session_serializer_prep_progress_whitelist(self):
        """prep_progress 只透出白名单错误字段；prep_state 本身不回显。"""
        session = RecordSession.objects.create(
            project=self.project, name='S', status='prep_failed',
            pre_cases=[self.pre.id], pre_chain_vars={'user': 'u_123'},
            prep_state={
                'current_index': 0, 'current_case_id': self.pre.id,
                'current_case_name': '前置登录', 'completed': [],
                'total': 1, 'estimated_ms': 3000,
                'error': {
                    'case_id': self.pre.id, 'case_name': '前置登录',
                    'step_seq': 2, 'step_action': 'input',
                    'error': '定位失败',
                    'screenshot': 'data:image/jpeg;base64,xxx',
                    'storage_state': {'cookies': [{'value': 'SECRET'}]},
                    'secret': 'p@ss',
                },
            }, created_by=self.user)
        data = RecordSessionSerializer(session).data
        self.assertNotIn('prep_state', data)
        self.assertEqual(data['pre_chain_vars'], {'user': 'u_123'})
        progress = data['prep_progress']
        self.assertEqual(progress['total'], 1)
        self.assertEqual(progress['estimated_ms'], 3000)
        self.assertEqual(progress['error'], {
            'case_id': self.pre.id, 'case_name': '前置登录',
            'step_seq': 2, 'step_action': 'input',
            'error': '定位失败', 'screenshot': 'data:image/jpeg;base64,xxx',
        })

    def test_session_serializer_pre_case_items_duration(self):
        """pre_case_items 耗时与 success_duration_map 同口径（最近成功报告）。"""
        now = timezone.now()
        TestReport.objects.create(
            project=self.project, case=self.pre, host=PRE_HOST, status='success',
            started_at=now - timedelta(seconds=2), finished_at=now)
        session = RecordSession.objects.create(
            project=self.project, name='S', pre_cases=[self.pre.id], created_by=self.user)
        item = RecordSessionSerializer(session).data['pre_case_items'][0]
        self.assertEqual(item['id'], self.pre.id)
        self.assertEqual(item['name'], '前置登录')
        self.assertGreaterEqual(item['last_duration_ms'], 1900)

    def test_testcase_is_pre_recordable(self):
        """is_pre_recordable：有来源会话且有步骤=True；空步骤/无来源=False。"""
        self.assertTrue(TestCaseSerializer(self.pre).data['is_pre_recordable'])
        plain = UiTestCase.objects.create(
            project=self.project, name='普通用例', created_by=self.user)
        self.assertFalse(TestCaseSerializer(plain).data['is_pre_recordable'])
        empty_pre = UiTestCase.objects.create(
            project=self.project, name='空会话', created_by=self.user)
        RecordSession.objects.create(
            project=self.project, name='空来源', bound_case=empty_pre, created_by=self.user)
        self.assertFalse(TestCaseSerializer(empty_pre).data['is_pre_recordable'])

    def test_case_list_is_pre_recordable_annotation(self):
        """用例列表：is_pre_recordable 由注解直出（候选过滤数据源），普通用例为 False。"""
        plain = UiTestCase.objects.create(
            project=self.project, name='脚本用例', script_name='x.py', created_by=self.user)
        res = self.api.get(f'/api/v1/ui/projects/{self.project.id}/cases/')
        self.assertEqual(res.status_code, 200, res.json())
        rows = {row['id']: row for row in res.data['data']['results']}
        self.assertTrue(rows[self.pre.id]['is_pre_recordable'])
        self.assertFalse(rows[plain.id]['is_pre_recordable'])

    # ---------- rerecord ----------

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_rerecord_inherits_pre_cases_and_preparing(self, mock_start):
        mock_start.return_value = True
        case = UiTestCase.objects.create(
            project=self.project, name='主用例', pre_cases=[self.pre.id],
            created_by=self.user)
        res = self.api.post(f'/api/v1/ui/cases/{case.id}/rerecord/',
                            {'operation_id': _op(), 'host': HOST}, format='json')
        self.assertEqual(res.status_code, 201, res.json())
        self.assertEqual(res.data['data']['status'], 'preparing')
        self.assertEqual(res.data['data']['pre_cases'], [self.pre.id])
        session = RecordSession.objects.get(id=res.data['data']['id'])
        self.assertEqual(session.bound_case_id, case.id)
        self.assertEqual(
            session.pre_case_snapshot[str(self.pre.id)]['source_session_id'],
            self.pre_source.id)

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_rerecord_without_pre_cases_stays_recording(self, mock_start):
        mock_start.return_value = True
        case = UiTestCase.objects.create(
            project=self.project, name='主用例2', created_by=self.user)
        res = self.api.post(f'/api/v1/ui/cases/{case.id}/rerecord/',
                            {'operation_id': _op(), 'host': HOST}, format='json')
        self.assertEqual(res.status_code, 201, res.json())
        self.assertEqual(res.data['data']['status'], 'recording')
        self.assertEqual(res.data['data']['pre_cases'], [])


class PrepRetryAndStopApiTest(TestCase):
    """prep-retry 门禁 + stop 中止预备。"""

    def setUp(self):
        self.api = APIClient()
        self.user = User.objects.create_user(username='u2', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.api.force_authenticate(self.user)
        self.pre, _ = _make_recordable_pre(self.project, self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host=HOST, status='prep_failed',
            pre_cases=[self.pre.id], created_by=self.user,
            prep_state={'current_index': 0, 'total': 1, 'completed': [],
                        'error': {'error': 'boom'}},
            pre_chain_vars={'user': 'stale'})
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/prep-retry/'

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_retry_from_prep_failed_restarts_chain(self, mock_start):
        mock_start.return_value = True
        res = self.api.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        self.assertEqual(res.data['message'], '已重新开始前置预备')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')
        # WP3：认领不再整字段重置 prep_state（旧 attempt/失败留痕留存到新 attempt 建立），
        # 只清链变量；无 attempt 的旧会话由 start_session 内建新 attempt 覆盖留痕
        self.assertEqual(self.session.pre_chain_vars, {})
        self.assertEqual(self.session.prep_state.get('error'), {'error': 'boom'})
        mock_start.assert_called_once_with(self.session.id)

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_retry_while_preparing_409(self, mock_start):
        self.session.status = 'preparing'
        self.session.save(update_fields=['status'])
        res = self.api.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(res.status_code, 409, res.json())
        mock_start.assert_not_called()

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_retry_wrong_state_400(self, mock_start):
        """M7 拍板：stopped 维持拒绝，文案引导重新录制。"""
        self.session.status = 'stopped'
        self.session.save(update_fields=['status'])
        res = self.api.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(res.status_code, 400, res.json())
        self.assertIn('请从用例管理重新录制发起', res.data['message'])
        mock_start.assert_not_called()

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_retry_other_state_400(self, mock_start):
        self.session.status = 'generated'
        self.session.save(update_fields=['status'])
        res = self.api.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(res.status_code, 400, res.json())
        self.assertIn('仅预备失败可重试', res.data['message'])
        mock_start.assert_not_called()

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_retry_start_failure_marks_prep_failed(self, mock_start):
        mock_start.return_value = False
        res = self.api.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(res.status_code, 500, res.json())
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')
        self.assertTrue(self.session.prep_state['error']['error'])

    def test_stop_preparing_aborts_to_prep_failed(self):
        """preparing 中停止 → 服务层收口 prep_failed（原因=用户中止），不置 stopped。"""
        self.session.status = 'preparing'
        self.session.prep_state = {'current_index': 0, 'total': 1, 'completed': [],
                                   'estimated_ms': 1000}
        self.session.save(update_fields=['status', 'prep_state'])
        service = RecordSessionService()

        def fake_stop(session_id):
            RecordSession.objects.filter(id=session_id).update(
                status='prep_failed',
                prep_state={'current_index': 0, 'total': 1, 'completed': [],
                            'estimated_ms': 1000,
                            'error': {'error': '用户中止前置预备'}})
            return True

        with patch.object(service, 'stop_session', side_effect=fake_stop), \
                patch('apps.ui_auto.recorder_views.recorder_service', service):
            res = self.api.post(
                f'/api/v1/ui/record-sessions/{self.session.id}/stop/', {}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        self.assertEqual(res.data['message'], '已中止前置预备')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')
        self.assertNotEqual(self.session.status, 'stopped')

    def test_stop_preparing_ai_skips_element_matching(self):
        """AI 会话中止预备不触发停录后的元素匹配（录制裁剪尚未开始）。"""
        self.session.status = 'preparing'
        self.session.mode = 'ai'
        self.session.save(update_fields=['status', 'mode'])
        service = RecordSessionService()

        def fake_stop(session_id):
            RecordSession.objects.filter(id=session_id).update(
                status='prep_failed',
                prep_state={'error': {'error': '用户中止前置预备'}})
            return True

        with patch.object(service, 'stop_session', side_effect=fake_stop), \
                patch('apps.ui_auto.recorder_views.recorder_service', service), \
                patch('apps.ui_auto.recorder_views.ElementMatcher.match_session_steps') as mock_match:
            res = self.api.post(
                f'/api/v1/ui/record-sessions/{self.session.id}/stop/', {}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        mock_match.assert_not_called()

    def test_stop_stopped_400(self):
        self.session.status = 'stopped'
        self.session.save(update_fields=['status'])
        res = self.api.post(
            f'/api/v1/ui/record-sessions/{self.session.id}/stop/', {}, format='json')
        self.assertEqual(res.status_code, 400, res.json())


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class DryRunPreCasesTest(TestCase):
    """dry-run：临时用例内存带会话 pre_cases；不写回、无前置零回归。"""

    def setUp(self):
        self.api = APIClient()
        self.user = User.objects.create_user(username='u3', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.api.force_authenticate(self.user)
        self.pre, _ = _make_recordable_pre(self.project, self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host=HOST, status='stopped',
            pre_cases=[self.pre.id], created_by=self.user)
        RecordStep.objects.create(session=self.session, seq=1, action='open', value=HOST)
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/dry-run/'

    def tearDown(self):
        shutil.rmtree(f'{_TEST_CLIENT_ROOT}/client_{self.project.id}', ignore_errors=True)

    @patch('apps.ui_auto.recorder_views.pre_case_runner.run_with_pre_cases')
    def test_dry_run_temp_case_carries_session_pre_cases(self, mock_run):
        from unittest.mock import Mock
        mock_run.return_value = Mock(status='queued', id=101)
        res = self.api.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(res.status_code, 202, res.json())
        case_arg = mock_run.call_args[0][0]
        self.assertTrue(case_arg.is_temp)
        self.assertEqual(case_arg.pre_cases, [self.pre.id])
        # 不写回临时用例库
        case_arg.refresh_from_db()
        self.assertEqual(case_arg.pre_cases, [])
        # 会话声明保持原值
        self.session.refresh_from_db()
        self.assertEqual(self.session.pre_cases, [self.pre.id])

    @patch('apps.ui_auto.recorder_views.pre_case_runner.run_with_pre_cases')
    def test_dry_run_without_pre_cases_zero_regression(self, mock_run):
        from unittest.mock import Mock
        self.session.pre_cases = []
        self.session.save(update_fields=['pre_cases'])
        mock_run.return_value = Mock(status='queued', id=102)
        res = self.api.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(res.status_code, 202, res.json())
        case_arg = mock_run.call_args[0][0]
        self.assertEqual(case_arg.pre_cases, [])


class PreChainWorkerTest(TransactionTestCase):
    """worker 预备链：成功开录不录前置步 / 失败留痕 / 中止 / 超时 / 链变量。"""

    def setUp(self):
        self.user = User.objects.create_user(username='u4', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.pre, self.pre_source = _make_recordable_pre(
            self.project, self.user,
            steps=[
                {'action': 'click', 'method': 'css selector', 'value': '#login'},
                {'action': 'input', 'method': 'css selector', 'value': '#user',
                 'input_value': '{{chain.user}}'},
            ])
        self.session = RecordSession.objects.create(
            project=self.project, name='录制', host=HOST, status='preparing',
            pre_cases=[self.pre.id], created_by=self.user)
        self.service = RecordSessionService()

    def tearDown(self):
        with self.service._lock:
            self.service._browsers.clear()

    def _wait_status(self, statuses, timeout=20):
        deadline = time.time() + timeout
        status = None
        while time.time() < deadline:
            status = (RecordSession.objects.filter(id=self.session.id)
                      .values_list('status', flat=True).first())
            if status in statuses:
                return status
            time.sleep(0.1)
        return status

    def test_success_arms_recording_without_pre_steps(self):
        with patch('apps.ui_auto.services.recorder_service.sync_playwright') as mock_pw, \
                patch('client_runtime.public.tools.find_element') as mock_find, \
                patch.object(RecordSessionService, '_kill_stale_processes'):
            _, mock_browser, mock_context, mock_page = _make_mock_playwright(
                mock_pw, url=PRE_HOST)
            locator = MagicMock(name='locator')
            mock_find.return_value = locator

            self.assertTrue(self.service.start_session(self.session.id))
            self.assertEqual(self._wait_status(('recording', 'prep_failed')), 'recording')
            worker = self.service.get_browser(self.session.id)['thread']

            self.session.refresh_from_db()
            self.assertEqual(self.session.status, 'recording')
            self.assertEqual(self.session.prep_state['completed'], [self.pre.id])
            self.assertIsNone(self.session.prep_state['error'])
            # 链变量：共享核渲染 input_value 占位后生成 unique_id 并落库
            rendered_input = locator.fill.call_args[0][0]
            self.assertTrue(rendered_input.startswith('user_'))
            self.assertEqual(self.session.pre_chain_vars['user'], rendered_input)
            locator.click.assert_called_once_with()
            # 导航到前置来源 host；不在链后二次导航主 host
            self.assertEqual(mock_page.goto.call_args_list[0].args[0], PRE_HOST)
            self.assertEqual(len(mock_page.goto.call_args_list), 1)
            # recorder.js 在前置链之后注入（context + 当前页）
            init_scripts = [c.args[0] for c in mock_context.add_init_script.call_args_list]
            self.assertTrue(any('saveStep' in s for s in init_scripts))
            self.assertTrue(any('saveStep' in c.args[0]
                                for c in mock_page.evaluate.call_args_list))
            # 录制流不含前置步骤
            self.assertEqual(RecordStep.objects.filter(session=self.session).count(), 0)

            self.service.stop_session(self.session.id)
            worker.join(timeout=5)
            mock_browser.close.assert_called()

    def test_failure_leaves_trace_and_cleans_mapping(self):
        with patch('apps.ui_auto.services.recorder_service.sync_playwright') as mock_pw, \
                patch('client_runtime.public.tools.find_element',
                      side_effect=RuntimeError('元素定位失败')), \
                patch.object(RecordSessionService, '_kill_stale_processes'):
            _, mock_browser, mock_context, mock_page = _make_mock_playwright(
                mock_pw, url=PRE_HOST)
            self.assertTrue(self.service.start_session(self.session.id))
            thread = self.service.get_browser(self.session.id)['thread']
            self.assertEqual(self._wait_status(('prep_failed', 'recording')), 'prep_failed')
            thread.join(timeout=10)

            self.session.refresh_from_db()
            self.assertEqual(self.session.status, 'prep_failed')
            error = self.session.prep_state['error']
            self.assertEqual(error['case_id'], self.pre.id)
            self.assertEqual(error['case_name'], '前置登录')
            self.assertEqual(error['step_seq'], 1)
            self.assertEqual(error['step_action'], 'click')
            self.assertEqual(error['error'], '元素定位失败')
            self.assertTrue(error['screenshot'].startswith('data:image/jpeg;base64,'))
            # 未注入 recorder.js，浏览器已关、映射已清理
            init_scripts = [c.args[0] for c in mock_context.add_init_script.call_args_list]
            self.assertFalse(any('saveStep' in s for s in init_scripts))
            mock_browser.close.assert_called_once()
            self.assertIsNone(self.service.get_browser(self.session.id))

    def test_stop_event_between_steps_aborts(self):
        with patch('apps.ui_auto.services.recorder_service.sync_playwright') as mock_pw, \
                patch('apps.ui_auto.services.recorder_service.execute_step') as mock_exec, \
                patch.object(RecordSessionService, '_kill_stale_processes'):
            _make_mock_playwright(mock_pw, url=PRE_HOST)
            calls = {'n': 0}

            def fake_execute(ctx, step):
                calls['n'] += 1
                if calls['n'] == 1:
                    self.service._browsers[self.session.id]['stop_event'].set()
                return {'ok': True}

            mock_exec.side_effect = fake_execute
            self.assertTrue(self.service.start_session(self.session.id))
            self.assertEqual(self._wait_status(('prep_failed', 'recording')), 'prep_failed')
            self.session.refresh_from_db()
            self.assertEqual(self.session.prep_state['error']['error'], '用户中止前置预备')

    @override_settings(RECORD_PRE_CHAIN_TIMEOUT_MIN=0, RECORD_PRE_CHAIN_TIMEOUT_EXTRA=0)
    def test_chain_timeout_fails_bounded(self):
        with patch('apps.ui_auto.services.recorder_service.sync_playwright') as mock_pw, \
                patch('apps.ui_auto.services.recorder_service.execute_step') as mock_exec, \
                patch.object(RecordSessionService, '_kill_stale_processes'):
            _make_mock_playwright(mock_pw, url=PRE_HOST)
            mock_exec.return_value = {'ok': True}
            self.assertTrue(self.service.start_session(self.session.id))
            self.assertEqual(self._wait_status(('prep_failed', 'recording')), 'prep_failed')
            self.session.refresh_from_db()
            self.assertIn('超时', self.session.prep_state['error']['error'])
            # 超时留痕指向「即将执行但未执行」的当前步，而不是上一步（曾经错一位）
            self.assertEqual(self.session.prep_state['error']['step_seq'], 1)
            self.assertEqual(self.session.prep_state['error']['step_action'], 'click')
            mock_exec.assert_not_called()

    def test_wait_step_aborts_while_blocked(self):
        """等待/睡眠步按片检查中止信号：不再等整段跑完才收口。"""
        with patch('apps.ui_auto.services.recorder_service.sync_playwright') as mock_pw, \
                patch('apps.ui_auto.services.recorder_service.execute_step') as mock_exec, \
                patch.object(RecordSessionService, '_kill_stale_processes'):
            _make_mock_playwright(mock_pw, url=PRE_HOST)
            mock_exec.side_effect = lambda ctx, step: _paced_wait(ctx, 30)
            threading.Timer(
                0.3, lambda: self.service._browsers[self.session.id]['stop_event'].set()
            ).start()
            started = time.monotonic()
            self.assertTrue(self.service.start_session(self.session.id))
            self.assertEqual(self._wait_status(('prep_failed', 'recording')), 'prep_failed')
            self.assertLess(time.monotonic() - started, 10)
            self.session.refresh_from_db()
            self.assertEqual(self.session.prep_state['error']['error'], '用户中止前置预备')

    def test_stop_while_worker_alive_defers_terminal_state(self):
        """worker 未退出时不抢占写 prep_failed：保留登记，由 worker 收口终态。"""
        stop_event = threading.Event()
        alive = MagicMock()
        alive.is_alive.return_value = True
        with self.service._lock:
            self.service._browsers[self.session.id] = {
                'stop_event': stop_event, 'thread': alive, 'page': MagicMock()}
        with patch.object(RecordSessionService, '_kill_stale_processes'):
            self.assertTrue(self.service.stop_session(self.session.id))
        self.session.refresh_from_db()
        self.assertTrue(stop_event.is_set())
        self.assertEqual(self.session.status, 'preparing')
        self.assertIsNotNone(self.service.get_browser(self.session.id))

    def test_arm_recorder_registers_main_tab_first(self):
        """预备期遗留 page 也接管：主 page 固定 tab_1，遗留页顺延 tab_2..，新 tab 接着编。"""
        main_page = MagicMock()
        extra_page = MagicMock()
        context = MagicMock()
        context.pages = [extra_page, main_page]
        with self.service._lock:
            self.service._browsers[self.session.id] = {'page': None}
        try:
            self.service._arm_recorder(self.session.id, context, main_page, None)
            state = self.service._tab_state[self.session.id]
            self.assertEqual(state['pages'][main_page], 'tab_1')
            self.assertEqual(state['pages'][extra_page], 'tab_2')
            self.assertEqual(state['next_tab'], 3)
        finally:
            with self.service._lock:
                self.service._tab_state.pop(self.session.id, None)

    def test_drift_blocks_chain_before_any_step(self):
        """H5：来源步骤变化 → 整链一步都不执行，prep_failed 带漂移信息。"""
        self.session.pre_case_snapshot = build_pre_case_snapshot(
            self.project.id, [self.pre.id])
        self.session.save(update_fields=['pre_case_snapshot'])
        RecordStep.objects.create(session=self.pre_source, seq=3, action='click',
                                  method='css selector', value='#changed')
        with patch('apps.ui_auto.services.recorder_service.sync_playwright') as mock_pw, \
                patch('apps.ui_auto.services.recorder_service.execute_step') as mock_exec, \
                patch.object(RecordSessionService, '_kill_stale_processes'):
            _make_mock_playwright(mock_pw, url=PRE_HOST)
            self.assertTrue(self.service.start_session(self.session.id))
            self.assertEqual(self._wait_status(('prep_failed', 'recording')), 'prep_failed')
            self.session.refresh_from_db()
            self.assertIn('变更', self.session.prep_state['error']['error'])
            drift = self.session.prep_state['drift']
            self.assertEqual(drift['old_step_count'], 2)
            self.assertEqual(drift['new_step_count'], 3)
            mock_exec.assert_not_called()

    def test_deleted_source_fails_before_any_step(self):
        RecordSession.objects.filter(id=self.pre_source.id).delete()
        with patch('apps.ui_auto.services.recorder_service.sync_playwright') as mock_pw, \
                patch('apps.ui_auto.services.recorder_service.execute_step') as mock_exec, \
                patch.object(RecordSessionService, '_kill_stale_processes'):
            _make_mock_playwright(mock_pw, url=PRE_HOST)
            self.assertTrue(self.service.start_session(self.session.id))
            self.assertEqual(self._wait_status(('prep_failed', 'recording')), 'prep_failed')
            self.session.refresh_from_db()
            self.assertIn('前置来源已删除', self.session.prep_state['error']['error'])
            self.assertTrue(self.session.prep_state['drift']['source_deleted'])
            mock_exec.assert_not_called()

    def test_stop_preparing_without_worker_marks_prep_failed(self):
        """无本地 worker（服务重启/已收口）时停止预备 → prep_failed 用户中止，非 stopped。"""
        with patch.object(RecordSessionService, '_kill_stale_processes'):
            self.service.stop_session(self.session.id)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')
        self.assertEqual(self.session.prep_state['error']['error'], '用户中止前置预备')

    def test_no_pre_cases_keeps_existing_flow(self):
        """无前置零回归：直接 goto 主 host、recording、无 prep_state 进度。"""
        self.session.pre_cases = []
        self.session.status = 'recording'
        self.session.save(update_fields=['pre_cases', 'status'])
        with patch('apps.ui_auto.services.recorder_service.sync_playwright') as mock_pw, \
                patch.object(RecordSessionService, '_kill_stale_processes'):
            _, mock_browser, _, mock_page = _make_mock_playwright(mock_pw, url=HOST)
            self.assertTrue(self.service.start_session(self.session.id))
            mock_page.goto.assert_called_with(HOST, wait_until='networkidle')
            self.session.refresh_from_db()
            self.assertEqual(self.session.status, 'recording')
            self.assertEqual(self.session.prep_state, {})
            self.service.stop_session(self.session.id)
            self.session.refresh_from_db()
            self.assertEqual(self.session.status, 'stopped')
            mock_browser.close.assert_called()


class PrepRetryRaceTest(TestCase):
    """prep-retry 并发/重入门禁：存活 worker 与状态原子认领。"""

    def setUp(self):
        self.api = APIClient()
        self.user = User.objects.create_user(username='u5', password='12345')
        self.project = Project.objects.create(name='P5', owner=self.user)
        self.api.force_authenticate(self.user)
        self.pre, _ = _make_recordable_pre(self.project, self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S5', host=HOST, status='prep_failed',
            pre_cases=[self.pre.id], created_by=self.user)
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/prep-retry/'

    def test_retry_409_when_worker_alive(self):
        from apps.ui_auto.recorder_views import recorder_service
        alive = MagicMock()
        alive.is_alive.return_value = True
        with patch.object(recorder_service, 'get_browser',
                          return_value={'thread': alive}), \
                patch('apps.ui_auto.recorder_views.recorder_service.start_session') as start:
            res = self.api.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(res.status_code, 409, res.json())
        self.assertIn('仍在收尾', res.data['message'])
        start.assert_not_called()
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')

    def test_retry_claim_cas_conflict(self):
        """加载后状态被其他请求改走：条件更新受影响 0 行 → 409，不启动新链。"""
        stale = RecordSession.objects.get(id=self.session.id)
        RecordSession.objects.filter(id=self.session.id).update(status='stopped')
        with patch('apps.ui_auto.recorder_views._get_session_or_err',
                   return_value=(stale, None)), \
                patch('apps.ui_auto.recorder_views.recorder_service.start_session') as start:
            res = self.api.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(res.status_code, 409, res.json())
        self.assertIn('已被其他操作变更', res.data['message'])
        start.assert_not_called()
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'stopped')


class PreSourceConsistencyTest(TestCase):
    """前置来源口径：非进行中会话才可用；脚本名命中时优先锁定该来源。"""

    def setUp(self):
        self.api = APIClient()
        self.user = User.objects.create_user(username='u6', password='12345')
        self.project = Project.objects.create(name='P6', owner=self.user)
        self.api.force_authenticate(self.user)

    def _session_with_step(self, case, status, value):
        session = RecordSession.objects.create(
            project=self.project, name=f'S-{value}', host=PRE_HOST, status=status,
            bound_case=case, created_by=self.user)
        RecordStep.objects.create(session=session, seq=1, action='click',
                                  method='css selector', value=value)
        return session

    def test_live_session_not_recordable(self):
        from apps.ui_auto.services import recorder_service
        case = UiTestCase.objects.create(
            project=self.project, name='进行中', created_by=self.user)
        self._session_with_step(case, 'recording', '#live')
        self.assertNotIn(case.id, recorder_service.pre_recordable_case_ids(
            self.project.id, [case.id]))

    def test_plan_prefers_script_linked_source(self):
        case = UiTestCase.objects.create(
            project=self.project, name='脚本锁定', created_by=self.user)
        saved = self._session_with_step(case, 'stopped', '#saved')
        self._session_with_step(case, 'stopped', '#abandoned')  # 更新但非脚本来源
        session = RecordSession.objects.create(
            project=self.project, name='主', host=HOST, status='preparing',
            pre_cases=[case.id], created_by=self.user)

        for suffix in ('', '_0123456789abcdef0123456789abcdef'):
            with self.subTest(suffix=suffix):
                case.script_name = f'recorded_{saved.id}_{case.id}{suffix}.py'
                case.save(update_fields=['script_name'])
                plan = RecordSessionService().build_pre_chain_plan(session)
                self.assertEqual([s['value'] for s in plan['entries'][0]['steps']], ['#saved'])

    def test_plan_ignores_live_session(self):
        case = UiTestCase.objects.create(
            project=self.project, name='忽略进行中', created_by=self.user)
        self._session_with_step(case, 'stopped', '#saved')
        self._session_with_step(case, 'recording', '#live')
        session = RecordSession.objects.create(
            project=self.project, name='主2', host=HOST, status='preparing',
            pre_cases=[case.id], created_by=self.user)

        plan = RecordSessionService().build_pre_chain_plan(session)

        self.assertEqual([s['value'] for s in plan['entries'][0]['steps']], ['#saved'])

    def test_case_list_allows_500_candidates(self):
        self.pre, _ = _make_recordable_pre(self.project, self.user)
        for i in range(120):
            UiTestCase.objects.create(
                project=self.project, name=f'批量{i}', created_by=self.user)
        res = self.api.get(f'/api/v1/ui/projects/{self.project.id}/cases/'
                           '?page_size=500')
        self.assertEqual(res.status_code, 200, res.json())
        self.assertEqual(len(res.data['data']['results']), 121)


class PacedWaitBudgetTest(SimpleTestCase):
    """等待步预算/中止（前置链总时限的真实生效点）。"""

    def test_deadline_exceeded_raises_timeout(self):
        ctx = StepContext(MagicMock(), deadline=time.monotonic() - 1)
        with self.assertRaises(TimeoutError):
            _paced_wait(ctx, 5)

    def test_stop_event_aborts(self):
        event = threading.Event()
        event.set()
        ctx = StepContext(MagicMock(), stop_event=event)
        with self.assertRaises(RuntimeError) as cm:
            _paced_wait(ctx, 5)
        self.assertIn('用户中止前置预备', str(cm.exception))

    def test_within_budget_returns(self):
        ctx = StepContext(MagicMock())
        started = time.monotonic()
        _paced_wait(ctx, 0.25)
        self.assertGreaterEqual(time.monotonic() - started, 0.2)


class PreDriftSnapshotTest(TestCase):
    """H5：快照构造与漂移比对（含来源删除、步骤变化）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='u7', password='12345')
        self.project = Project.objects.create(name='P7', owner=self.user)
        self.pre, self.source = _make_recordable_pre(self.project, self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S7', host=HOST, status='preparing',
            pre_cases=[self.pre.id], created_by=self.user)

    def test_snapshot_contains_source_and_fingerprint(self):
        snap = build_pre_case_snapshot(self.project.id, [self.pre.id])
        entry = snap[str(self.pre.id)]
        self.assertEqual(entry['source_session_id'], self.source.id)
        self.assertEqual(entry['step_count'], 1)
        self.assertEqual(
            entry['steps_fingerprint'],
            steps_fingerprint(self.source.steps.all().order_by('seq')))

    def test_drift_detected_on_step_change(self):
        self.session.pre_case_snapshot = build_pre_case_snapshot(
            self.project.id, [self.pre.id])
        self.session.save(update_fields=['pre_case_snapshot'])
        RecordStep.objects.create(session=self.source, seq=2, action='click',
                                  method='css selector', value='#next')
        service = RecordSessionService()
        plan = service.build_pre_chain_plan(self.session)

        drift, baseline = service._pre_chain_drift(self.session.id, plan)

        self.assertIsNotNone(drift)
        self.assertFalse(drift['source_deleted'])
        self.assertEqual(drift['old_step_count'], 1)
        self.assertEqual(drift['new_step_count'], 2)
        self.assertEqual(baseline, {})

    def test_missing_snapshot_bootstraps_baseline(self):
        service = RecordSessionService()
        plan = service.build_pre_chain_plan(self.session)
        drift, baseline = service._pre_chain_drift(self.session.id, plan)
        self.assertIsNone(drift)
        self.assertIn(str(self.pre.id), baseline)

    def test_deleted_source_is_flagged(self):
        RecordSession.objects.filter(id=self.source.id).delete()
        snap = build_pre_case_snapshot(self.project.id, [self.pre.id])
        entry = snap[str(self.pre.id)]
        self.assertTrue(entry['source_deleted'])
        self.assertIn('前置来源已删除', entry['error'])
        plan = RecordSessionService().build_pre_chain_plan(self.session)
        drift, _ = RecordSessionService()._pre_chain_drift(self.session.id, plan)
        self.assertTrue(drift['source_deleted'])
        self.assertIn('已删除', drift['message'])


class PrepDriftRetryApiTest(TestCase):
    """H5 确认流 + H6 改链重发（prep-retry 门禁）。"""

    def setUp(self):
        self.api = APIClient()
        self.user = User.objects.create_user(username='u8', password='12345')
        self.project = Project.objects.create(name='P8', owner=self.user)
        self.api.force_authenticate(self.user)
        self.pre, self.source = _make_recordable_pre(self.project, self.user)
        self.pre2, _ = _make_recordable_pre(self.project, self.user, name='前置二')
        self.session = RecordSession.objects.create(
            project=self.project, name='S8', host=HOST, status='prep_failed',
            pre_cases=[self.pre.id], created_by=self.user,
            prep_state={'total': 1, 'completed': [],
                        'error': {'error': '前置步骤已变更'}})
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/prep-retry/'

    def _set_drift(self, source_deleted=False):
        """建立基线快照后制造真实漂移：来源会话被删或步骤新增。"""
        self.session.pre_case_snapshot = build_pre_case_snapshot(
            self.project.id, [self.pre.id])
        drift = {'case_id': self.pre.id, 'case_name': self.pre.name,
                 'source_deleted': source_deleted,
                 'old_step_count': 1, 'new_step_count': 0 if source_deleted else 2,
                 'message': ('前置来源已删除，需重新绑定' if source_deleted
                             else '前置步骤已变更，需确认使用最新步骤')}
        self.session.prep_state = {'total': 1, 'completed': [],
                                   'error': {'error': drift['message']},
                                   'drift': drift}
        self.session.save(update_fields=['pre_case_snapshot', 'prep_state'])
        if source_deleted:
            RecordSession.objects.filter(id=self.source.id).delete()
        else:
            RecordStep.objects.create(session=self.source, seq=2, action='click',
                                      method='css selector', value='#drift')

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_unconfirmed_drift_409(self, mock_start):
        self._set_drift()
        res = self.api.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(res.status_code, 409, res.json())
        self.assertIn('需确认使用最新步骤', res.data['message'])
        mock_start.assert_not_called()
        # 漂移落库：卡片据此展示差异与「使用最新」出口
        self.session.refresh_from_db()
        self.assertEqual(self.session.prep_state['drift']['new_step_count'], 2)

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_accept_drift_rebuilds_snapshot(self, mock_start):
        mock_start.return_value = True
        self._set_drift()
        res = self.api.post(self.url, {'operation_id': _op(), 'accept_drift': True}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')
        entry = self.session.pre_case_snapshot[str(self.pre.id)]
        self.assertEqual(entry['step_count'], 2)
        self.assertEqual(entry['steps_fingerprint'], steps_fingerprint(
            self.source.steps.all().order_by('seq')))
        # 同漂移二次不重复弹：快照已更新，重算不再判漂移
        plan = RecordSessionService().build_pre_chain_plan(self.session)
        drift, _ = RecordSessionService()._pre_chain_drift(self.session.id, plan)
        self.assertIsNone(drift)

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_unconfirmed_deleted_source_409(self, mock_start):
        self._set_drift(source_deleted=True)
        res = self.api.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(res.status_code, 409, res.json())
        self.assertIn('前置来源已删除', res.data['message'])
        mock_start.assert_not_called()

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_accept_drift_with_deleted_source_400(self, mock_start):
        self._set_drift(source_deleted=True)
        res = self.api.post(self.url, {'operation_id': _op(), 'accept_drift': True}, format='json')
        self.assertEqual(res.status_code, 400, res.json())
        self.assertIn('需重新绑定或修改前置', res.data['message'])
        mock_start.assert_not_called()

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_new_chain_replaces_and_rebuilds_snapshot(self, mock_start):
        mock_start.return_value = True
        self._set_drift()  # 有未确认漂移，但改链可直接越过
        res = self.api.post(self.url, {'operation_id': _op(), 'pre_cases': [self.pre2.id]}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        self.session.refresh_from_db()
        self.assertEqual(self.session.pre_cases, [self.pre2.id])
        self.assertEqual(list(self.session.pre_case_snapshot.keys()), [str(self.pre2.id)])

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_empty_new_chain_400(self, mock_start):
        res = self.api.post(self.url, {'operation_id': _op(), 'pre_cases': []}, format='json')
        self.assertEqual(res.status_code, 400, res.json())
        self.assertIn('未声明前置用例', res.data['message'])
        mock_start.assert_not_called()

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_script_shaped_new_chain_400(self, mock_start):
        plain = UiTestCase.objects.create(
            project=self.project, name='脚本形态', script_name='x.py', created_by=self.user)
        res = self.api.post(self.url, {'operation_id': _op(), 'pre_cases': [plain.id]}, format='json')
        self.assertEqual(res.status_code, 400, res.json())
        self.assertIn('录制形态', res.data['message'])
        mock_start.assert_not_called()

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_chain_change_cas_conflict(self, mock_start):
        stale = RecordSession.objects.get(id=self.session.id)
        RecordSession.objects.filter(id=self.session.id).update(status='stopped')
        with patch('apps.ui_auto.recorder_views._get_session_or_err',
                   return_value=(stale, None)):
            res = self.api.post(self.url, {'operation_id': _op(), 'pre_cases': [self.pre2.id]}, format='json')
        self.assertEqual(res.status_code, 409, res.json())
        mock_start.assert_not_called()

    def test_serializer_drift_whitelist(self):
        self.session.prep_state = {
            'total': 1, 'completed': [],
            'drift': {'case_id': self.pre.id, 'old_step_count': 1, 'new_step_count': 2,
                      'source_deleted': False, 'message': '变了',
                      'steps_fingerprint': 'secret-hash', 'storage_state': {'cookies': []}},
        }
        self.session.save(update_fields=['prep_state'])
        res = self.api.get(f'/api/v1/ui/record-sessions/{self.session.id}/')
        self.assertEqual(res.status_code, 200, res.json())
        drift = res.data['data']['prep_progress']['drift']
        self.assertNotIn('steps_fingerprint', drift)
        self.assertNotIn('storage_state', drift)
        self.assertEqual(drift['new_step_count'], 2)

class SharedStepSemanticsTest(TestCase):
    """WP1：共享步骤语义与生成端同输入对拍（同一 ORM 步骤 → 同一字典/判定）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='u10', password='12345')
        self.project = Project.objects.create(name='P10', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S10', host=HOST, status='stopped',
            created_by=self.user)

    def _mk(self, seq, action, **kw):
        return RecordStep.objects.create(session=self.session, seq=seq, action=action, **kw)

    def test_elem_dict_parity_with_generator_alias(self):
        cases = [
            dict(action='click', method='css selector', value='#a', elem_index=2),
            dict(action='click', method='xpath', value='//button', elem_index=0,
                 extra={'container': {'method': 'css selector', 'value': '#box'}}),
            dict(action='input', method='css selector', value='#f',
                 extra={'frame_chain': [{'index': 0}]}),
            dict(action='assert_text', method='css selector', value='#m',
                 input_value='ok', tag_html='<div id="m">ok</div>',
                 extra={'timeout_ms': 3000, 'operator': 'eq', 'fault': {'retry': 1}}),
            dict(action='click', method='css selector', value='#l',
                 locators=[{'method': 'xpath', 'value': '//a'}]),
        ]
        for index, kw in enumerate(cases, start=1):
            step = self._mk(index, kw.pop('action'), **kw)
            for include_tag_html in (False, True):
                self.assertEqual(
                    step_executor.elem_dict(step, include_tag_html=include_tag_html),
                    ScriptGenerator._elem_dict(step, include_tag_html=include_tag_html),
                    f'case={index} include_tag_html={include_tag_html}')

    def test_predicate_parity_with_generator_alias(self):
        linked_select = self._mk(1, 'input', method='css selector', value='#s',
                                 input_value='北京', tag_html='<select id="s"></select>')
        masked = self._mk(2, 'input', method='css selector', value='#p',
                          input_value='***')
        password = self._mk(3, 'input', method='css selector', value='#p',
                            tag_html='<input type="password">')
        assert_step = self._mk(4, 'assert_text', method='css selector', value='#m',
                               extra={'timeout_ms': 1000, 'operator': 'eq',
                                      'attribute': 'href', 'fault': {'retry': 1}})
        for step in (linked_select, masked, password):
            self.assertEqual(step_executor.is_sensitive_step(step),
                             ScriptGenerator._is_sensitive(step))
            self.assertEqual(step_executor.is_select_step(step),
                             ScriptGenerator._is_select_step(step))
        self.assertEqual(step_executor.assert_extra(assert_step),
                         ScriptGenerator._assert_extra(assert_step))

    def test_step_payload_is_normalized_json(self):
        step = self._mk(1, 'assert_text', method='css selector', value='#m',
                        input_value='ok', elem_index=3,
                        extra={'frame_chain': [{'index': 1}], 'extract_var': 'v'})
        payload = step_payload(step)
        self.assertEqual(tuple(payload.keys()), step_executor.STEP_FIELDS)
        self.assertEqual(payload['element_id'], None)
        self.assertEqual(payload['elem_index'], 3)
        self.assertEqual(payload['frame_chain'], [{'index': 1}])
        self.assertEqual(payload['extra']['extract_var'], 'v')

    def test_action_tables_frozen(self):
        self.assertEqual(len(step_executor.STEP_ACTIONS), 23)
        self.assertNotIn('evaluate', step_executor.STEP_ACTIONS)
        self.assertNotIn('goto', step_executor.STEP_ACTIONS)
        self.assertEqual(step_executor.EXTRACTABLE_ACTIONS, EXTRACTABLE_ACTIONS)


class SharedModulePackagingTest(SimpleTestCase):
    """WP1 打包边界：共享模块进 client_runtime ZIP，且不携带 Django/ORM 依赖。"""

    def test_shared_module_included_without_django_dependency(self):
        from apps.ui_auto.views import _is_excluded

        template_dir = Path(settings.BASE_DIR) / 'client_runtime'
        shared_path = template_dir / 'public' / 'step_executor.py'
        self.assertTrue(shared_path.exists())
        self.assertFalse(_is_excluded(shared_path))
        included = {
            path.relative_to(template_dir).as_posix()
            for path in template_dir.rglob('*')
            if path.is_file() and not _is_excluded(path)
        }
        self.assertIn('public/step_executor.py', included)

        tree = ast.parse(shared_path.read_text(encoding='utf-8'))
        modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
        for name in modules:
            self.assertNotEqual(name.split('.')[0], 'django', name)
            self.assertNotEqual(name.split('.')[0], 'apps', name)
        self.assertNotIn('script_generator', shared_path.read_text(encoding='utf-8'))


class PreChainSharedSemanticsTest(TransactionTestCase):
    """WP1：本地前置链经共享执行核执行（提取、空值、跨前置同名覆盖）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='u11', password='12345')
        self.project = Project.objects.create(name='P11', owner=self.user)
        self.service = RecordSessionService()

    def tearDown(self):
        with self.service._lock:
            self.service._browsers.clear()

    def _session_for(self, *pres):
        return RecordSession.objects.create(
            project=self.project, name='录制', host=HOST, status='preparing',
            pre_cases=[p.id for p in pres], created_by=self.user)

    def _wait_status(self, session, statuses, timeout=20):
        deadline = time.time() + timeout
        status = None
        while time.time() < deadline:
            status = (RecordSession.objects.filter(id=session.id)
                      .values_list('status', flat=True).first())
            if status in statuses:
                return status
            time.sleep(0.1)
        return status

    def _start(self, session):
        with patch('apps.ui_auto.services.recorder_service.sync_playwright') as mock_pw, \
                patch.object(RecordSessionService, '_kill_stale_processes'):
            _, mock_browser, _, mock_page = _make_mock_playwright(mock_pw, url=PRE_HOST)
            self.assertTrue(self.service.start_session(session.id))
            status = self._wait_status(session, ('recording', 'prep_failed'))
            worker = self.service.get_browser(session.id)
            worker = worker['thread'] if worker else None
            if status == 'recording':
                self.service.stop_session(session.id)
            if worker is not None:
                worker.join(timeout=10)
            mock_browser.close.assert_called()
        session.refresh_from_db()
        return status

    def test_declarative_extract_flows_into_chain_vars(self):
        pre, _ = _make_recordable_pre(
            self.project, self.user, name='前置提取',
            steps=[
                {'action': 'assert_text', 'method': 'css selector', 'value': '#no',
                 'input_value': '忽略的期望', 'extra': {'extract_var': 'order_no'}},
                {'action': 'input', 'method': 'css selector', 'value': '#q',
                 'input_value': '{{chain.order_no}}'},
            ])
        session = self._session_for(pre)
        locator = MagicMock(name='locator')
        locator.inner_text.return_value = '  SO-9  '
        with patch('client_runtime.public.tools.find_element', return_value=locator), \
                patch('client_runtime.public.tools.assert_text') as mock_assert:
            status = self._start(session)
        self.assertEqual(status, 'recording')
        self.assertEqual(session.pre_chain_vars['order_no'], 'SO-9')
        mock_assert.assert_not_called()  # 提取替代原断言
        locator.fill.assert_called_once_with('SO-9')

    def test_empty_extract_value_does_not_create_var(self):
        pre, _ = _make_recordable_pre(
            self.project, self.user, name='前置空提取',
            steps=[{'action': 'assert_visible', 'method': 'css selector', 'value': '#no',
                    'extra': {'extract_var': 'order_no'}}])
        session = self._session_for(pre)
        locator = MagicMock(name='locator')
        locator.inner_text.return_value = '   '
        with patch('client_runtime.public.tools.find_element', return_value=locator):
            status = self._start(session)
        self.assertEqual(status, 'recording')
        self.assertEqual(session.pre_chain_vars, {})

    def test_same_name_later_non_empty_overwrites_across_entries(self):
        pre1, _ = _make_recordable_pre(
            self.project, self.user, name='前置一',
            steps=[{'action': 'assert_text', 'method': 'css selector', 'value': '#n',
                    'extra': {'extract_var': 'v'}}])
        pre2, _ = _make_recordable_pre(
            self.project, self.user, name='前置二',
            steps=[{'action': 'assert_text', 'method': 'css selector', 'value': '#n',
                    'extra': {'extract_var': 'v'}}])
        session = self._session_for(pre1, pre2)
        first = MagicMock(name='loc1')
        first.inner_text.return_value = 'A'
        second = MagicMock(name='loc2')
        second.inner_text.return_value = 'B'
        with patch('client_runtime.public.tools.find_element',
                   side_effect=[first, second]):
            status = self._start(session)
        self.assertEqual(status, 'recording')
        self.assertEqual(session.pre_chain_vars['v'], 'B')
        self.assertEqual(session.prep_state['completed'], [pre1.id, pre2.id])

    def test_empty_later_extract_does_not_overwrite_previous(self):
        pre1, _ = _make_recordable_pre(
            self.project, self.user, name='前置一',
            steps=[{'action': 'assert_text', 'method': 'css selector', 'value': '#n',
                    'extra': {'extract_var': 'v'}}])
        pre2, _ = _make_recordable_pre(
            self.project, self.user, name='前置二',
            steps=[{'action': 'assert_text', 'method': 'css selector', 'value': '#n',
                    'extra': {'extract_var': 'v'}}])
        session = self._session_for(pre1, pre2)
        first = MagicMock(name='loc1')
        first.inner_text.return_value = 'A'
        second = MagicMock(name='loc2')
        second.inner_text.return_value = '  '
        with patch('client_runtime.public.tools.find_element',
                   side_effect=[first, second]):
            status = self._start(session)
        self.assertEqual(status, 'recording')
        self.assertEqual(session.pre_chain_vars['v'], 'A')
