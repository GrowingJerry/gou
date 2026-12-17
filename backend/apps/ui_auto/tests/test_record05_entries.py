"""WP5：三入口（人工/AI 新建、重录）、保存/试跑/重录闭环与序列化脱敏。

覆盖任务书 WP5.1–WP5.6 的后端半边：

- 5.1 创建入口：候选/拓扑/Agent/权限校验先于下发；Agent＋前置走 Agent 前置协调
  （同一 attempt 协议），能力收回（常量置 False）时明确 400，不静默降级本地。
- 5.2 prep-retry/stop：Agent 走 attempt 重建与取消清理；stopped 不可重试；清理前
  409；recording 停止沿用普通 Agent 停止。
- 5.3 重录：继承前置声明、来源快照与 Agent 选择；漂移一步不执行，确认/改链后整链重试。
- 5.4 保存：省略 pre_cases 继承会话声明，显式提供走校验；主脚本不含前置步骤。
- 5.5 试跑：会话前置优先、绑定用例兜底；前置失败不启动主用例；debug 不跑前置。
- 5.6 序列化：白名单派生 attempt/执行位置/阶段/恢复清理/错误分类，不泄露秘密、
  完整计划或未提交变量；旧 prep_progress 口径保持兼容。

**门禁边界**：`recorder_views.AGENT_PRE_CHAIN_ENABLED` 默认关闭（任务书 0.2：WP6 本机
端到端验收全部满足前保留 400），未开通时三入口明确 400。创建/重录入口的用例类在
setUp 统一 patch True 验证开通路径；能力收回（patch False）的明确 400 也在此回归。
"""
import json
import uuid
import shutil
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import fakeredis
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto import recorder_views
from apps.ui_auto.models import (
    Agent, RecordSession, RecordStep, TestCase as UiTestCase, TestReport,
)
from apps.ui_auto.serializers import RecordSessionSerializer
from apps.ui_auto.services import agent_channel, agent_service, prep_attempt, redis_runtime
from apps.ui_auto.services.recorder_service import (
    RecordSessionService, build_pre_case_snapshot, steps_fingerprint,
)

_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_record05_entries_')
HOST = 'https://example.com'

def _op() -> str:
    """#128 D1 批二：每个创建/重录请求携带唯一 operation_id（D-3 无 id 400）。"""
    return str(uuid.uuid4())

PRE_HOST = 'https://pre.example.com'
SECRET_KEY = 'login_pwd'
SECRET_VALUE = 'pw-WP5-7c1d2e'


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


def _make_pre(project, user, *, name='前置登录', host=PRE_HOST, steps=None,
              secrets=None):
    """录制形态前置：用例 + 来源录制会话（有步骤），可带 secret。"""
    pre = UiTestCase.objects.create(
        project=project, name=name, created_by=user, secrets=secrets or {})
    source = RecordSession.objects.create(
        project=project, name=f'{name}-来源', host=host, status='stopped',
        bound_case=pre, created_by=user)
    for seq, data in enumerate(
            steps or [{'action': 'click', 'method': 'css selector',
                       'value': '#login'}], start=1):
        RecordStep.objects.create(session=source, seq=seq, **data)
    return pre, source


