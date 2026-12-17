"""#128 D1 批二：录制创建 operation 化（幂等/指纹/状态机/认领三信号/截止扫描/核对函数）。

覆盖任务书批二测试口径：幂等重放矩阵（同 id 同参返回现状 / 异参 409 / 无 id 400，
三入口）；L1-L8 / A1-A5 迁移与设计 §4.6 六格矩阵逐格；认领三信号（有信号不扫 /
信号恢复退出候选 / 全无进入补偿）；截止扫描与重启恢复遗留；权限撤销 403/404 但
清理链完成；并发条件写单赢家；verify_session_processes_cleaned 真/伪两态（伪造
标签进程不误判 cleaned）；指纹不含 operation_id；cancel 对 agent+preparing 离线
受理即返回（收口交 scan_prep_attempts，D-6 推论）。

认领三信号一律 Redis（fakeredis 承载，patch redis_runtime 边界，不触真实 Redis）。
"""
import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

import fakeredis
from django.contrib.auth.models import User
from django.db import IntegrityError
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto import recorder_views
from apps.ui_auto.models import (
    Agent, RecordSession, RecordSessionOperation, TestCase as UiTestCase,
)
from apps.ui_auto.services import (
    agent_service, record_operation_service, redis_runtime,
)
from apps.ui_auto.services import recorder_service as recorder_service_module

HOST = 'https://example.com'
OP_URL = '/api/v1/ui/record-operations/'


def _uuid() -> str:
    return str(uuid.uuid4())


class RedisMixin:
    """operation 三信号依赖的运行态键走 fakeredis（不触真实 Redis）。"""

    def start_redis(self):
        self.redis = fakeredis.FakeStrictRedis(
            server=fakeredis.FakeServer(), decode_responses=True)
        for patcher in (
                patch.object(redis_runtime, 'get_client', return_value=self.redis),
                patch.object(redis_runtime, 'is_available', return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)


def _make_user_project(name):
    user = User.objects.create_user(username=f'op_{name}', password='12345')
    project = Project.objects.create(
        name=f'OP 项目 {name}', owner=user, created_by=user)
    return user, project


def _age(operation, seconds=3600):
    RecordSessionOperation.objects.filter(pk=operation.pk).update(
        updated_at=timezone.now() - timedelta(seconds=seconds))
    operation.refresh_from_db()


class OperationCreateEntryTest(TestCase, RedisMixin):
    """D-3 三入口无 id 400；幂等重放矩阵；L1-L3/A1-A3 派发迁移。"""

    def setUp(self):
        self.start_redis()
        self.api = APIClient()
        self.user, self.project = _make_user_project('entry')
        self.api.force_authenticate(self.user)
        self.create_url = f'/api/v1/ui/projects/{self.project.id}/record-sessions/'
        self.op_id = _uuid()

    def _payload(self, **overrides):
        payload = {'operation_id': self.op_id, 'name': 'OP 会话', 'host': HOST}
        payload.update(overrides)
        return payload

    def test_missing_operation_id_400_no_session(self):
        with patch.object(recorder_views.recorder_service, 'start_session',
                          return_value=True) as mock_start:
            res = self.api.post(self.create_url,
                                {'name': '无编排', 'host': HOST}, format='json')
        self.assertEqual(res.status_code, 400, res.json())
        self.assertIn('operation_id', res.data['message'])
        self.assertFalse(RecordSession.objects.filter(name='无编排').exists())
        mock_start.assert_not_called()

    def test_invalid_uuid_400(self):
        res = self.api.post(self.create_url, self._payload(operation_id='not-a-uuid'),
                            format='json')
        self.assertEqual(res.status_code, 400)

    @patch.object(recorder_views.recorder_service, 'start_session', return_value=True)
    def test_create_local_marks_started(self, mock_start):
        res = self.api.post(self.create_url, self._payload(), format='json')
        self.assertEqual(res.status_code, 201, res.json())
        self.assertEqual(res.data['data']['operation']['status'], 'started')
        operation = RecordSessionOperation.objects.get(operation_id=self.op_id)
        self.assertEqual(operation.status, 'started')  # L3
        self.assertEqual(operation.executor, 'local')
        self.assertEqual(operation.session_id, res.data['data']['id'])

    def test_replay_same_id_same_payload_idempotent(self):
        with patch.object(recorder_views.recorder_service, 'start_session',
                          return_value=True) as mock_start:
            first = self.api.post(self.create_url, self._payload(), format='json')
            second = self.api.post(self.create_url, self._payload(), format='json')
        self.assertEqual(first.status_code, 201, first.json())
        self.assertEqual(second.status_code, 200, second.json())
        self.assertEqual(second.data['data']['operation']['status'], 'started')
        self.assertEqual(second.data['data']['session']['id'],
                         first.data['data']['id'])
        self.assertEqual(RecordSession.objects.count(), 1)
        mock_start.assert_called_once()

    def test_same_id_different_payload_409(self):
        with patch.object(recorder_views.recorder_service, 'start_session',
                          return_value=True):
            self.assertEqual(self.api.post(
                self.create_url, self._payload(), format='json').status_code, 201)
            res = self.api.post(self.create_url,
                                self._payload(name='改过的名字'), format='json')
        self.assertEqual(res.status_code, 409, res.json())
        self.assertEqual(RecordSession.objects.count(), 1)  # 请求拒绝不落库

    def test_register_integrity_race_returns_existing_idempotent(self):
        """TC-O5 并发首建竞态：create 撞唯一索引的输家重查返回现状（幂等，不 500）。"""
        existing = RecordSessionOperation.objects.create(
            operation_id=self.op_id, project=self.project, created_by=self.user,
            executor='local', request_fingerprint=record_operation_service.compute_fingerprint(
                {'name': 'X', 'host': HOST}), status='started')
        none_qs = RecordSessionOperation.objects.none()
        real_qs = RecordSessionOperation.objects.filter(operation_id=self.op_id)
        calls = {'n': 0}

        def fake_filter(*args, **kwargs):
            calls['n'] += 1
            return none_qs if calls['n'] == 1 else real_qs

        with patch.object(RecordSessionOperation.objects, 'filter',
                          side_effect=fake_filter), \
                patch.object(RecordSessionOperation.objects, 'create',
                             side_effect=IntegrityError('duplicate key')):
            operation, conflict = record_operation_service.register_operation(
                project=self.project, user=self.user, executor='local', agent=None,
                operation_id=self.op_id, payload={'name': 'X', 'host': HOST})
        self.assertIsNone(conflict)  # 同 id 同参 → 幂等（视图映射 200 返回现状）
        self.assertEqual(operation.pk, existing.pk)

    def test_register_integrity_race_fingerprint_conflict(self):
        """并发首建输家重查后指纹不一致 → 仍 409（单赢家语义不被竞态绕过）。"""
        RecordSessionOperation.objects.create(
            operation_id=self.op_id, project=self.project, created_by=self.user,
            executor='local', request_fingerprint=record_operation_service.compute_fingerprint(
                {'name': 'Origin', 'host': HOST}), status='started')
        none_qs = RecordSessionOperation.objects.none()
        real_qs = RecordSessionOperation.objects.filter(operation_id=self.op_id)
        calls = {'n': 0}

        def fake_filter(*args, **kwargs):
            calls['n'] += 1
            return none_qs if calls['n'] == 1 else real_qs

        with patch.object(RecordSessionOperation.objects, 'filter',
                          side_effect=fake_filter), \
                patch.object(RecordSessionOperation.objects, 'create',
                             side_effect=IntegrityError('duplicate key')):
            operation, conflict = record_operation_service.register_operation(
                project=self.project, user=self.user, executor='local', agent=None,
                operation_id=self.op_id, payload={'name': 'Changed', 'host': HOST})
        self.assertEqual(conflict, 'fingerprint')
        self.assertEqual(operation.status, 'started')

    def test_fingerprint_ignores_operation_id(self):
        payload_a = {'operation_id': _uuid(), 'name': 'A', 'host': HOST}
        payload_b = {'operation_id': _uuid(), 'name': 'A', 'host': HOST}
        self.assertEqual(record_operation_service.compute_fingerprint(payload_a),
                         record_operation_service.compute_fingerprint(payload_b))
        self.assertNotEqual(
            record_operation_service.compute_fingerprint(payload_a),
            record_operation_service.compute_fingerprint({'name': 'B', 'host': HOST}))

    @patch('apps.ui_auto.services.agent_service.start_agent_session',
           return_value={'request_seq': 9})
    def test_create_agent_marks_started_executor_immutable(self, mock_dispatch):
        agent = Agent.objects.create(project=self.project, user=self.user,
                                     name='OP-Agent', status='online')
        res = self.api.post(self.create_url,
                            self._payload(agent=agent.id), format='json')
        self.assertEqual(res.status_code, 201, res.json())
        operation = RecordSessionOperation.objects.get(operation_id=self.op_id)
        self.assertEqual(operation.status, 'started')  # A3
        self.assertEqual(operation.executor, 'agent')
        self.assertEqual(operation.agent_id, agent.id)

    @patch('apps.ui_auto.services.agent_service.start_agent_session')
    def test_agent_busy_marks_failed_without_session(self, mock_dispatch):
        """A2：Agent 族失败（session 已由 _dispatch_to_agent 撤回）→ failed 无残留。"""
        agent = Agent.objects.create(project=self.project, user=self.user,
                                     name='OP-Agent2', status='online')
        mock_dispatch.side_effect = agent_service.AgentSessionBusy('忙')
        res = self.api.post(self.create_url,
                            self._payload(agent=agent.id), format='json')
        self.assertEqual(res.status_code, 409, res.json())
        self.assertFalse(RecordSession.objects.exists())
        operation = RecordSessionOperation.objects.get(operation_id=self.op_id)
        self.assertEqual(operation.status, 'failed')
        self.assertIsNone(operation.session_id)

    @patch('apps.ui_auto.services.agent_service.start_agent_session')
    def test_matrix_prep_attempt_conflict_409_failed(self, mock_dispatch):
        """§4.6 格 1：attempt 创建竞争 → 会话已删 → A2 failed，无残留。"""
        agent = Agent.objects.create(project=self.project, user=self.user,
                                     name='OP-Agent3', status='online')
        mock_dispatch.side_effect = agent_service.PrepAttemptConflict('竞争')
        res = self.api.post(self.create_url,
                            self._payload(agent=agent.id), format='json')
        self.assertEqual(res.status_code, 409)
        self.assertFalse(RecordSession.objects.exists())
        self.assertEqual(RecordSessionOperation.objects.get(
            operation_id=self.op_id).status, 'failed')

    @patch.object(recorder_views.recorder_service, 'start_session', return_value=True)
    def test_rerecord_requires_operation_id_and_passes_it(self, mock_start):
        case = UiTestCase.objects.create(project=self.project, name='重录用例',
                                         created_by=self.user)
        url = f'/api/v1/ui/cases/{case.id}/rerecord/'
        res = self.api.post(url, {'host': HOST}, format='json')
        self.assertEqual(res.status_code, 400, res.json())
        res = self.api.post(url, {'host': HOST, 'operation_id': self.op_id},
                            format='json')
        self.assertEqual(res.status_code, 201, res.json())
        operation = RecordSessionOperation.objects.get(operation_id=self.op_id)
        self.assertEqual(operation.status, 'started')
        self.assertEqual(operation.session.bound_case_id, case.id)


class OperationScanTest(TestCase, RedisMixin):
    """截止扫描：L4/L8 收口与补偿、认领三信号、指数退避、崩溃遗留。"""

    def setUp(self):
        self.start_redis()
        self.user, self.project = _make_user_project('scan')
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host=HOST, status='recording',
            created_by=self.user)

    def _operation(self, status='started', session=None, executor='local'):
        operation = RecordSessionOperation.objects.create(
            operation_id=uuid.uuid4(), project=self.project, created_by=self.user,
            executor=executor, request_fingerprint='f' * 64, status=status,
            session=session if session is not None else self.session)
        _age(operation)
        return operation

    def _scan(self, advance_seconds=0):
        return record_operation_service.scan_operations(
            now=timezone.now() + timedelta(seconds=advance_seconds))

    def _patch_cleanup(self, verify_ok=True):
        return (
            patch.object(recorder_service_module.RecordSessionService,
                         'stop_session', return_value=True),
            patch.object(recorder_service_module.RecordSessionService,
                         'verify_session_processes_cleaned',
                         return_value={'ok': verify_ok, 'matched': []}),
        )

    def test_started_timeout_no_claim_compensates_to_abandoned(self):
        """L5→L6：超时无认领 → 补偿停止 + 核对通过 → abandoned（cleanup_result 留痕）。"""
        operation = self._operation()
        stop_patch, verify_patch = self._patch_cleanup(verify_ok=True)
        with stop_patch, verify_patch:
            stats = self._scan()
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'abandoned')
        self.assertTrue(operation.cleanup_result['stop_ok'])
        self.assertTrue(operation.cleanup_result['resource_cleaned'])
        self.assertEqual(operation.cleanup_result['attempts'], 1)
        self.assertGreaterEqual(stats['abandoned'], 1)

    def test_verify_fail_stays_compensating_with_backoff(self):
        """L7：核对不过 → 留 compensating（不置终态）；退避期内不重复清理。"""
        operation = self._operation()
        stop_patch, verify_patch = self._patch_cleanup(verify_ok=False)
        with stop_patch, verify_patch:
            self._scan()
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'compensating')
        self.assertEqual(operation.cleanup_result['attempts'], 1)
        # 退避期内（2^1 × timeout 未到）不重试
        with stop_patch, verify_patch:
            stats = self._scan()
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'compensating')
        self.assertEqual(operation.cleanup_result['attempts'], 1)

    def test_claim_signal_blocks_compensation_and_recovers(self):
        """有信号不扫；信号过期（恢复窗口关闭）后重新进入候选。"""
        operation = self._operation()
        record_operation_service.mark_poll_claim(self.session.id, self.user.id)
        stop_patch, verify_patch = self._patch_cleanup(verify_ok=True)
        with stop_patch, verify_patch:
            self._scan()
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'started')  # 信号在：不进补偿
        self.redis.delete(f'{record_operation_service.POLL_CLAIM_PREFIX}'
                          f'{self.session.id}')
        with stop_patch, verify_patch:
            self._scan()
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'abandoned')  # 信号恢复窗口关闭后补偿

    def test_ws_claim_of_other_user_is_not_claim(self):
        """信号①②须为 created_by 本人：他人心跳不构成认领。"""
        other = User.objects.create_user(username='op_other', password='12345')
        operation = self._operation()
        record_operation_service.mark_ws_claim(self.session.id, other.id)
        record_operation_service.mark_poll_claim(self.session.id, other.id)
        stop_patch, verify_patch = self._patch_cleanup(verify_ok=True)
        with stop_patch, verify_patch:
            self._scan()
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'abandoned')

    def test_started_session_terminal_closes(self):
        """L4/A4：会话自然终态 → closed（normal_finish）。"""
        RecordSession.objects.filter(pk=self.session.pk).update(status='stopped')
        operation = self._operation()
        stats = self._scan()
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'closed')
        self.assertTrue(operation.cleanup_result['normal_finish'])
        self.assertGreaterEqual(stats['closed'], 1)

    def test_started_prep_failed_settles_only_without_claim(self):
        """prep_failed：有信号保持 started（可重试）；无认领+超时 → closed。"""
        RecordSession.objects.filter(pk=self.session.pk).update(status='prep_failed')
        operation = self._operation()
        record_operation_service.mark_ws_claim(self.session.id, self.user.id)
        self._scan()
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'started')
        self.redis.delete(f'{record_operation_service.WS_CLAIM_PREFIX}'
                          f'{self.session.id}')
        self._scan()
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'closed')

    def test_failed_with_live_session_compensates_l8(self):
        """L8：failed 悬空 recording 会话不豁免清理义务。"""
        operation = self._operation(status='failed')
        stop_patch, verify_patch = self._patch_cleanup(verify_ok=True)
        with stop_patch, verify_patch:
            self._scan()
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'abandoned')

    def test_pending_without_session_times_out_to_failed(self):
        """创建后派发前崩溃遗留（§六）：pending/dispatched 无会话超时 → failed。"""
        self.session = None
        RecordSession.objects.all().delete()
        operation = self._operation(status='dispatched')
        self._scan()
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'failed')

    def test_agent_executor_never_compensated(self):
        """D-2：Agent 路径离页不补偿（可恢复），扫描不触碰。"""
        agent = Agent.objects.create(project=self.project, user=self.user,
                                     name='OP-S-AG', status='online')
        operation = self._operation(executor='agent')
        RecordSessionOperation.objects.filter(pk=operation.pk).update(agent=agent)
        self._scan()
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'started')

    def test_concurrent_transition_single_winner(self):
        """并发条件写：pending→dispatched 单赢家（幂等重放防双会话的根基）。"""
        operation = self._operation(status='pending')
        self.assertTrue(record_operation_service.mark_dispatched(operation))
        self.assertFalse(record_operation_service.mark_dispatched(operation))
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'dispatched')

    def test_matrix_agent_attempt_lifecycle_via_session_terminal(self):
        """§4.6 格 3-6：attempt 任意迁移不改 operation，会话终态才收口。

        格 3 看门狗收口在实际实现里落 ``stopped``（finish_agent_session；
        设计稿的 failed 是 Agent 侧 outcome 词），故终态取样取平台合法枚举。
        """
        agent = Agent.objects.create(project=self.project, user=self.user,
                                     name='OP-M-AG', status='online')
        for session_status, expect in (
                ('preparing', 'started'),    # 格 4：断线重连窗口，保持 started
                ('stopped', 'closed'),       # 格 3：看门狗收口（stopped）
                ('prep_failed', 'closed'),   # 格 5：前置超时
                ('generated', 'closed')):    # 格 6：前置成功转录制后保存生成
            session = RecordSession.objects.create(
                project=self.project, name=f'M-{session_status}', host=HOST,
                status=session_status, agent=agent, created_by=self.user)
            operation = RecordSessionOperation.objects.create(
                operation_id=uuid.uuid4(), project=self.project,
                created_by=self.user, executor='agent', agent=agent,
                request_fingerprint='f' * 64, status='started', session=session)
            _age(operation)
            self._scan()
            operation.refresh_from_db()
            self.assertEqual(operation.status, expect, session_status)
            RecordSessionOperation.objects.filter(pk=operation.pk).delete()
            session.delete()