class RedisMixin:
    """Agent 通道依赖的运行态键走 fakeredis（不触真实 Redis）。"""

    def start_redis(self):
        self.redis = fakeredis.FakeStrictRedis(
            server=fakeredis.FakeServer(), decode_responses=True)
        for patcher in (
                patch.object(redis_runtime, 'get_client', return_value=self.redis),
                patch.object(redis_runtime, 'is_available', return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)


class EntryFixturesMixin:
    def make_fixtures(self):
        self.api = APIClient()
        self.user = User.objects.create_user(username='wp5_user', password='12345')
        self.project = Project.objects.create(
            name='WP5 项目', owner=self.user, created_by=self.user)
        self.api.force_authenticate(self.user)
        self.agent = Agent.objects.create(
            project=self.project, user=self.user, name='Agent-WP5', status='online',
            token_hash=agent_service.hash_secret('wp5-token'),
            token_expires_at=timezone.now() + timedelta(days=90))
        self.secrets = {SECRET_KEY: SECRET_VALUE}
        self.pre, self.source = _make_pre(
            self.project, self.user, secrets=self.secrets)
        self.create_url = f'/api/v1/ui/projects/{self.project.id}/record-sessions/'

    def make_attempt(self, session, execution=prep_attempt.EXECUTION_AGENT):
        """按当前计划创建 attempt（与 ensure_agent_attempt 同口径）。"""
        plan = RecordSessionService().build_pre_chain_plan(session)
        fingerprint = prep_attempt.plan_fingerprint(plan)
        attempt = prep_attempt.create_attempt(
            session.id, plan_fingerprint=fingerprint,
            deadline_at=timezone.now() + timedelta(minutes=10),
            total=len(plan['entries']), estimated_ms=plan['estimated_ms'],
            execution=execution, agent_id=session.agent_id,
            secrets=[entry.get('secrets') for entry in plan['entries']])
        assert attempt is not None, 'attempt 创建失败（会话状态/竞争）'
        session.refresh_from_db()
        return attempt

    def make_agent_session(self, *, status='preparing', mode='manual', with_attempt=True):
        session = RecordSession.objects.create(
            project=self.project, name='WP5 主会话', host=HOST, status=status,
            mode=mode, pre_cases=[self.pre.id], created_by=self.user,
            agent=self.agent)
        if with_attempt:
            self.make_attempt(session)
        return session


# ---------------- 5.1 创建三入口与能力门禁 ----------------

class AgentCreateEntryTest(TestCase, RedisMixin, EntryFixturesMixin):
    """人工/AI 新建：校验族先于下发；默认走 Agent attempt 协议；能力收回明确 400。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        # 门禁默认关闭：本类验证开通后的入口行为，统一 patch True；
        # 收回路径在用例内显式 patch False（见 test_capability_withdrawn_*）
        patcher = patch.object(recorder_views, 'AGENT_PRE_CHAIN_ENABLED', True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_manual_agent_pre_cases_dispatches_prechain(self):
        """开通路径：preparing + Agent attempt + start_session.config.pre_chain。"""
        before = RecordSession.objects.count()
        with patch.object(recorder_views.recorder_service, 'start_session',
                          side_effect=AssertionError('不得启动本地 worker')) as start, \
                patch.object(agent_channel, 'send_command', return_value=71) as send:
            res = self.api.post(self.create_url, {'operation_id': _op(),
                'name': '人工前置', 'host': HOST, 'agent': self.agent.id,
                'pre_cases': [self.pre.id],
            }, format='json')
        self.assertEqual(res.status_code, 201, res.json())
        data = res.data['data']
        self.assertEqual(data['status'], 'preparing')
        self.assertEqual(data['agent'], self.agent.id)
        self.assertEqual(data['prep_attempt']['execution'], 'agent')
        self.assertEqual(data['prep_attempt']['phase'], 'dispatched')
        self.assertTrue(data['prep_attempt']['recoverable'])
        self.assertEqual(data['request_seq'], 71)
        start.assert_not_called()
        self.assertEqual(RecordSession.objects.count(), before + 1)

        session = RecordSession.objects.get(id=data['id'])
        state = prep_attempt.state_of(session)
        self.assertEqual(state['attempt_id'], data['prep_attempt']['attempt_id'])
        self.assertEqual(state['agent_id'], self.agent.id)
        # 秘密只经通道：DB 仅有键名/摘要，明文不落 prep_state，也不进响应
        self.assertEqual(state['secret_keys'], [SECRET_KEY])
        self.assertNotIn(SECRET_VALUE, json.dumps(state, ensure_ascii=False))
        self.assertNotIn(SECRET_VALUE, json.dumps(res.data, ensure_ascii=False))

        send.assert_called_once()
        self.assertEqual(send.call_args.args[1], 'start_session')
        payload = send.call_args.args[2]
        self.assertEqual(payload['session_id'], session.id)
        pre_chain = payload['config']['pre_chain']
        self.assertEqual(pre_chain['attempt_id'], state['attempt_id'])
        self.assertEqual(pre_chain['plan_fingerprint'], state['plan_fingerprint'])
        self.assertEqual([e['case_id'] for e in pre_chain['entries']], [self.pre.id])
        # 计划 secrets 只随通道下发（Agent 内存使用），不写库
        self.assertEqual(pre_chain['entries'][0]['secrets'], self.secrets)

    def test_ai_agent_pre_cases_dispatches_prechain_without_ai_postprocess(self):
        """AI 入口同权：preparing + Agent 下发，未停录不触发 AI 元素匹配。"""
        with patch.object(recorder_views.recorder_service, 'start_session',
                          side_effect=AssertionError('不得启动本地 worker')) as start, \
                patch.object(agent_channel, 'send_command', return_value=72) as send, \
                patch.object(recorder_views.ElementMatcher, 'match_session_steps') as match:
            res = self.api.post(self.create_url, {'operation_id': _op(),
                'name': 'AI 前置', 'host': HOST, 'mode': 'ai',
                'agent': self.agent.id, 'pre_cases': [self.pre.id],
            }, format='json')
        self.assertEqual(res.status_code, 201, res.json())
        data = res.data['data']
        self.assertEqual(data['status'], 'preparing')
        self.assertEqual(data['mode'], 'ai')
        self.assertEqual(data['prep_attempt']['execution'], 'agent')
        self.assertEqual(data['request_seq'], 72)
        start.assert_not_called()
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1], 'start_session')
        self.assertEqual(
            [e['case_id'] for e in send.call_args.args[2]['config']['pre_chain']['entries']],
            [self.pre.id])
        match.assert_not_called()

    def test_capability_withdrawn_400_no_session_no_dispatch(self):
        """能力收回（常量置 False）：人工/AI 入口都明确 400，不建会话、不下发、不落本地。"""
        before = RecordSession.objects.count()
        with patch.object(recorder_views, 'AGENT_PRE_CHAIN_ENABLED', False), \
                patch.object(recorder_views.recorder_service, 'start_session',
                             side_effect=AssertionError('不得启动本地 worker')) as start, \
                patch.object(agent_channel, 'send_command') as send:
            for mode in ('manual', 'ai'):
                res = self.api.post(self.create_url, {'operation_id': _op(),
                    'name': f'Agent 前置-{mode}', 'host': HOST, 'mode': mode,
                    'agent': self.agent.id, 'pre_cases': [self.pre.id],
                }, format='json')
                self.assertEqual(res.status_code, 400, res.json())
                self.assertEqual(res.data['message'], 'Agent 录制暂不支持前置链')
        start.assert_not_called()
        send.assert_not_called()
        self.assertEqual(RecordSession.objects.count(), before)

    def test_candidate_validation_runs_before_dispatch(self):
        """候选「录制形态」不满足 → 400，且不因门禁放开而进入下发。"""
        plain = UiTestCase.objects.create(
            project=self.project, name='脚本形态', script_name='x.py',
            created_by=self.user)
        with patch.object(agent_channel, 'send_command') as send:
            res = self.api.post(self.create_url, {'operation_id': _op(),
                'name': '脚本前置', 'host': HOST, 'agent': self.agent.id,
                'pre_cases': [plain.id],
            }, format='json')
        self.assertEqual(res.status_code, 400, res.json())
        self.assertIn('不是录制形态用例', res.data['message'])
        send.assert_not_called()

    def test_topology_second_layer_rejected(self):
        """两层拓扑：前置自身已绑前置 → 400（入口不做静默裁剪）。"""
        other, _ = _make_pre(self.project, self.user, name='二层')
        self.pre.pre_cases = [other.id]
        self.pre.save(update_fields=['pre_cases'])
        with patch.object(agent_channel, 'send_command') as send:
            res = self.api.post(self.create_url, {'operation_id': _op(),
                'name': '两层前置', 'host': HOST, 'agent': self.agent.id,
                'pre_cases': [self.pre.id],
            }, format='json')
        self.assertEqual(res.status_code, 400, res.json())
        self.assertIn('仅支持一层', res.data['message'])
        send.assert_not_called()

    def test_agent_ownership_checked(self):
        """跨项目 Agent → 400（项目隔离），不下发。"""
        other_project = Project.objects.create(name='P2', owner=self.user)
        outsider = Agent.objects.create(
            project=other_project, user=self.user, name='外项目 Agent', status='online')
        with patch.object(agent_channel, 'send_command') as send:
            res = self.api.post(self.create_url, {'operation_id': _op(),
                'name': '越权设备', 'host': HOST, 'agent': outsider.id,
                'pre_cases': [self.pre.id],
            }, format='json')
        self.assertEqual(res.status_code, 400, res.json())
        self.assertEqual(res.data['message'], 'Agent 不存在或不属于本项目')
        send.assert_not_called()

    def test_offline_agent_409_and_session_withdrawn(self):
        before = RecordSession.objects.count()
        self.agent.status = 'offline'
        self.agent.save(update_fields=['status'])
        with patch.object(agent_channel, 'send_command') as send:
            res = self.api.post(self.create_url, {'operation_id': _op(),
                'name': '离线设备', 'host': HOST, 'agent': self.agent.id,
                'pre_cases': [self.pre.id],
            }, format='json')
        self.assertEqual(res.status_code, 409, res.json())
        self.assertIn('离线', res.data['message'])
        send.assert_not_called()
        self.assertEqual(RecordSession.objects.count(), before)

    def test_channel_unavailable_503_and_session_withdrawn(self):
        before = RecordSession.objects.count()
        with patch.object(agent_channel, 'acquire_session_map', return_value=None), \
                patch.object(agent_channel, 'send_command') as send:
            res = self.api.post(self.create_url, {'operation_id': _op(),
                'name': '通道不可用', 'host': HOST, 'agent': self.agent.id,
                'pre_cases': [self.pre.id],
            }, format='json')
        self.assertEqual(res.status_code, 503, res.json())
        send.assert_not_called()
        self.assertEqual(RecordSession.objects.count(), before)


# ---------------- 5.3 重录继承与漂移 ----------------

class CaseRerecordEntryTest(TestCase, RedisMixin, EntryFixturesMixin):
    """重录继承前置/快照/Agent；漂移一步不执行；确认后整链重试。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        # 门禁默认关闭：本类验证开通后的重录行为，统一 patch True；
        # 收回路径在用例内显式 patch False（见 test_capability_withdrawn_*）
        patcher = patch.object(recorder_views, 'AGENT_PRE_CHAIN_ENABLED', True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.case = UiTestCase.objects.create(
            project=self.project, name='主用例', pre_cases=[self.pre.id],
            created_by=self.user)
        self.rerecord_url = f'/api/v1/ui/cases/{self.case.id}/rerecord/'
        self.bound = RecordSession.objects.create(
            project=self.project, name='主用例-上次', host=HOST, status='stopped',
            bound_case=self.case, agent=self.agent, pre_cases=[self.pre.id],
            pre_case_snapshot=build_pre_case_snapshot(self.project.id, [self.pre.id]),
            created_by=self.user)

    def test_rerecord_agent_pre_cases_dispatches_prechain(self):
        """开通路径：重录继承 Agent＋前置 → preparing + 继承快照 + 下发。"""
        self.bound.pre_case_snapshot = build_pre_case_snapshot(
            self.project.id, [self.pre.id])
        self.bound.save(update_fields=['pre_case_snapshot'])
        with patch.object(recorder_views.recorder_service, 'start_session',
                          side_effect=AssertionError('不得启动本地 worker')) as start, \
                patch.object(agent_channel, 'send_command', return_value=73) as send:
            res = self.api.post(self.rerecord_url, {'operation_id': _op(), 'host': HOST}, format='json')
        self.assertEqual(res.status_code, 201, res.json())
        data = res.data['data']
        self.assertEqual(data['status'], 'preparing')
        self.assertEqual(data['agent'], self.agent.id)
        self.assertEqual(data['pre_cases'], [self.pre.id])
        self.assertEqual(data['prep_attempt']['execution'], 'agent')
        self.assertEqual(data['request_seq'], 73)
        start.assert_not_called()
        session = RecordSession.objects.get(id=data['id'])
        self.assertEqual(session.bound_case_id, self.case.id)
        snapshot = session.pre_case_snapshot[str(self.pre.id)]
        self.assertEqual(snapshot['source_session_id'], self.source.id)
        self.assertEqual(snapshot['step_count'], 1)
        self.assertEqual(snapshot['steps_fingerprint'],
                         steps_fingerprint(self.source.steps.all().order_by('seq')))
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1], 'start_session')
        self.assertEqual(
            [e['case_id'] for e in send.call_args.args[2]['config']['pre_chain']['entries']],
            [self.pre.id])

    def test_capability_withdrawn_rerecord_400_no_session(self):
        """能力收回（常量置 False）：重录明确 400，不建会话、不下发、不落本地。"""
        with patch.object(recorder_views, 'AGENT_PRE_CHAIN_ENABLED', False), \
                patch.object(recorder_views.recorder_service, 'start_session',
                             side_effect=AssertionError('不得静默落本地')) as start, \
                patch.object(agent_channel, 'send_command') as send:
            res = self.api.post(self.rerecord_url, {'operation_id': _op(), 'host': HOST}, format='json')
        self.assertEqual(res.status_code, 400, res.json())
        self.assertEqual(res.data['message'], 'Agent 录制暂不支持前置链')
        start.assert_not_called()
        send.assert_not_called()
        self.assertFalse(RecordSession.objects.filter(bound_case=self.case).exclude(
            id=self.bound.id).exists())

    def test_rerecord_without_pre_cases_inherits_agent(self):
        """无前置也继承 Agent 选择：直接 recording 下发，不静默换回服务器本地。"""
        case = UiTestCase.objects.create(
            project=self.project, name='无前置主用例', created_by=self.user)
        RecordSession.objects.create(
            project=self.project, name='无前置上次', host=HOST, status='stopped',
            bound_case=case, agent=self.agent, created_by=self.user)
        with patch.object(recorder_views.recorder_service, 'start_session',
                          side_effect=AssertionError('不得启动本地 worker')), \
                patch.object(agent_channel, 'send_command', return_value=76) as send:
            res = self.api.post(
                f'/api/v1/ui/cases/{case.id}/rerecord/',
                {'operation_id': _op(), 'host': HOST}, format='json')
        self.assertEqual(res.status_code, 201, res.json())
        data = res.data['data']
        self.assertEqual(data['status'], 'recording')
        self.assertEqual(data['agent'], self.agent.id)
        self.assertIsNone(data['prep_attempt'])
        payload = send.call_args.args[2]
        self.assertNotIn('pre_chain', payload['config'])

    def test_rerecord_drift_fails_without_attempt_or_dispatch(self):
        """来源步骤变化：重录一步不执行（prep_failed + drift），不建 attempt。"""
        RecordStep.objects.create(
            session=self.source, seq=2, action='input',
            method='css selector', value='#user', input_value='u1')
        with patch.object(recorder_views.recorder_service, 'start_session',
                          side_effect=AssertionError('不得启动本地 worker')), \
                patch.object(agent_channel, 'send_command') as send:
            res = self.api.post(self.rerecord_url, {'operation_id': _op(), 'host': HOST}, format='json')
        self.assertEqual(res.status_code, 201, res.json())
        self.assertEqual(res.data['data']['status'], 'prep_failed')
        drift = res.data['data']['prep_progress']['drift']
        self.assertEqual(drift['case_id'], self.pre.id)
        self.assertEqual((drift['old_step_count'], drift['new_step_count']), (1, 2))
        self.assertIn('需确认使用最新步骤', drift['message'])
        session = RecordSession.objects.get(id=res.data['data']['id'])
        self.assertEqual(session.pre_cases, [self.pre.id])
        self.assertFalse(prep_attempt.state_of(session).get('attempt_id'))
        send.assert_not_called()

    @patch.object(agent_channel, 'send_command', return_value=74)
    def test_drift_retry_requires_confirmation_then_rebuilds_attempt(self, send):
        """漂移后未确认 → 409；accept_drift → 新 attempt + 新快照 + 重下发。"""
        RecordStep.objects.create(
            session=self.source, seq=2, action='click',
            method='css selector', value='#step2')
        first = self.api.post(self.rerecord_url, {'operation_id': _op(), 'host': HOST}, format='json')
        self.assertEqual(first.status_code, 201, first.json())
        session = RecordSession.objects.get(id=first.data['data']['id'])
        retry_url = f'/api/v1/ui/record-sessions/{session.id}/prep-retry/'

        send.reset_mock()
        res = self.api.post(retry_url, {}, format='json')
        self.assertEqual(res.status_code, 409, res.json())
        self.assertIn('需确认使用最新步骤', res.data['message'])
        send.assert_not_called()

        res = self.api.post(retry_url, {'accept_drift': True}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1], 'start_session')
        session.refresh_from_db()
        self.assertEqual(session.status, 'preparing')
        state = prep_attempt.state_of(session)
        self.assertEqual(state['execution'], prep_attempt.EXECUTION_AGENT)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_DISPATCHED)
        self.assertEqual(session.pre_case_snapshot[str(self.pre.id)]['step_count'], 2)

    def test_rerecord_modified_chain_retry_uses_new_attempt(self):
        """修改前置后重试：新链、新快照、新 attempt（旧回执/变量不混入）。"""
        pre2, _ = _make_pre(self.project, self.user, name='另一前置')
        session = self.make_agent_session(status='prep_failed', with_attempt=False)
        session.bound_case = self.case
        session.save(update_fields=['bound_case'])
        retry_url = f'/api/v1/ui/record-sessions/{session.id}/prep-retry/'
        with patch.object(agent_channel, 'send_command', return_value=75) as send:
            res = self.api.post(retry_url, {'pre_cases': [pre2.id]}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        self.assertEqual(send.call_args.args[1], 'start_session')
        session.refresh_from_db()
        self.assertEqual(session.pre_cases, [pre2.id])
        self.assertEqual(list(session.pre_case_snapshot), [str(pre2.id)])
        state = prep_attempt.state_of(session)
        self.assertEqual(state['execution'], prep_attempt.EXECUTION_AGENT)


# ---------------- 5.2 停止 / 重试门禁 ----------------

class AgentStopAndRetryTest(TestCase, RedisMixin, EntryFixturesMixin):
    """preparing 停止=取消清理；recording 停止=普通 Agent 停止；门禁与竞争。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()

    def test_stop_preparing_cancels_attempt_without_stopped(self):
        session = self.make_agent_session()
        attempt_id = prep_attempt.state_of(session)['attempt_id']
        with patch.object(agent_channel, 'send_command', return_value=81) as send:
            res = self.api.post(
                f'/api/v1/ui/record-sessions/{session.id}/stop/', {}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        self.assertEqual(res.data['message'], '已中止前置预备')
        session.refresh_from_db()
        self.assertEqual(session.status, 'prep_failed')
        state = prep_attempt.state_of(session)
        self.assertEqual(state['attempt_id'], attempt_id)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_CLEANUP_PENDING)
        self.assertEqual(state['cancel_reason'], 'cancelled')
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1], 'stop_session')
        self.assertEqual(send.call_args.args[2]['attempt_id'], attempt_id)

    def test_ai_stop_preparing_skips_element_matching(self):
        session = self.make_agent_session(mode='ai')
        with patch.object(agent_channel, 'send_command', return_value=82), \
                patch.object(recorder_views.ElementMatcher,
                             'match_session_steps') as match:
            res = self.api.post(
                f'/api/v1/ui/record-sessions/{session.id}/stop/', {}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        session.refresh_from_db()
        self.assertEqual(session.status, 'prep_failed')
        match.assert_not_called()

    def test_stop_recording_uses_plain_agent_stop(self):
        session = self.make_agent_session(status='recording', with_attempt=False)
        with patch.object(agent_channel, 'send_command', return_value=83) as send:
            res = self.api.post(
                f'/api/v1/ui/record-sessions/{session.id}/stop/', {}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        self.assertEqual(res.data['message'], '录制已停止')
        session.refresh_from_db()
        self.assertEqual(session.status, 'stopped')
        self.assertEqual(send.call_args.args[1], 'stop_session')
        self.assertNotIn('attempt_id', send.call_args.args[2])

    def test_stopped_cannot_prep_retry(self):
        session = self.make_agent_session(status='stopped', with_attempt=False)
        res = self.api.post(
            f'/api/v1/ui/record-sessions/{session.id}/prep-retry/', {}, format='json')
        self.assertEqual(res.status_code, 400, res.json())
        self.assertIn('无法重发预备', res.data['message'])

    def test_retry_conflicts_while_cleanup_pending(self):
        session = self.make_agent_session()
        state = prep_attempt.state_of(session)
        prep_attempt.cancel_attempt(
            session.id, state['attempt_id'], reason='cancelled')
        RecordSession.objects.filter(id=session.id).update(status='prep_failed')
        with patch.object(agent_channel, 'send_command') as send:
            res = self.api.post(
                f'/api/v1/ui/record-sessions/{session.id}/prep-retry/', {}, format='json')
        self.assertEqual(res.status_code, 409, res.json())
        self.assertIn('清理未完成', res.data['message'])
        send.assert_not_called()
        session.refresh_from_db()
        self.assertEqual(prep_attempt.state_of(session)['attempt_id'],
                         state['attempt_id'])

    def test_retry_after_cleanup_creates_new_attempt(self):
        session = self.make_agent_session()
        old = prep_attempt.state_of(session)['attempt_id']
        prep_attempt.cancel_attempt(session.id, old, reason='cancelled')
        prep_attempt.mark_cleanup(session.id, old, prep_attempt.CLEANUP_CLEANED)
        with patch.object(agent_channel, 'send_command', return_value=84) as send:
            res = self.api.post(
                f'/api/v1/ui/record-sessions/{session.id}/prep-retry/', {}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        session.refresh_from_db()
        state = prep_attempt.state_of(session)
        self.assertNotEqual(state['attempt_id'], old)
        self.assertEqual(state['execution'], prep_attempt.EXECUTION_AGENT)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1], 'start_session')


# ---------------- 5.4 保存继承 / 显式覆盖 ----------------

@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class SaveAsCasePreCasesTest(TestCase, EntryFixturesMixin):
    """省略=继承会话声明；显式=校验后覆盖；主脚本不含前置步骤。"""

    def setUp(self):
        self.make_fixtures()
        self.pre2, _ = _make_pre(self.project, self.user, name='前置二')
        self.session = RecordSession.objects.create(
            project=self.project, name='待保存', host=HOST, status='stopped',
            pre_cases=[self.pre.id], pre_case_snapshot=build_pre_case_snapshot(
                self.project.id, [self.pre.id]), created_by=self.user)
        RecordStep.objects.create(
            session=self.session, seq=1, action='open', value=HOST)
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/save-as-case/'

    def tearDown(self):
        shutil.rmtree(f'{_TEST_CLIENT_ROOT}/client_{self.project.id}',
                      ignore_errors=True)

    def test_omitted_inherits_session_pre_cases(self):
        res = self.api.post(self.url, {'operation_id': _op(), 'name': '继承前置'}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        case = UiTestCase.objects.get(name='继承前置')
        self.assertEqual(case.pre_cases, [self.pre.id])
        # 关系可追踪：会话保留同一前置声明与来源快照，重录据此继承/比对漂移
        self.session.refresh_from_db()
        self.assertEqual(self.session.pre_cases, [self.pre.id])
        snapshot = self.session.pre_case_snapshot[str(self.pre.id)]
        self.assertEqual(snapshot['source_session_id'], self.source.id)
        self.assertEqual(snapshot['step_count'], 1)

    def test_explicit_pre_cases_overrides_after_validation(self):
        res = self.api.post(self.url, {'operation_id': _op(),
            'name': '显式覆盖', 'pre_cases': [self.pre2.id, self.pre2.id],
        }, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        case = UiTestCase.objects.get(name='显式覆盖')
        self.assertEqual(case.pre_cases, [self.pre2.id])

    def test_explicit_empty_list_clears_relation(self):
        """显式空列表是「保存为无前置」的明确意图，不被会话声明覆盖。"""
        res = self.api.post(self.url, {'operation_id': _op(), 'name': '清空前置', 'pre_cases': []},
                            format='json')
        self.assertEqual(res.status_code, 200, res.json())
        self.assertEqual(UiTestCase.objects.get(name='清空前置').pre_cases, [])

    def test_explicit_invalid_pre_case_400_no_case(self):
        res = self.api.post(self.url, {'operation_id': _op(), 'name': '非法前置', 'pre_cases': [999999]},
                            format='json')
        self.assertEqual(res.status_code, 400, res.json())
        self.assertEqual(res.data['message'], '前置用例 999999 不存在或不属于本项目')
        self.assertFalse(UiTestCase.objects.filter(name='非法前置').exists())

    def test_generated_main_script_excludes_pre_steps(self):
        """主脚本只含主会话步骤；前置步骤（#login）不得进入生成结果与落盘脚本。"""
        res = self.api.post(self.url, {'operation_id': _op(), 'name': '主脚本边界'}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        case = UiTestCase.objects.get(name='主脚本边界')
        script_path = (Path(_TEST_CLIENT_ROOT) / f'client_{self.project.id}'
                       / 'cases' / case.script_name)
        script = script_path.read_text(encoding='utf-8')
        self.assertNotIn('#login', script)
        self.assertIn(HOST, script)
        self.assertEqual(case.pre_cases, [self.pre.id])


# ---------------- 5.5 试跑前置与 debug ----------------

class DryRunEntryTest(TestCase, EntryFixturesMixin):
    """试跑：会话前置优先、绑定用例兜底；前置失败不跑主用例；debug 不跑前置。"""

    def setUp(self):
        self.make_fixtures()
        self.pre2, _ = _make_pre(self.project, self.user, name='绑定前置')
        self.session = RecordSession.objects.create(
            project=self.project, name='试跑会话', host=HOST, status='stopped',
            created_by=self.user)
        RecordStep.objects.create(
            session=self.session, seq=1, action='open', value=HOST)
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/dry-run/'

    def tearDown(self):
        shutil.rmtree(f'{_TEST_CLIENT_ROOT}/client_{self.project.id}',
                      ignore_errors=True)

    @patch('apps.ui_auto.recorder_views.pre_case_runner.run_with_pre_cases')
    def test_session_pre_cases_take_priority_over_bound_case(self, mock_run):
        mock_run.return_value = MagicMock(status='queued', id=201)
        self.session.pre_cases = [self.pre.id]
        self.session.save(update_fields=['pre_cases'])
        case = UiTestCase.objects.create(
            project=self.project, name='绑定用例', pre_cases=[self.pre2.id],
            created_by=self.user)
        self.session.bound_case = case
        self.session.save(update_fields=['bound_case'])
        res = self.api.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(res.status_code, 202, res.json())
        self.assertEqual(mock_run.call_args.args[0].pre_cases, [self.pre.id])

    @patch('apps.ui_auto.recorder_views.pre_case_runner.run_with_pre_cases')
    def test_bound_case_pre_cases_fallback(self, mock_run):
        mock_run.return_value = MagicMock(status='queued', id=202)
        case = UiTestCase.objects.create(
            project=self.project, name='绑定用例2', pre_cases=[self.pre2.id],
            created_by=self.user)
        self.session.bound_case = case
        self.session.save(update_fields=['bound_case'])
        res = self.api.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(res.status_code, 202, res.json())
        self.assertEqual(mock_run.call_args.args[0].pre_cases, [self.pre2.id])

    @patch('apps.ui_auto.services.pre_case_runner.ExecutionService.create_run',
           side_effect=AssertionError('前置失败不得启动主用例'))
    @patch('apps.ui_auto.services.pre_case_runner._execute_pre_case')
    def test_pre_failure_does_not_start_main_case(self, mock_exec, mock_create):
        mock_exec.return_value = (
            {'run_id': None, 'case_id': self.pre.id, 'name': '前置登录',
             'status': 'failed', 'error': '前置用例执行失败'}, False)
        self.session.pre_cases = [self.pre.id]
        self.session.save(update_fields=['pre_cases'])
        res = self.api.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(res.status_code, 202, res.json())
        self.assertEqual(res.data['message'], '前置用例执行失败，试跑未启动')
        report = TestReport.objects.get(id=res.data['data']['run_id'])
        self.assertEqual(report.status, 'blocked')
        self.assertIsNone(report.case.script_name or None)
        mock_create.assert_not_called()

    def test_debug_does_not_run_pre_chain(self):
        with patch('apps.ui_auto.debug_views.debug_service.create',
                   return_value=301) as create, \
                patch('apps.ui_auto.recorder_views.pre_case_runner.run_with_pre_cases',
                      side_effect=AssertionError('debug 不得跑前置')):
            res = self.api.post(
                f'/api/v1/ui/record-sessions/{self.session.id}/debug/', {}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        self.assertEqual(res.data['data']['debug_id'], 301)
        create.assert_called_once()


# ---------------- 5.6 序列化白名单与脱敏 ----------------

class RecordSessionSerializerWhitelistTest(TestCase):
    """prep_attempt/prep_progress 白名单：不泄露秘密、完整计划或未提交变量。"""

    def setUp(self):
        self.user = User.objects.create_user(username='wp5_ser', password='12345')
        self.project = Project.objects.create(name='WP5 序列化', owner=self.user)
        self.pre, self.source = _make_pre(
            self.project, self.user, secrets={SECRET_KEY: SECRET_VALUE})
        self.agent = Agent.objects.create(
            project=self.project, user=self.user, name='Agent-Ser', status='online')

    def _state(self, **overrides):
        state = {
            'attempt_id': 'a' * 32,
            'plan_fingerprint': 'f' * 64,
            'internal_phase': prep_attempt.PHASE_RUNNING,
            'progress_seq': 2,
            'completed': [self.pre.id],
            'total': 1,
            'current_index': 1,
            'current_case_id': self.pre.id,
            'current_case_name': '前置登录',
            'estimated_ms': 1000,
            'deadline_at': (timezone.now() + timedelta(minutes=5)).isoformat(),
            'result_pending': False,
            'cleanup_state': None,
            'cancel_reason': None,
            'version': 3,
            'execution': prep_attempt.EXECUTION_AGENT,
            'agent_id': self.agent.id,
            'secret_keys': [SECRET_KEY],
            'secret_digests': ['0' * 64],
            'error': None,
            'pre_chain_vars': {'user': 'u_1'},
            'entries': [{'case_id': self.pre.id, 'steps': [{'value': '#login'}]}],
            'storage_state': {'cookies': [{'value': 'cookie-secret'}]},
            'secrets': {SECRET_KEY: SECRET_VALUE},
        }
        state.update(overrides)
        return state

    def _session(self, state):
        return RecordSession.objects.create(
            project=self.project, name='S', host=HOST, status='preparing',
            pre_cases=[self.pre.id], prep_state=state, agent=self.agent,
            pre_chain_vars={'user': 'u_1'}, created_by=self.user)

    def test_prep_attempt_whitelist(self):
        session = self._session(self._state())
        data = RecordSessionSerializer(session).data
        self.assertEqual(data['prep_attempt'], {
            'attempt_id': 'a' * 32,
            'execution': 'agent',
            'phase': 'running',
            'progress_seq': 2,
            'deadline_at': prep_attempt.deadline_of(
                session.prep_state).isoformat(),
            'result_pending': False,
            'cleanup_state': None,
            'recoverable': True,
        })
        # 旧 prep_progress 口径保持
        self.assertEqual(data['prep_progress']['total'], 1)
        self.assertEqual(data['prep_progress']['completed'], [self.pre.id])

    def test_secrets_plan_and_uncommitted_vars_not_exposed(self):
        session = self._session(self._state())
        blob = json.dumps(RecordSessionSerializer(session).data, ensure_ascii=False)
        for forbidden in (SECRET_VALUE, 'cookie-secret', 'secret_keys',
                          'secret_digests', 'entries', 'plan_fingerprint',
                          'storage_state', 'cancel_reason'):
            self.assertNotIn(forbidden, blob)
        # 安全提交的链变量仍可透出
        self.assertEqual(
            RecordSessionSerializer(session).data['pre_chain_vars'], {'user': 'u_1'})

    def test_recoverable_false_after_deadline_or_cleanup(self):
        past = (timezone.now() - timedelta(seconds=1)).isoformat()
        session = self._session(self._state(deadline_at=past))
        self.assertFalse(
            RecordSessionSerializer(session).data['prep_attempt']['recoverable'])
        session = self._session(self._state(
            internal_phase=prep_attempt.PHASE_FINISHED,
            cleanup_state=prep_attempt.CLEANUP_LOST))
        data = RecordSessionSerializer(session).data
        self.assertEqual(data['prep_attempt']['cleanup_state'], 'lost')
        self.assertFalse(data['prep_attempt']['recoverable'])
        session = self._session(self._state(execution=prep_attempt.EXECUTION_LOCAL))
        self.assertFalse(
            RecordSessionSerializer(session).data['prep_attempt']['recoverable'])

    def test_structured_error_whitelist(self):
        error = {
            'code': 'locator_failed', 'category': 'locator',
            'message': '元素定位失败', 'case_id': self.pre.id,
            'case_name': '前置登录', 'step_seq': 2, 'step_action': 'input',
            'error': '元素定位失败', 'screenshot': 'shot.png',
            'input_value': SECRET_VALUE, 'tag_html': '<input name="pwd">',
            'stack': 'Traceback (most recent call last): ...',
            'storage_state': {'cookies': []},
        }
        session = self._session(self._state(error=error))
        progress = RecordSessionSerializer(session).data['prep_progress']
        self.assertEqual(progress['error']['code'], 'locator_failed')
        self.assertEqual(progress['error']['category'], 'locator')
        self.assertEqual(progress['error']['message'], '元素定位失败')
        self.assertEqual(progress['error']['step_seq'], 2)
        for forbidden in ('input_value', 'tag_html', 'stack', 'storage_state'):
            self.assertNotIn(forbidden, progress['error'])
            self.assertNotIn(forbidden, json.dumps(progress, ensure_ascii=False))

    def test_legacy_error_shape_unchanged(self):
        """旧会话错误（无 code/category/message）保持原 6 键，不新增 None 键。"""
        error = {'case_id': self.pre.id, 'case_name': '前置登录',
                 'step_seq': 1, 'step_action': 'click', 'error': '定位失败',
                 'screenshot': 'data:image/jpeg;base64,xxx'}
        session = self._session(self._state(error=error))
        progress = RecordSessionSerializer(session).data['prep_progress']
        self.assertEqual(set(progress['error']), set(error))

    def test_invalid_attempt_identity_not_echoed(self):
        """异常 attempt_id（非协议字符集）不外发，避免脏数据回显。"""
        session = self._session(self._state(attempt_id='<script>alert(1)</script>'))
        self.assertIsNone(RecordSessionSerializer(session).data['prep_attempt'])

    def test_no_attempt_keeps_legacy_progress(self):
        session = RecordSession.objects.create(
            project=self.project, name='无前置', host=HOST, status='recording',
            created_by=self.user)
        data = RecordSessionSerializer(session).data
        self.assertIsNone(data['prep_attempt'])
        self.assertEqual(data['prep_progress']['total'], 0)
        self.assertEqual(data['prep_progress']['completed'], [])
        self.assertIsNone(data['prep_progress']['error'])


# ---------------- 无前置回归 ----------------

class NoPreCasesRegressionTest(TestCase, RedisMixin, EntryFixturesMixin):
    """无前置：Agent 直接 recording（配置无 pre_chain、不建 attempt）；本地零回归。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()

    def test_agent_without_pre_cases_stays_recording(self):
        with patch.object(agent_channel, 'send_command', return_value=91) as send:
            res = self.api.post(self.create_url, {'operation_id': _op(),
                'name': '无前置 Agent', 'host': HOST, 'agent': self.agent.id,
            }, format='json')
        self.assertEqual(res.status_code, 201, res.json())
        self.assertEqual(res.data['data']['status'], 'recording')
        self.assertEqual(res.data['data']['pre_cases'], [])
        self.assertIsNone(res.data['data']['prep_attempt'])
        session = RecordSession.objects.get(id=res.data['data']['id'])
        self.assertEqual(prep_attempt.state_of(session), {})
        payload = send.call_args.args[2]
        self.assertNotIn('pre_chain', payload['config'])

    @patch.object(recorder_views.recorder_service, 'start_session', return_value=True)
    def test_local_without_pre_cases_stays_recording(self, mock_start):
        res = self.api.post(self.create_url, {'operation_id': _op(),
            'name': '本地无前置', 'host': HOST,
        }, format='json')
        self.assertEqual(res.status_code, 201, res.json())
        self.assertEqual(res.data['data']['status'], 'recording')
        self.assertIsNone(res.data['data']['prep_attempt'])
        mock_start.assert_called_once()