class OperationVerifyCleanedTest(TestCase, RedisMixin):
    """verify_session_processes_cleaned 真/伪两态（psutil mock，不杀进程）。"""

    def setUp(self):
        self.start_redis()
        self.user, self.project = _make_user_project('verify')
        self.service = recorder_service_module.RecordSessionService()

    def _proc(self, pid, argv):
        proc = MagicMock()
        proc.info = {'pid': pid, 'cmdline': argv}
        return proc

    def test_clean_when_no_process_and_no_mapping(self):
        with patch.object(recorder_service_module.psutil, 'process_iter',
                          return_value=[]):
            result = self.service.verify_session_processes_cleaned(4242)
        self.assertTrue(result['ok'])
        self.assertEqual(result['matched'], [])

    def test_forged_tag_process_not_misjudged_cleaned(self):
        """伪标签进程（ms-playwright 托管 Chromium + session 标签）必须判未清理。"""
        sid = 4242
        proc = self._proc(111, ['/opt/ms-playwright/chromium-1206/chrome',
                                '--headless', f'--uitest-record-session={sid}'])
        with patch.object(recorder_service_module.psutil, 'process_iter',
                          return_value=[proc]):
            result = self.service.verify_session_processes_cleaned(sid)
        self.assertFalse(result['ok'])
        self.assertEqual(result['matched'], [111])

    def test_live_redis_mapping_not_cleaned(self):
        self.redis.set('session:4242', 'local:1')
        with patch.object(recorder_service_module.psutil, 'process_iter',
                          return_value=[]):
            result = self.service.verify_session_processes_cleaned(4242)
        self.assertFalse(result['ok'])

    def test_unrelated_browser_not_matched(self):
        """用户日常浏览器（无 ms-playwright/标签）不误判。"""
        proc = self._proc(222, ['chrome.exe', '--profile-dir=Default'])
        with patch.object(recorder_service_module.psutil, 'process_iter',
                          return_value=[proc]):
            result = self.service.verify_session_processes_cleaned(4242)
        self.assertTrue(result['ok'])


class OperationQueryCancelTest(TestCase, RedisMixin):
    """查询/取消端点：归属三重校验、终态 409、local 补偿、agent 分支（D-4/D-6）。"""

    def setUp(self):
        self.start_redis()
        self.api = APIClient()
        self.user, self.project = _make_user_project('qc')
        self.api.force_authenticate(self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='QC', host=HOST, status='recording',
            created_by=self.user)

    def _operation(self, status='started', executor='local', session=None,
                   user=None, project=None):
        return RecordSessionOperation.objects.create(
            operation_id=uuid.uuid4(), project=project or self.project,
            created_by=user or self.user, executor=executor,
            request_fingerprint='f' * 64, status=status,
            session=session if session is not None else self.session)

    def test_detail_ok_and_poll_claim(self):
        operation = self._operation()
        res = self.api.get(f'{OP_URL}{operation.operation_id}/')
        self.assertEqual(res.status_code, 200, res.json())
        self.assertEqual(res.data['data']['status'], 'started')
        self.assertEqual(res.data['data']['session']['id'], self.session.id)
        self.assertEqual(
            self.redis.get(f'{record_operation_service.POLL_CLAIM_PREFIX}'
                           f'{self.session.id}'), str(self.user.id))

    def test_detail_cross_project_404_and_non_creator_403(self):
        other_user, other_project = _make_user_project('other')
        operation = self._operation(project=other_project, user=other_user)
        self.assertEqual(
            self.api.get(f'{OP_URL}{operation.operation_id}/').status_code, 404)
        mine = self._operation()
        with patch('apps.ui_auto.recorder_views.project_request_allowed',
                   return_value=True):
            self.api.force_authenticate(other_user)
            res = self.api.get(f'{OP_URL}{mine.operation_id}/')
        self.assertEqual(res.status_code, 403)
        self.api.force_authenticate(self.user)

    def test_cancel_terminal_409(self):
        operation = self._operation(status='abandoned')
        res = self.api.post(f'{OP_URL}{operation.operation_id}/cancel/', {},
                            format='json')
        self.assertEqual(res.status_code, 409)

    @patch.object(recorder_service_module.RecordSessionService,
                  'verify_session_processes_cleaned',
                  return_value={'ok': True, 'matched': []})
    def test_cancel_local_running_compensates(self, _mock_verify):
        operation = self._operation()
        res = self.api.post(f'{OP_URL}{operation.operation_id}/cancel/', {},
                            format='json')
        self.assertEqual(res.status_code, 200, res.json())
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'abandoned')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'stopped')

    def test_cancel_local_session_stopped_closes(self):
        RecordSession.objects.filter(pk=self.session.pk).update(status='stopped')
        operation = self._operation()
        res = self.api.post(f'{OP_URL}{operation.operation_id}/cancel/', {},
                            format='json')
        self.assertEqual(res.status_code, 200)
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'closed')

    def _agent_setup(self, session_status, agent_status='online'):
        agent = Agent.objects.create(project=self.project, user=self.user,
                                     name='QC-Agent', status=agent_status)
        RecordSession.objects.filter(pk=self.session.pk).update(
            status=session_status, agent=agent)
        return agent, self._operation(executor='agent')

    def test_cancel_agent_preparing_offline_accepted_without_dispatch(self):
        """D-6 推论：agent+preparing 且 Agent 离线 → 受理即返回，收口交扫描。"""
        agent, operation = self._agent_setup('preparing', agent_status='offline')
        with patch.object(agent_service, 'cancel_agent_prep') as mock_cancel:
            res = self.api.post(f'{OP_URL}{operation.operation_id}/cancel/', {},
                                format='json')
        self.assertEqual(res.status_code, 200, res.json())
        mock_cancel.assert_not_called()
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'started')  # 收口交 attempt 截止扫描

    def test_cancel_agent_preparing_online_dispatches_cancel(self):
        agent, operation = self._agent_setup('preparing')
        with patch.object(agent_service, 'cancel_agent_prep',
                          return_value={'cancelled': True}) as mock_cancel:
            res = self.api.post(f'{OP_URL}{operation.operation_id}/cancel/', {},
                                format='json')
        self.assertEqual(res.status_code, 200)
        mock_cancel.assert_called_once()

    def test_cancel_agent_recording_not_touched(self):
        """D-4：agent+recording 可恢复，取消不动作、operation 保持 started。"""
        agent, operation = self._agent_setup('recording')
        with patch.object(agent_service, 'cancel_agent_prep') as mock_cancel:
            res = self.api.post(f'{OP_URL}{operation.operation_id}/cancel/', {},
                                format='json')
        self.assertEqual(res.status_code, 200)
        mock_cancel.assert_not_called()
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'started')
