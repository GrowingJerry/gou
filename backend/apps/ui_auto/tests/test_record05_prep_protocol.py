"""WP3：前置 WS 上行协议、协调与状态门禁。

覆盖任务书 WP3：``consumers._handle_message`` 路由 prep_started/progress/result/ack 与
扩展 session_ready/session_state、未知上行不得静默成功；逐条校验 Agent/项目/会话归属、
attempt、指纹、字段白名单与当前阶段；prep_started 只证明存活并撤销 30s ready 看门狗；
progress 单调；prep_result 成功暂存待 arm 并提交变量、重复幂等、失败进入清理协调；
arm_recorder 门禁与通道失败回滚；session_ready 带 attempt 的条件写与迟到失败不倒写；
session_state.preparation 只对账不重跑；stop_session/prep_ack 分离取消/结果/清理；
错误分类与脱敏（无 URL 查询/secret/Token/storage state/input_value/tag_html/堆栈/HTML）；
普通 recording/capture/pick 不串扰。

不覆盖（任务书边界）：agent_runtime 与浏览器执行（WP4）、三入口与前端（WP5）；本模块
不解除 Agent＋pre_cases 400，也不改 step_executor/public。
"""
import asyncio
import json
import shutil
import tempfile
import threading
import time
from datetime import timedelta
from unittest.mock import MagicMock, patch

import fakeredis
from channels.db import database_sync_to_async
from channels.layers import InMemoryChannelLayer
from channels.testing import WebsocketCommunicator
from django.contrib.auth.models import User
from rest_framework.test import APIClient
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.core.models import Project
from apps.ui_auto import consumers
from apps.ui_auto.apps import _restore_windows_event_loop_policy
from apps.ui_auto.consumers import AgentConsumer
from apps.ui_auto.models import (
    Agent, AuthProfile, RecordSession, RecordStep, TestCase as UiTestCase,
)
from apps.ui_auto.services import (
    agent_channel, agent_service, batch_pick_service, prep_attempt, prep_protocol,
    redis_runtime,
)
from apps.ui_auto.services.recorder_service import RecordSessionService
from config.asgi import application

# channels.testing 连带导入 daphne 会把 Windows 全局事件循环策略切到 Selector，
# 影响同进程后续依赖 asyncio 子进程的用例（与 test_agent03_ws 同口径恢复）。
_restore_windows_event_loop_policy()

IN_MEMORY_LAYER = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}}
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_prep_protocol_')

HOST = 'https://example.com'
PRE_HOST = 'https://pre.example.com'
SECRET_KEY = 'login_pwd'
SECRET_VALUE = 'pw-WP3-4a71bd'
AUTH_COOKIE = 'tok-WP3-71c9'

ATTEMPT = 'a' * 32
OTHER_ATTEMPT = 'b' * 32
FINGERPRINT = 'f' * 64


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


def _make_pre(project, user, *, name='前置登录', secrets=None, steps=None):
    """录制形态前置：用例 + 来源会话（有步骤），可带 secret。"""
    pre = UiTestCase.objects.create(
        project=project, name=name, created_by=user, secrets=secrets or {})
    source = RecordSession.objects.create(
        project=project, name=f'{name}-来源', host=PRE_HOST, status='stopped',
        bound_case=pre, created_by=user)
    for seq, data in enumerate(
            steps or [{'action': 'click', 'method': 'css selector',
                       'value': '#login'}], start=1):
        RecordStep.objects.create(session=source, seq=seq, **data)
    return pre, source


class RedisMixin:
    """运行态键走 fakeredis（不触真实 Redis；映射/看门狗断言依赖它）。"""

    def start_redis(self):
        self.redis = fakeredis.FakeStrictRedis(
            server=fakeredis.FakeServer(), decode_responses=True)
        for patcher in (
                patch.object(redis_runtime, 'get_client', return_value=self.redis),
                patch.object(redis_runtime, 'is_available', return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)


class PrepFixturesMixin:
    def make_fixtures(self):
        self.user = User.objects.create_user(username='wp3_user', password='12345')
        self.project = Project.objects.create(
            name='WP3 项目', owner=self.user, created_by=self.user)
        self.agent = Agent.objects.create(
            project=self.project, user=self.user, name='Agent-WP3', status='online',
            token_hash=agent_service.hash_secret('wp3-token'),
            token_expires_at=timezone.now() + timedelta(days=90))
        self.secrets = {SECRET_KEY: SECRET_VALUE}
        self.pre, self.source = _make_pre(
            self.project, self.user, secrets=self.secrets)
        self.auth = AuthProfile.objects.create(
            project=self.project, host=HOST, name='WP3 登录态',
            storage_state={'cookies': [{'name': 'sid', 'value': AUTH_COOKIE}]},
            last_refreshed_at=timezone.now())

    def make_prep_session(self, *, status='preparing', with_attempt=True,
                          deadline_at=None, pre_cases=None):
        session = RecordSession.objects.create(
            project=self.project, name='WP3 主会话', host=HOST, status=status,
            pre_cases=pre_cases if pre_cases is not None else [self.pre.id],
            auth_profile=self.auth, created_by=self.user, agent=self.agent)
        if with_attempt:
            self.start_attempt(session, deadline_at=deadline_at)
        return session

    def start_attempt(self, session, *, deadline_at=None):
        """按当前计划创建 attempt（与 ensure_agent_attempt 同口径，含敏感材料）。"""
        plan = RecordSessionService().build_pre_chain_plan(session)
        fingerprint = prep_attempt.plan_fingerprint(plan)
        attempt = prep_attempt.create_attempt(
            session.id, plan_fingerprint=fingerprint,
            deadline_at=deadline_at or (timezone.now() + timedelta(minutes=10)),
            total=len(plan['entries']), estimated_ms=plan['estimated_ms'],
            execution=prep_attempt.EXECUTION_AGENT, agent_id=self.agent.id,
            secrets=[entry.get('secrets') for entry in plan['entries']])
        assert attempt is not None, 'attempt 创建失败（会话状态/竞争）'
        session.refresh_from_db()
        return attempt['attempt_id'], fingerprint

    def prep_state(self, session):
        session.refresh_from_db()
        return prep_attempt.state_of(session)


# ---------------- 纯协议契约 ----------------

class PrepProtocolContractTest(SimpleTestCase):
    """3.1／3.2／3.7／3.9：方向、字段白名单、preparation 契约与脱敏。"""

    def test_upstream_message_types_and_required_fields(self):
        """四类前置上行消息（arm_recorder 只能下行）；必填缺失/未知字段均拒绝。"""
        self.assertEqual(set(prep_protocol.PREP_MESSAGE_TYPES),
                         {'prep_started', 'prep_progress', 'prep_result', 'prep_ack'})
        self.assertNotIn('arm_recorder', prep_protocol.PREP_MESSAGE_TYPES)
        with self.assertRaises(prep_protocol.PrepProtocolRejected):
            prep_protocol.check_message('arm_recorder', {'attempt_id': ATTEMPT})
        valid = {
            'prep_started': {'session_id': 1, 'attempt_id': ATTEMPT,
                             'plan_fingerprint': FINGERPRINT},
            'prep_progress': {'session_id': 1, 'attempt_id': ATTEMPT,
                              'progress_seq': 1},
            'prep_result': {'session_id': 1, 'attempt_id': ATTEMPT,
                            'plan_fingerprint': FINGERPRINT, 'ok': True},
            'prep_ack': {'session_id': 1, 'attempt_id': ATTEMPT,
                         'cleanup_state': 'cleaned'},
        }
        for message_type, payload in valid.items():
            prep_protocol.check_message(message_type, payload)
            for key in list(payload):
                missing = {k: v for k, v in payload.items() if k != key}
                with self.assertRaises(prep_protocol.PrepProtocolRejected):
                    prep_protocol.check_message(message_type, missing)
            extra = dict(payload, entries=[{'case_id': 1}])
            with self.assertRaises(prep_protocol.PrepProtocolRejected):
                prep_protocol.check_message(message_type, extra)

    def test_payload_type_validation_is_strict(self):
        """类型不做宽松转换：非法 attempt/指纹/progress_seq/ok/cleanup_state 直接拒绝。"""
        with self.assertRaises(prep_protocol.PrepProtocolRejected):
            prep_protocol.attempt_id_of({'attempt_id': 'short'})
        with self.assertRaises(prep_protocol.PrepProtocolRejected):
            prep_protocol.plan_fingerprint_of({'plan_fingerprint': 'abc'})
        with self.assertRaises(prep_protocol.PrepProtocolRejected):
            prep_protocol.progress_of({'progress_seq': 0})
        with self.assertRaises(prep_protocol.PrepProtocolRejected):
            prep_protocol.progress_of({'progress_seq': True})
        with self.assertRaises(prep_protocol.PrepProtocolRejected):
            prep_protocol.ok_of({'ok': 'true'})
        with self.assertRaises(prep_protocol.PrepProtocolRejected):
            prep_protocol.cleanup_state_of({'cleanup_state': 'done'})
        with self.assertRaises(prep_protocol.PrepProtocolRejected):
            prep_protocol.progress_of({'progress_seq': 1, 'completed': ['x']})

    def test_preparation_whitelist_only_nonsensitive_identity(self):
        """preparation 只允许 attempt/指纹/阶段/序号/结果待收，含秘密键即拒绝。"""
        preparation = {'attempt_id': ATTEMPT, 'plan_fingerprint': FINGERPRINT,
                       'phase': 'running', 'progress_seq': 2,
                       'result_pending': False}
        parsed = prep_protocol.preparation_of({'preparation': preparation})
        self.assertEqual(sorted(parsed), sorted(prep_protocol.PREPARATION_KEYS))
        for forbidden in ('secrets', 'storage_state', 'chain_vars', 'entries', 'token'):
            with self.assertRaises(prep_protocol.PrepProtocolRejected):
                prep_protocol.preparation_of(
                    {'preparation': dict(preparation, **{forbidden: 'x'})})

    def test_error_categories_are_whitelisted(self):
        """类别覆盖设计 7.3 九类；未知类别收敛为 protocol，不回显原值。"""
        self.assertEqual(set(prep_protocol.ERROR_CATEGORIES), {
            'navigation', 'locator', 'assertion', 'timeout', 'browser_lost',
            'protocol', 'permission', 'sensitive_data', 'cancelled'})
        for category in prep_protocol.ERROR_CATEGORIES:
            error = prep_protocol.sanitize_prep_error(
                {'code': 'step_failed', 'category': category, 'message': '失败'})
            self.assertEqual(error['category'], category)
        fallback = prep_protocol.sanitize_prep_error(
            {'category': 'weird', 'message': '失败'})
        self.assertEqual(fallback['category'], 'protocol')
        self.assertNotIn('weird', json.dumps(fallback, ensure_ascii=False))

    def test_error_sanitization_strips_sensitive_material(self):
        """脱敏：URL 查询串、secret、Token、input_value、tag_html、堆栈、HTML 均不落库。"""
        raw = {
            'code': 'locator_failed',
            'category': 'locator',
            'message': ('https://app.example.com/login?token=abc123#/x 打不开；'
                        'Authorization: Bearer sk-live-9f3c1a；'
                        '<div class="err">密码 pw-WP3-4a71bd</div>'),
            'input_value': SECRET_VALUE,
            'tag_html': '<input name="pwd">',
            'stack': 'Traceback (most recent call last): ...',
            'html': '<html><body>secret</body></html>',
        }
        error = prep_protocol.sanitize_prep_error(
            raw, secrets=[SECRET_VALUE, AUTH_COOKIE])
        text = json.dumps(error, ensure_ascii=False)
        self.assertEqual(set(error) - {'case_id', 'step_seq', 'screenshot'},
                         {'code', 'category', 'message'})
        for forbidden in ('token=abc123', '#/x', 'sk-live-9f3c1a', SECRET_VALUE,
                          AUTH_COOKIE, 'pwd', 'Traceback', '<div', '<html>',
                          'password'):
            self.assertNotIn(forbidden, text)
        self.assertIn('https://app.example.com/login', text)
        self.assertIn(prep_protocol.REDACTED, text)
        self.assertEqual(error['category'], 'locator')

    def test_screenshot_data_url_and_query_dropped(self):
        """截图只保留短路径；data URL/查询串不进入错误载荷。"""
        error = prep_protocol.sanitize_prep_error({
            'message': '失败',
            'screenshot': 'data:image/png;base64,AAAA',
        })
        self.assertNotIn('screenshot', error)
        error = prep_protocol.sanitize_prep_error({
            'message': '失败',
            'screenshot': '/shots/s1.png?token=abc&x=1',
        })
        self.assertEqual(error['screenshot'], '/shots/s1.png')

    def test_state_error_keeps_legacy_card_fields_only(self):
        """prep_state.error 白名单：结构化 code/category/message + 旧卡片 error 字段。"""
        state_error = prep_protocol.prepare_state_error({
            'code': 'nav_failed', 'category': 'navigation', 'message': '打不开',
            'case_id': 7, 'step_seq': 2, 'secrets': {'a': 'b'},
            'input_value': SECRET_VALUE,
        })
        self.assertEqual(set(state_error), set(prep_protocol.STATE_ERROR_KEYS))
        self.assertEqual(state_error['error'], '打不开')
        self.assertEqual(state_error['message'], '打不开')
        self.assertNotIn(SECRET_VALUE, json.dumps(state_error, ensure_ascii=False))


# ---------------- 逐条身份/阶段校验 ----------------

class PrepMessageGuardTest(TransactionTestCase, RedisMixin, PrepFixturesMixin):
    """3.2：归属、attempt、指纹、阶段逐条校验与脱敏拒绝（Consumer 经线程池落库）。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self.session = self.make_prep_session()
        state = self.prep_state(self.session)
        self.attempt_id = state['attempt_id']
        self.fingerprint = state['plan_fingerprint']
        self.consumer = AgentConsumer()
        self.consumer.agent = self.agent
        self.consumer.agent_id = self.agent.id
        self.rejected = []

        async def _record(_consumer, rejected, payload=None):
            self.rejected.append(rejected)

        patcher = patch.object(consumers, '_send_protocol_error', side_effect=_record)
        patcher.start()
        self.addCleanup(patcher.stop)

    def send(self, message_type, payload):
        self.rejected.clear()
        asyncio.run(self.consumer._on_prep_message(message_type, payload))
        return self.rejected

    def started_payload(self, **overrides):
        payload = {'session_id': self.session.id, 'attempt_id': self.attempt_id,
                   'plan_fingerprint': self.fingerprint}
        payload.update(overrides)
        return payload

    def test_foreign_project_session_rejected_without_leaking(self):
        """跨项目会话按权限拒绝，且拒绝文本不含 id/载荷内容。"""
        other_user = User.objects.create_user(username='wp3_other', password='12345')
        other_project = Project.objects.create(
            name='WP3 外部项目', owner=other_user, created_by=other_user)
        other_agent = Agent.objects.create(
            project=other_project, user=other_user, name='Agent-X', status='online',
            token_hash=agent_service.hash_secret('other-token'),
            token_expires_at=timezone.now() + timedelta(days=90))
        other_session = RecordSession.objects.create(
            project=other_project, name='外部会话', host=HOST, status='preparing',
            pre_cases=[self.pre.id], created_by=other_user, agent=other_agent)
        rejected = self.send('prep_started', self.started_payload(
            session_id=other_session.id))
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0].code, 'session_not_found')
        self.assertEqual(rejected[0].category, 'permission')
        payload = rejected[0].as_payload(session_id=other_session.id)
        self.assertNotIn(str(other_session.id), payload['message'])
        self.assertNotIn(other_agent.name, payload['message'])

    def test_session_of_other_agent_same_project_rejected(self):
        """同项目但归属其它 Agent 的会话同样拒绝（不串扰）。"""
        other_agent = Agent.objects.create(
            project=self.project, user=self.user, name='Agent-B', status='online',
            token_hash=agent_service.hash_secret('b-token'),
            token_expires_at=timezone.now() + timedelta(days=90))
        other_session = self.make_prep_session(pre_cases=[self.pre.id])
        RecordSession.objects.filter(id=other_session.id).update(agent=other_agent)
        rejected = self.send('prep_started', self.started_payload(
            session_id=other_session.id))
        self.assertEqual([e.code for e in rejected], ['session_not_found'])

    def test_old_attempt_and_missing_attempt_rejected(self):
        """旧 attempt / 无 attempt（含 pick 负数会话）不驱动任何状态。"""
        rejected = self.send('prep_started', self.started_payload(
            attempt_id=OTHER_ATTEMPT))
        self.assertEqual([e.code for e in rejected], ['attempt_mismatch'])
        self.assertEqual(self.prep_state(self.session)['internal_phase'],
                         prep_attempt.PHASE_DISPATCHED)
        for session_id in (-5, 0):
            rejected = self.send('prep_started', self.started_payload(
                session_id=session_id))
            # 负数命名空间（pick/capture）与非法 id 均在字段层拒绝，不进入会话查询
            self.assertEqual([e.code for e in rejected], ['invalid_payload'])

    def test_fingerprint_mismatch_rejected(self):
        """非法/不匹配指纹拒绝，状态不前进。"""
        rejected = self.send('prep_started', self.started_payload(
            plan_fingerprint='0' * 64))
        self.assertEqual([e.code for e in rejected], ['fingerprint_mismatch'])
        self.assertEqual(self.prep_state(self.session)['internal_phase'],
                         prep_attempt.PHASE_DISPATCHED)
        rejected = self.send('prep_started', self.started_payload(
            plan_fingerprint='not-a-fingerprint'))
        self.assertEqual([e.code for e in rejected], ['invalid_payload'])

    def test_unknown_field_rejected(self):
        """未知字段不得被静默忽略（含计划/秘密形态的扩展字段）。"""
        rejected = self.send('prep_started', self.started_payload(entries=[{'x': 1}]))
        self.assertEqual([e.code for e in rejected], ['invalid_payload'])
        self.assertEqual(self.prep_state(self.session)['internal_phase'],
                         prep_attempt.PHASE_DISPATCHED)

    def test_non_prep_kind_session_and_sessionless_messages_rejected(self):
        """pick/capture（负数命名空间）与非本会话 id 不进入前置协调。"""
        for session_id in (-101, -202):
            rejected = self.send('prep_ack', {
                'session_id': session_id, 'attempt_id': self.attempt_id,
                'cleanup_state': 'cleaned'})
            self.assertEqual([e.code for e in rejected], ['invalid_payload'])
        rejected = self.send('prep_ack', {'session_id': 999999,
                                         'attempt_id': self.attempt_id,
                                         'cleanup_state': 'cleaned'})
        self.assertEqual([e.code for e in rejected], ['session_not_found'])


# ---------------- 存活、进度与看门狗 ----------------

class PrepStartedProgressTest(TestCase, RedisMixin, PrepFixturesMixin):
    """3.3：prep_started 只证明存活（不开录）+ 撤销 30s ready 看门狗；进度单调。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self.session = self.make_prep_session()
        self.state = self.prep_state(self.session)
        self.attempt_id = self.state['attempt_id']
        self.fingerprint = self.state['plan_fingerprint']

    def started(self, **overrides):
        payload = {'session_id': self.session.id, 'attempt_id': self.attempt_id,
                   'plan_fingerprint': self.fingerprint}
        payload.update(overrides)
        agent_service.accept_prep_started(self.agent, payload)

    def test_started_marks_running_without_recording(self):
        """就绪只落到 running：会话仍 preparing、无链变量、看门狗标记被撤销。"""
        agent_channel.mark_dispatch_pending(self.session.id)
        self.started()
        state = self.prep_state(self.session)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_RUNNING)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')
        self.assertIsNone(agent_channel.read_dispatch_pending(self.session.id))
        self.assertEqual(self.session.pre_chain_vars, {})

    def test_started_is_idempotent(self):
        """重复 started 幂等（回到 running，不回退/不报错）。"""
        self.started()
        first = self.prep_state(self.session)
        agent_service.accept_prep_started(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'plan_fingerprint': self.fingerprint})
        second = self.prep_state(self.session)
        self.assertEqual(second['internal_phase'], prep_attempt.PHASE_RUNNING)
        self.assertEqual(first['version'], second['version'])

    def test_started_after_finished_phase_rejected(self):
        """已收口 attempt 的 started 不倒退状态。"""
        agent_service.accept_prep_started(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'plan_fingerprint': self.fingerprint})
        prep_attempt.record_failure(self.session.id, attempt_id=self.attempt_id,
                                   cancel_reason='failed')
        with self.assertRaises(prep_protocol.PrepProtocolRejected) as ctx:
            agent_service.accept_prep_started(self.agent, {
                'session_id': self.session.id, 'attempt_id': self.attempt_id,
                'plan_fingerprint': self.fingerprint})
        self.assertEqual(ctx.exception.code, 'phase_conflict')
        self.assertEqual(self.prep_state(self.session)['internal_phase'],
                         prep_attempt.PHASE_CLEANUP_PENDING)

    def test_progress_monotonic_and_bounds(self):
        """只接受递增序号；旧序号/重复/越界不倒退。"""
        self.started()
        agent_service.accept_prep_progress(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'progress_seq': 1, 'current_index': 1, 'current_case_id': self.pre.id,
            'completed': [self.pre.id]})
        state = self.prep_state(self.session)
        self.assertEqual(state['progress_seq'], 1)
        self.assertEqual(state['completed'], [self.pre.id])
        # 重复序号：状态不变
        agent_service.accept_prep_progress(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'progress_seq': 1, 'current_index': 0, 'completed': []})
        self.assertEqual(self.prep_state(self.session), state)
        # 越界 current_index：忽略，不回退
        agent_service.accept_prep_progress(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'progress_seq': 2, 'current_index': 99})
        self.assertEqual(self.prep_state(self.session), state)
        # 合法递增
        agent_service.accept_prep_progress(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'progress_seq': 2, 'current_index': 1})
        self.assertEqual(self.prep_state(self.session)['progress_seq'], 2)

    def test_progress_with_old_attempt_rejected(self):
        """旧 attempt 的进度回执拒绝，不改状态。"""
        with self.assertRaises(prep_protocol.PrepProtocolRejected) as ctx:
            agent_service.accept_prep_progress(self.agent, {
                'session_id': self.session.id, 'attempt_id': OTHER_ATTEMPT,
                'progress_seq': 5})
        self.assertEqual(ctx.exception.code, 'attempt_mismatch')
        self.assertEqual(self.prep_state(self.session)['progress_seq'], 0)

    def test_long_prep_not_killed_by_ready_watchdog(self):
        """长前置不被 30s「派发未就绪」看门狗误收口；普通无 attempt 会话仍会收口。"""
        stale = int(time.time()) - 240
        self.redis.set(agent_channel.dispatch_key(self.session.id), str(stale), ex=300)
        agent_service.accept_prep_started(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'plan_fingerprint': self.fingerprint})
        RecordSession.objects.filter(id=self.session.id).update(status='recording')
        self.redis.set(agent_channel.dispatch_key(self.session.id), str(stale), ex=300)
        self.assertEqual(agent_service.scan_stuck_dispatches(now=timezone.now()), [])
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'recording')

        plain = RecordSession.objects.create(
            project=self.project, name='普通会话', host=HOST, status='recording',
            created_by=self.user, agent=self.agent)
        self.redis.set(agent_channel.dispatch_key(plain.id), str(stale), ex=300)
        self.assertIn(plain.id, agent_service.scan_stuck_dispatches(now=timezone.now()))


# ---------------- 结果、arm 与变量 ----------------

class PrepResultArmTest(TestCase, RedisMixin, PrepFixturesMixin):
    """3.4／3.5：成功暂存待 arm + 变量提交；失败清理协调；重复幂等；arm 门禁。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self.session = self.make_prep_session()
        state = self.prep_state(self.session)
        self.attempt_id = state['attempt_id']
        self.fingerprint = state['plan_fingerprint']
        # 模拟已下发：Agent 占用映射（收口断言依赖「结果 ≠ 清理」）
        self.assertTrue(agent_channel.acquire_session_map(
            self.agent.id, self.session.id))
        agent_service.accept_prep_started(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'plan_fingerprint': self.fingerprint})

    def result(self, *, ok=True, error=None, chain_vars=None, **overrides):
        payload = {'session_id': self.session.id, 'attempt_id': self.attempt_id,
                   'plan_fingerprint': self.fingerprint, 'ok': ok}
        if error is not None:
            payload['error'] = error
        if chain_vars is not None:
            payload['chain_vars'] = chain_vars
        payload.update(overrides)
        return agent_service.accept_prep_result(self.agent, payload)

    def test_success_commits_vars_and_arms(self):
        """成功结果提交变量后进入 arming（arm 载荷由调用方下发），不等于开录。"""
        out = self.result(chain_vars={'welcome': '你好', 'blank': '  '})
        self.assertEqual(out['action'], 'accepted')
        self.assertEqual(out['arm'], {'session_id': self.session.id,
                                      'attempt_id': self.attempt_id})
        self.session.refresh_from_db()
        self.assertEqual(self.session.pre_chain_vars, {'welcome': '你好'})
        self.assertEqual(self.session.status, 'preparing')
        state = self.prep_state(self.session)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_ARMING)
        self.assertFalse(state['result_pending'])
        self.assertNotIn(SECRET_VALUE, json.dumps(state, ensure_ascii=False))
        self.assertNotIn(AUTH_COOKIE, json.dumps(state, ensure_ascii=False))

    def test_success_sanitizes_and_never_stores_secrets(self):
        """变量只按服务端计划的可信集合校验，秘密/存储态不入库不入状态。"""
        out = self.result(chain_vars={'welcome': '你好'})
        self.assertEqual(out['action'], 'accepted')
        dump = json.dumps(self.prep_state(self.session), ensure_ascii=False)
        self.assertNotIn(SECRET_VALUE, dump)
        self.assertNotIn(AUTH_COOKIE, dump)

    def test_success_with_secret_variable_fails_closed(self):
        """变量命中敏感值 → 不提交、不 arm，按 sensitive_data 失败收口。"""
        out = self.result(chain_vars={'leak': f'前缀{SECRET_VALUE}'})
        self.assertEqual(out['action'], 'failed')
        self.assertEqual(out['stop']['reason'], 'sensitive_data')
        self.session.refresh_from_db()
        self.assertEqual(self.session.pre_chain_vars, {})
        self.assertEqual(self.session.status, 'prep_failed')
        state = self.prep_state(self.session)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_CLEANUP_PENDING)
        self.assertEqual(state['error']['category'], 'sensitive_data')
        self.assertNotIn(SECRET_VALUE, json.dumps(state, ensure_ascii=False))

    def test_success_after_deadline_rejected(self):
        """截止后成功结果拒绝（timeout），不 arm、不开录。"""
        expired = self.make_prep_session(
            deadline_at=timezone.now() - timedelta(seconds=1))
        state = self.prep_state(expired)
        with self.assertRaises(prep_protocol.PrepProtocolRejected) as ctx:
            agent_service.accept_prep_result(self.agent, {
                'session_id': expired.id, 'attempt_id': state['attempt_id'],
                'plan_fingerprint': state['plan_fingerprint'], 'ok': True,
                'chain_vars': {}})
        self.assertEqual(ctx.exception.code, 'deadline_expired')
        self.assertEqual(ctx.exception.category, 'timeout')
        expired.refresh_from_db()
        self.assertEqual(expired.status, 'preparing')
        self.assertEqual(expired.pre_chain_vars, {})

    def test_success_after_cancel_rejected(self):
        """取消先收口则迟到成功失效（不 arm、不写变量）。"""
        agent_service.cancel_agent_prep(self.session, reason='cancelled')
        with self.assertRaises(prep_protocol.PrepProtocolRejected) as ctx:
            self.result(chain_vars={'a': 'b'})
        self.assertEqual(ctx.exception.code, 'attempt_cancelled')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')
        self.assertEqual(self.session.pre_chain_vars, {})

    def test_duplicate_success_idempotent_and_rearm_after_channel_failure(self):
        """重复结果不重复写变量，但幂等补发 arm（arming 阶段也不丢 arm）。"""
        self.result(chain_vars={'a': 'b'})
        first = self.prep_state(self.session)
        duplicate = self.result(chain_vars={'a': 'b'})
        self.assertEqual(duplicate['action'], 'duplicate')
        self.assertEqual(duplicate['arm'], {'session_id': self.session.id,
                                           'attempt_id': self.attempt_id})
        second = self.prep_state(self.session)
        self.assertEqual(first['version'], second['version'])
        self.session.refresh_from_db()
        self.assertEqual(self.session.pre_chain_vars, {'a': 'b'})

        self.assertTrue(agent_service.revert_arm(self.session.id, self.attempt_id))
        recovered = self.result(chain_vars={'a': 'b'})
        self.assertEqual(recovered['action'], 'duplicate')
        self.assertEqual(recovered['arm'], {'session_id': self.session.id,
                                           'attempt_id': self.attempt_id})
        self.assertEqual(self.prep_state(self.session)['internal_phase'],
                         prep_attempt.PHASE_ARMING)

    def test_arm_gate_requires_current_success_attempt(self):
        """arm 门禁：未成功/已取消/非当前 attempt/截止后一律不下发。"""
        self.assertEqual(agent_service.prepare_arm(self.session.id, self.attempt_id),
                         {'armed': False, 'reason': 'phase_conflict'})
        self.assertEqual(agent_service.prepare_arm(self.session.id, OTHER_ATTEMPT),
                         {'armed': False, 'reason': 'attempt_mismatch'})
        self.result(chain_vars={})
        agent_service.cancel_agent_prep(self.session, reason='cancelled')
        self.assertEqual(agent_service.prepare_arm(self.session.id, self.attempt_id),
                         {'armed': False, 'reason': 'cancelled'})

    def test_failure_enters_cleanup_with_sanitized_error_and_keeps_occupancy(self):
        """失败结果只进入清理协调（不释放映射），错误脱敏后落 prep_state。"""
        out = self.result(ok=False, error={
            'code': 'nav_timeout', 'category': 'navigation',
            'message': '打开 https://pre.example.com/login?pwd=x 超时',
            'input_value': SECRET_VALUE, 'tag_html': '<input>',
            'stack': 'Traceback ...'})
        self.assertEqual(out['action'], 'failed')
        self.assertEqual(out['stop']['reason'], 'failed')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')
        state = self.prep_state(self.session)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_CLEANUP_PENDING)
        dump = json.dumps(state, ensure_ascii=False)
        self.assertNotIn('pwd=x', dump)
        self.assertNotIn(SECRET_VALUE, dump)
        self.assertNotIn('Traceback', dump)
        self.assertNotIn('<input>', dump)
        self.assertEqual(state['error']['category'], 'navigation')
        self.assertEqual(state['error']['code'], 'nav_timeout')
        # 结果 ≠ 清理：映射仍被占用，重试在清理前冲突
        self.assertEqual(agent_channel.occupied_session_id(self.agent.id),
                         self.session.id)
        with self.assertRaises(agent_service.PrepAttemptConflict):
            agent_service.retry_prep_attempt(self.session)

    def test_duplicate_failure_is_idempotent(self):
        """重复失败结果不重复写状态、不重复下发 stop。"""
        self.result(ok=False, error={'category': 'locator', 'message': '失败'})
        first = self.prep_state(self.session)
        again = self.result(ok=False, error={'category': 'locator', 'message': '失败'})
        self.assertEqual(again['action'], 'duplicate')
        self.assertNotIn('stop', again)
        self.assertEqual(self.prep_state(self.session), first)

    def test_late_failure_after_recording_does_not_rewrite(self):
        """recording 成为权威状态后，迟到的 prep 失败不倒写、不下发 stop。"""
        self.result(chain_vars={})
        accepted = agent_service.accept_prep_session_ready(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id})
        self.assertTrue(accepted['accepted'])
        late = self.result(ok=False, error={'category': 'browser_lost',
                                           'message': '页面丢失'})
        self.assertEqual(late['action'], 'ignored')
        self.assertNotIn('stop', late)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'recording')
        state = self.prep_state(self.session)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_FINISHED)
        self.assertIsNone(state['error'])


# ---------------- ready / arm 竞争与缓冲 ----------------

class PrepReadyRaceTest(TestCase, RedisMixin, PrepFixturesMixin):
    """3.6：ready 必须匹配 attempt；arm/ready 竞争；进入 recording 后释放缓冲。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self.session = self.make_prep_session()

    def _state(self):
        return self.prep_state(self.session)

    def test_ready_before_success_rejected(self):
        """前置未成功时的 ready 不得越过门禁。"""
        state = self._state()
        with self.assertRaises(prep_protocol.PrepProtocolRejected) as ctx:
            agent_service.accept_prep_session_ready(self.agent, {
                'session_id': self.session.id,
                'attempt_id': state['attempt_id']})
        self.assertEqual(ctx.exception.code, 'phase_conflict')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')
        self.assertEqual(self._state()['internal_phase'],
                         prep_attempt.PHASE_DISPATCHED)

    def test_ready_without_attempt_rejected_for_prep_session(self):
        """带前置会话缺 attempt_id 的 ready 不越过门禁。"""
        state = self._state()
        agent_service.accept_prep_started(self.agent, {
            'session_id': self.session.id, 'attempt_id': state['attempt_id'],
            'plan_fingerprint': state['plan_fingerprint']})
        with self.assertRaises(prep_protocol.PrepProtocolRejected) as ctx:
            agent_service.accept_prep_session_ready(self.agent, {
                'session_id': self.session.id})
        self.assertEqual(ctx.exception.code, 'invalid_payload')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')

    def test_old_attempt_ready_rejected(self):
        """旧 attempt 的 ready 不得进入 recording。"""
        state = self._state()
        with self.assertRaises(prep_protocol.PrepProtocolRejected) as ctx:
            agent_service.accept_prep_session_ready(self.agent, {
                'session_id': self.session.id, 'attempt_id': OTHER_ATTEMPT})
        self.assertEqual(ctx.exception.code, 'attempt_mismatch')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')
        self.assertEqual(self._state()['attempt_id'], state['attempt_id'])

    def test_ready_after_succeeded_pending_arm_accepted(self):
        """arm 与 ready 竞争：成功结果已接受但尚未 arm 时 ready 也可进入 recording。"""
        state = self._state()
        prep_attempt.accept_success(
            self.session.id, state['attempt_id'],
            fingerprint=state['plan_fingerprint'], chain_vars={}, secrets={})
        accepted = agent_service.accept_prep_session_ready(self.agent, {
            'session_id': self.session.id, 'attempt_id': state['attempt_id']})
        self.assertTrue(accepted['accepted'])
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'recording')
        self.assertEqual(self._state()['internal_phase'],
                         prep_attempt.PHASE_FINISHED)

    def test_ready_after_cancel_rejected(self):
        """取消收口后 ready 失效，终态为 prep_failed（不是 stopped）。"""
        state = self._state()
        agent_service.cancel_agent_prep(self.session, reason='cancelled')
        with self.assertRaises(prep_protocol.PrepProtocolRejected) as ctx:
            agent_service.accept_prep_session_ready(self.agent, {
                'session_id': self.session.id, 'attempt_id': state['attempt_id']})
        self.assertEqual(ctx.exception.code, 'attempt_cancelled')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')

    def test_ready_after_deadline_rejected_and_attempt_cleaned(self):
        """截止后的 ready 拒绝，并把 attempt 推入清理（不产生迟到开录）。"""
        session = self.make_prep_session(
            deadline_at=timezone.now() - timedelta(seconds=1))
        state = self.prep_state(session)
        # 阶段直接置为「结果已接受、待 arm」：accept_success 本身会拒绝已截止 attempt
        prep_attempt.merge_prep_state(
            session.id,
            {'internal_phase': prep_attempt.PHASE_SUCCEEDED_PENDING_ARM,
             'result_pending': True})
        with self.assertRaises(prep_protocol.PrepProtocolRejected) as ctx:
            agent_service.accept_prep_session_ready(self.agent, {
                'session_id': session.id, 'attempt_id': state['attempt_id']})
        self.assertEqual(ctx.exception.code, 'deadline_expired')
        session.refresh_from_db()
        self.assertEqual(session.status, 'prep_failed')
        self.assertEqual(self.prep_state(session)['internal_phase'],
                         prep_attempt.PHASE_CLEANUP_PENDING)

    def test_duplicate_ready_is_idempotent(self):
        """重复 ready 不重复转状态（幂等返回）。"""
        state = self._state()
        prep_attempt.accept_success(
            self.session.id, state['attempt_id'],
            fingerprint=state['plan_fingerprint'], chain_vars={}, secrets={})
        prep_attempt.mark_arming(self.session.id, state['attempt_id'])
        first = agent_service.accept_prep_session_ready(self.agent, {
            'session_id': self.session.id, 'attempt_id': state['attempt_id']})
        second = agent_service.accept_prep_session_ready(self.agent, {
            'session_id': self.session.id, 'attempt_id': state['attempt_id']})
        self.assertTrue(first['accepted'])
        self.assertFalse(second['accepted'])
        self.assertTrue(second['duplicate'])


# ---------------- 清理回执与取消/结果/清理分离 ----------------

class PrepCleanupAckTest(TestCase, RedisMixin, PrepFixturesMixin):
    """3.8：prep_ack 只负责清理；取消/结果/清理分离；清理前 prep-retry 冲突。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self.session = self.make_prep_session()
        state = self.prep_state(self.session)
        self.attempt_id = state['attempt_id']
        self.fingerprint = state['plan_fingerprint']
        agent_channel.acquire_session_map(self.agent.id, self.session.id)
        self.redis.set(agent_channel.dispatch_key(self.session.id),
                       str(int(time.time())), ex=300)

    def ack(self, cleanup_state='cleaned', **overrides):
        payload = {'session_id': self.session.id, 'attempt_id': self.attempt_id,
                   'cleanup_state': cleanup_state}
        payload.update(overrides)
        return agent_service.accept_prep_ack(self.agent, payload)

    def _fail_result(self):
        return agent_service.accept_prep_result(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'plan_fingerprint': self.fingerprint, 'ok': False,
            'error': {'category': 'locator', 'message': '元素没找到'}})

    def start_recording(self):
        prep_attempt.merge_prep_state(
            self.session.id,
            {'internal_phase': prep_attempt.PHASE_SUCCEEDED_PENDING_ARM,
             'result_pending': True})
        return agent_service.accept_prep_session_ready(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id})

    def test_failure_then_ack_cleans_and_releases(self):
        """失败 + 清理回执：finished/cleaned 后才释放映射并允许 prep-retry。"""
        self._fail_result()
        self.assertEqual(agent_channel.occupied_session_id(self.agent.id),
                         self.session.id)
        out = self.ack('cleaned')
        self.assertEqual(out['action'], 'cleaned')
        state = self.prep_state(self.session)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_FINISHED)
        self.assertEqual(state['cleanup_state'], 'cleaned')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')
        self.assertIsNone(agent_channel.occupied_session_id(self.agent.id))
        self.assertIsNone(agent_channel.read_dispatch_pending(self.session.id))
        # 清理完成后才允许整链重试（新 attempt + 旧变量清空）
        payload = agent_service.retry_prep_attempt(self.session)
        self.assertNotEqual(payload['attempt_id'], self.attempt_id)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')
        self.assertEqual(self.session.pre_chain_vars, {})

    def test_ack_lost_marks_lost_without_claiming_normal_close(self):
        """lost 表示现场不可恢复（不是正常关闭），同样完成释放。"""
        self._fail_result()
        out = self.ack('lost')
        self.assertEqual(out['cleanup_state'], 'lost')
        state = self.prep_state(self.session)
        self.assertEqual(state['cleanup_state'], 'lost')
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_FINISHED)
        self.assertIsNone(agent_channel.occupied_session_id(self.agent.id))

    def test_duplicate_ack_idempotent_and_conflicting_ack_rejected(self):
        """重复清理回执幂等（不转变状态）；与已记录清理状态冲突则拒绝。"""
        self._fail_result()
        self.ack('cleaned')
        first = self.prep_state(self.session)
        duplicate = self.ack('cleaned')
        self.assertEqual(duplicate['action'], 'duplicate')
        self.assertEqual(self.prep_state(self.session)['version'], first['version'])
        with self.assertRaises(prep_protocol.PrepProtocolRejected) as ctx:
            self.ack('lost')
        self.assertEqual(ctx.exception.code, 'cleanup_conflict')

    def test_ack_while_running_fails_closed_and_result_never_accepted(self):
        """执行中就回报清理：按失败收口；其后的成功结果不再被接受（结果≠清理）。"""
        agent_service.accept_prep_started(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'plan_fingerprint': self.fingerprint})
        out = self.ack('cleaned')
        self.assertEqual(out['action'], 'failed')
        state = self.prep_state(self.session)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_FINISHED)
        self.assertEqual(state['cleanup_state'], 'cleaned')
        with self.assertRaises(prep_protocol.PrepProtocolRejected) as ctx:
            agent_service.accept_prep_result(self.agent, {
                'session_id': self.session.id, 'attempt_id': self.attempt_id,
                'plan_fingerprint': self.fingerprint, 'ok': True,
                'chain_vars': {}})
        self.assertEqual(ctx.exception.code, 'attempt_finished')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')
        self.assertEqual(self.session.pre_chain_vars, {})

    def test_ack_after_recording_does_not_disturb_state(self):
        """recording 后迟到的清理回执不改权威状态（结果/清理分离的收口边界）。"""
        self.start_recording()
        out = self.ack('cleaned')
        self.assertEqual(out['action'], 'ignored')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'recording')
        state = self.prep_state(self.session)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_FINISHED)
        self.assertIsNone(state['cleanup_state'])

    def test_cancel_only_records_cleanup_pending(self):
        """stop_session 侧只做取消：带当前 attempt 下发、不释放、不伪造 stopped。"""
        out = agent_service.cancel_agent_prep(self.session, reason='cancelled')
        self.assertEqual(out['attempt_id'], self.attempt_id)
        self.assertIsInstance(out['request_seq'], int)
        state = self.prep_state(self.session)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_CLEANUP_PENDING)
        self.assertEqual(state['cancel_reason'], 'cancelled')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')
        self.assertEqual(agent_channel.occupied_session_id(self.agent.id),
                         self.session.id)
        with self.assertRaises(agent_service.PrepAttemptConflict):
            agent_service.retry_prep_attempt(self.session)
        # 取消已收口后再次取消不重复下发（幂等返回，cancelled=False）
        again = agent_service.cancel_agent_prep(self.session)
        self.assertIsNotNone(again)
        self.assertFalse(again['cancelled'])
        self.assertIsNone(again['request_seq'])


# ---------------- 断线重连对账 ----------------

class PrepReconnectReconcileTest(TestCase, RedisMixin, PrepFixturesMixin):
    """3.7：session_state.preparation 只对账（不重跑、不当 ready）。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self.session = self.make_prep_session()
        state = self.prep_state(self.session)
        self.attempt_id = state['attempt_id']
        self.fingerprint = state['plan_fingerprint']

    def reconcile(self, **preparation_overrides):
        preparation = {'attempt_id': self.attempt_id,
                       'plan_fingerprint': self.fingerprint,
                       'phase': 'running', 'progress_seq': 0,
                       'result_pending': False}
        preparation.update(preparation_overrides)
        return agent_service.reconcile_agent_session_state(self.agent, {
            'session_id': self.session.id, 'active': True,
            'preparation': preparation})

    def test_preparing_session_is_not_treated_as_ready(self):
        """前置执行中的对账只更新存活信息，不当作 ready、不重下发计划。"""
        out = self.reconcile()
        self.assertFalse(out['ready'])
        self.assertEqual(out['action'], 'preparing')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')
        state = self.prep_state(self.session)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_DISPATCHED)
        self.assertEqual(state['version'], 1)
        self.assertEqual(self.session.pre_chain_vars, {})

    def test_reconcile_without_preparation_for_preparing_session_not_ready(self):
        """重连只报 active（未带 preparation）也不得把 preparing 当 ready。"""
        out = agent_service.reconcile_agent_session_state(self.agent, {
            'session_id': self.session.id, 'active': True})
        self.assertFalse(out['ready'])
        self.assertEqual(out['action'], 'preparing')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')

    def test_reconcile_rearms_when_result_pending(self):
        """服务端处于「结果已接受、待 arm」时，重连对账补发 arm（不重跑前置）。"""
        prep_attempt.accept_success(
            self.session.id, self.attempt_id, fingerprint=self.fingerprint,
            chain_vars={}, secrets={})
        out = self.reconcile(phase='succeeded_pending_arm', result_pending=True)
        self.assertFalse(out['ready'])
        self.assertEqual(out['action'], 'rearm')
        self.assertEqual(out['arm']['attempt_id'], self.attempt_id)
        self.assertEqual(self.prep_state(self.session)['internal_phase'],
                         prep_attempt.PHASE_ARMING)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')

    def test_reconcile_prompts_cleanup(self):
        """服务端已进入清理阶段时，对账补发 stop_session（提示清理，不重跑）。"""
        agent_service.cancel_agent_prep(self.session, reason='cancelled')
        out = self.reconcile(phase='cleanup_pending')
        self.assertEqual(out['action'], 'cleanup')
        self.assertEqual(out['stop']['reason'], 'cancelled')
        self.assertEqual(out['stop']['attempt_id'], self.attempt_id)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')

    def test_reconcile_old_attempt_or_fingerprint_rejected(self):
        """旧 attempt / 指纹不符的对账拒绝（不驱动状态）。"""
        with self.assertRaises(prep_protocol.PrepProtocolRejected) as ctx:
            self.reconcile(attempt_id=OTHER_ATTEMPT)
        self.assertEqual(ctx.exception.code, 'attempt_mismatch')
        with self.assertRaises(prep_protocol.PrepProtocolRejected) as ctx:
            self.reconcile(plan_fingerprint='0' * 64)
        self.assertEqual(ctx.exception.code, 'fingerprint_mismatch')
        self.assertEqual(self.prep_state(self.session)['internal_phase'],
                         prep_attempt.PHASE_DISPATCHED)

    def test_reconcile_foreign_session_returns_none(self):
        """非本 Agent 会话不做任何处理（沿用旧告警口径）。"""
        other = RecordSession.objects.create(
            project=self.project, name='他人会话', host=HOST, status='recording',
            created_by=self.user,
            agent=Agent.objects.create(
                project=self.project, user=self.user, name='Agent-C', status='online',
                token_hash=agent_service.hash_secret('c-token'),
                token_expires_at=timezone.now() + timedelta(days=90)))
        self.assertIsNone(agent_service.reconcile_agent_session_state(self.agent, {
            'session_id': other.id, 'active': True}))


# ---------------- WS 端到端（路由、拒绝回执、arm 下发、缓冲释放） ----------------

@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT, CHANNEL_LAYERS=IN_MEMORY_LAYER)
class PrepWsFlowTest(TransactionTestCase, RedisMixin, PrepFixturesMixin):
    """3.1／3.6／3.9：WS 路由、未知上行拒绝、arm 下发与 ready 后释放缓冲。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()

    async def connect_agent(self):
        comm = WebsocketCommunicator(
            application, f'/ws/agent/{self.agent.id}/')
        connected, _ = await comm.connect()
        self.assertTrue(connected)
        await comm.send_json_to({
            'type': 'auth', 'seq': 1, 'ts': int(time.time() * 1000),
            'payload': {'agent_id': self.agent.id, 'token': 'wp3-token'}})
        reply = await comm.receive_json_from(timeout=2)
        self.assertEqual(reply['type'], 'auth_ok')
        return comm

    async def prepare_session_with_attempt(self):
        session = await database_sync_to_async(self.make_prep_session)()
        state = await database_sync_to_async(self.prep_state)(session)
        return session, state['attempt_id'], state['plan_fingerprint']

    async def send_started(self, comm, session, attempt_id, fingerprint):
        await comm.send_json_to({
            'type': 'prep_started', 'seq': 2, 'ts': int(time.time() * 1000),
            'payload': {'session_id': session.id, 'attempt_id': attempt_id,
                        'plan_fingerprint': fingerprint}})

    async def test_happy_path_started_progress_result_arm_ready(self):
        """started→progress→result→arm_recorder→ready：recording 后释放缓冲。"""
        session, attempt_id, fingerprint = await self.prepare_session_with_attempt()
        comm = await self.connect_agent()
        try:
            await self.send_started(comm, session, attempt_id, fingerprint)
            await comm.send_json_to({
                'type': 'prep_progress', 'seq': 3, 'ts': int(time.time() * 1000),
                'payload': {'session_id': session.id, 'attempt_id': attempt_id,
                            'progress_seq': 1, 'current_index': 1,
                            'completed': [self.pre.id]}})
            await comm.send_json_to({
                'type': 'session_step', 'seq': 4, 'ts': int(time.time() * 1000),
                'payload': {'session_id': session.id,
                            'step': {'action': 'click', 'method': 'css selector',
                                     'value': '#main'}}})
            await comm.send_json_to({
                'type': 'prep_result', 'seq': 5, 'ts': int(time.time() * 1000),
                'payload': {'session_id': session.id, 'attempt_id': attempt_id,
                            'plan_fingerprint': fingerprint, 'ok': True,
                            'chain_vars': {'welcome': '你好'}}})
            arm = await comm.receive_json_from(timeout=5)
            self.assertEqual(arm['type'], 'arm_recorder')
            self.assertEqual(arm['payload']['attempt_id'], attempt_id)
            self.assertEqual(arm['payload']['session_id'], session.id)
            self.assertIsInstance(arm['payload']['request_seq'], int)

            await database_sync_to_async(session.refresh_from_db)()
            self.assertEqual(session.status, 'preparing')
            self.assertEqual(session.pre_chain_vars, {'welcome': '你好'})
            self.assertEqual(await database_sync_to_async(
                lambda: RecordStep.objects.filter(session_id=session.id).count())(), 0)

            await comm.send_json_to({
                'type': 'session_ready', 'seq': 6, 'ts': int(time.time() * 1000),
                'payload': {'session_id': session.id, 'attempt_id': attempt_id,
                            'request_seq': arm['payload']['request_seq']}})
            await asyncio.sleep(0.2)
            await database_sync_to_async(session.refresh_from_db)()
            self.assertEqual(session.status, 'recording')
            steps = await database_sync_to_async(
                lambda: list(RecordStep.objects.filter(session_id=session.id)
                             .values_list('seq', 'value')))()
            self.assertEqual(steps, [(1, '#main')])
            state = self.prep_state(session)
            self.assertEqual(state['internal_phase'], prep_attempt.PHASE_FINISHED)
        finally:
            await comm.disconnect()

    async def test_unknown_upstream_type_gets_protocol_error_and_connection_survives(self):
        """未知上行不得静默成功：回脱敏协议拒绝，连接仍可用。"""
        comm = await self.connect_agent()
        try:
            await comm.send_json_to({
                'type': 'prep_unknown', 'seq': 2, 'ts': int(time.time() * 1000),
                'payload': {'session_id': 1, 'entries': [{'secret': 'x'}]}})
            reply = await comm.receive_json_from(timeout=2)
            self.assertEqual(reply['type'], 'protocol_error')
            self.assertEqual(reply['payload']['code'], 'unsupported_message_type')
            self.assertEqual(reply['payload']['category'], 'protocol')
            self.assertNotIn('entries', json.dumps(reply, ensure_ascii=False))
            await comm.send_json_to({
                'type': 'heartbeat', 'seq': 3, 'ts': int(time.time() * 1000),
                'payload': {'busy': False}})
            self.assertEqual((await comm.receive_json_from(timeout=2))['type'],
                             'heartbeat_ack')
        finally:
            await comm.disconnect()

    async def test_agent_protocol_error_echo_is_not_answered(self):
        """Agent 侧协议拒绝回执不再回发（避免回环）。"""
        comm = await self.connect_agent()
        try:
            await comm.send_json_to({
                'type': 'protocol_error', 'seq': 2, 'ts': int(time.time() * 1000),
                'payload': {'code': 'protocol_error', 'message': '不支持'}})
            self.assertTrue(await comm.receive_nothing(timeout=0.3))
        finally:
            await comm.disconnect()

    async def test_prep_message_for_foreign_session_rejected_over_ws(self):
        """跨项目/错误 Agent 的 prep 消息经 WS 拒绝，且不写状态。"""
        session, attempt_id, fingerprint = await self.prepare_session_with_attempt()
        other_user = await database_sync_to_async(User.objects.create_user)(
            username='wp3_ws_other', password='12345')
        other_project = await database_sync_to_async(Project.objects.create)(
            name='WP3 WS 外部', owner=other_user, created_by=other_user)
        comm = await self.connect_agent()
        try:
            await comm.send_json_to({
                'type': 'prep_started', 'seq': 2, 'ts': int(time.time() * 1000),
                'payload': {'session_id': session.id, 'attempt_id': attempt_id,
                            'plan_fingerprint': fingerprint,
                            'entries': [{'case_id': 1}]}})
            reply = await comm.receive_json_from(timeout=2)
            self.assertEqual(reply['type'], 'protocol_error')
            self.assertEqual(reply['payload']['code'], 'invalid_payload')
            self.assertNotIn(str(other_project.id), reply['payload']['message'])
            self.assertNotIn('entries', json.dumps(reply))

            await self.send_started(comm, session, OTHER_ATTEMPT, fingerprint)
            reply = await comm.receive_json_from(timeout=2)
            self.assertEqual(reply['payload']['code'], 'attempt_mismatch')
            state = await database_sync_to_async(self.prep_state)(session)
            self.assertEqual(state['internal_phase'], prep_attempt.PHASE_DISPATCHED)
        finally:
            await comm.disconnect()

    async def test_ready_without_attempt_for_prep_session_rejected_over_ws(self):
        """带前置会话缺 attempt 的 ready 不得进入 recording。"""
        session, attempt_id, fingerprint = await self.prepare_session_with_attempt()
        comm = await self.connect_agent()
        try:
            await comm.send_json_to({
                'type': 'session_ready', 'seq': 2, 'ts': int(time.time() * 1000),
                'payload': {'session_id': session.id, 'request_seq': 99}})
            reply = await comm.receive_json_from(timeout=2)
            self.assertEqual(reply['type'], 'protocol_error')
            self.assertEqual(reply['payload']['code'], 'invalid_payload')
            await database_sync_to_async(session.refresh_from_db)()
            self.assertEqual(session.status, 'preparing')
        finally:
            await comm.disconnect()

    async def test_arm_channel_failure_rolls_back_to_pending_arm(self):
        """arm 通道失败：回滚为待 arm（可恢复），不得直接 recording。"""
        session, attempt_id, fingerprint = await self.prepare_session_with_attempt()
        comm = await self.connect_agent()
        try:
            with patch.object(agent_channel, 'asend_command',
                              side_effect=agent_channel.ChannelUnavailable('boom')):
                await comm.send_json_to({
                    'type': 'prep_result', 'seq': 2, 'ts': int(time.time() * 1000),
                    'payload': {'session_id': session.id, 'attempt_id': attempt_id,
                                'plan_fingerprint': fingerprint, 'ok': True,
                                'chain_vars': {}}})
                await asyncio.sleep(0.2)
            state = await database_sync_to_async(self.prep_state)(session)
            self.assertEqual(state['internal_phase'],
                             prep_attempt.PHASE_SUCCEEDED_PENDING_ARM)
            self.assertTrue(state['result_pending'])
            await database_sync_to_async(session.refresh_from_db)()
            self.assertEqual(session.status, 'preparing')
            # 恢复：重复结果重新下发 arm（新连接/新 request_seq）
            await comm.send_json_to({
                'type': 'prep_result', 'seq': 3, 'ts': int(time.time() * 1000),
                'payload': {'session_id': session.id, 'attempt_id': attempt_id,
                            'plan_fingerprint': fingerprint, 'ok': True,
                            'chain_vars': {}}})
            arm = await comm.receive_json_from(timeout=5)
            self.assertEqual(arm['type'], 'arm_recorder')
            self.assertEqual(arm['payload']['attempt_id'], attempt_id)
        finally:
            await comm.disconnect()

    async def test_plain_session_ready_and_state_regression(self):
        """普通无前置录制（无 attempt）沿用旧 ready/session_state 行为。"""
        session = await database_sync_to_async(RecordSession.objects.create)(
            project=self.project, name='普通会话', host=HOST, status='recording',
            created_by=self.user, agent=self.agent)
        comm = await self.connect_agent()
        try:
            await comm.send_json_to({
                'type': 'session_step', 'seq': 2, 'ts': int(time.time() * 1000),
                'payload': {'session_id': session.id,
                            'step': {'action': 'click', 'value': '#before'}}})
            await comm.send_json_to({
                'type': 'session_ready', 'seq': 3, 'ts': int(time.time() * 1000),
                'payload': {'session_id': session.id, 'request_seq': 7}})
            await asyncio.sleep(0.2)
            await database_sync_to_async(session.refresh_from_db)()
            self.assertEqual(session.status, 'recording')
            steps = await database_sync_to_async(
                lambda: list(RecordStep.objects.filter(session_id=session.id)
                             .values_list('seq', 'value')))()
            self.assertEqual(steps, [(1, '#before')])

            other = await database_sync_to_async(RecordSession.objects.create)(
                project=self.project, name='普通会话二', host=HOST,
                status='recording', created_by=self.user, agent=self.agent)
            await comm.send_json_to({
                'type': 'session_state', 'seq': 4, 'ts': int(time.time() * 1000),
                'payload': {'session_id': other.id, 'active': True}})
            await comm.send_json_to({
                'type': 'session_step', 'seq': 5, 'ts': int(time.time() * 1000),
                'payload': {'session_id': other.id,
                            'step': {'action': 'click', 'value': '#after'}}})
            await asyncio.sleep(0.2)
            steps = await database_sync_to_async(
                lambda: list(RecordStep.objects.filter(session_id=other.id)
                             .values_list('seq', 'value')))()
            self.assertEqual(steps, [(1, '#after')])
        finally:
            await comm.disconnect()

    async def test_idle_session_state_reconciles_stale_session(self):
        """D2：新进程连上即声明「无活动会话」→ 旧前置会话按 lost 收口并释放映射。"""
        session = await database_sync_to_async(self.make_prep_session)()
        await database_sync_to_async(RecordSession.objects.filter(
            id=session.id).update)(
            created_at=timezone.now() - timedelta(seconds=60))
        await database_sync_to_async(agent_channel.acquire_session_map)(
            self.agent.id, session.id)
        comm = await self.connect_agent()
        try:
            await comm.send_json_to({
                'type': 'session_state', 'seq': 2, 'ts': int(time.time() * 1000),
                'payload': {'session_id': None, 'active': False}})
            await asyncio.sleep(0.3)
            await database_sync_to_async(session.refresh_from_db)()
            self.assertEqual(session.status, 'prep_failed')
            state = await database_sync_to_async(self.prep_state)(session)
            self.assertEqual(state['cleanup_state'], prep_attempt.CLEANUP_LOST)
            redis = self.redis
            self.assertIsNone(redis.get(f'agent:{self.agent.id}:session'))
            self.assertIsNone(redis.get(f'session:{session.id}'))
        finally:
            await comm.disconnect()

    async def test_idle_session_state_keeps_active_session(self):
        """D2 回归：拿到活动会话的普通录制不被空场声明误伤（声明里带 session_id）。"""
        session = await database_sync_to_async(RecordSession.objects.create)(
            project=self.project, name='在场会话', host=HOST, status='recording',
            created_by=self.user, agent=self.agent)
        await database_sync_to_async(RecordSession.objects.filter(
            id=session.id).update)(
            created_at=timezone.now() - timedelta(seconds=60))
        await database_sync_to_async(agent_channel.acquire_session_map)(
            self.agent.id, session.id)
        comm = await self.connect_agent()
        try:
            await comm.send_json_to({
                'type': 'session_state', 'seq': 2, 'ts': int(time.time() * 1000),
                'payload': {'session_id': session.id, 'active': True}})
            await asyncio.sleep(0.3)
            await database_sync_to_async(session.refresh_from_db)()
            self.assertEqual(session.status, 'recording')
            self.assertEqual(self.redis.get(f'session:{session.id}'),
                             str(self.agent.id))
        finally:
            await comm.disconnect()

        """重复 ready（新连接/已 recording）：补登 ready 并释放缓冲，不重复广播。"""
        session, attempt_id, fingerprint = await self.prepare_session_with_attempt()
        await database_sync_to_async(agent_service.accept_prep_result)(
            self.agent, {'session_id': session.id, 'attempt_id': attempt_id,
                         'plan_fingerprint': fingerprint, 'ok': True,
                         'chain_vars': {}})
        await database_sync_to_async(agent_service.accept_prep_session_ready)(
            self.agent, {'session_id': session.id, 'attempt_id': attempt_id})
        broadcasts = []

        async def _record(group, event, payload):
            broadcasts.append(event)

        comm = await self.connect_agent()
        try:
            with patch.object(agent_channel, 'abroadcast', side_effect=_record):
                await comm.send_json_to({
                    'type': 'session_step', 'seq': 2,
                    'ts': int(time.time() * 1000),
                    'payload': {'session_id': session.id,
                                'step': {'action': 'click', 'value': '#buffered'}}})
                await comm.send_json_to({
                    'type': 'session_ready', 'seq': 3,
                    'ts': int(time.time() * 1000),
                    'payload': {'session_id': session.id, 'attempt_id': attempt_id,
                                'request_seq': 12}})
                await asyncio.sleep(0.3)
            steps = await database_sync_to_async(
                lambda: list(RecordStep.objects.filter(session_id=session.id)
                             .values_list('seq', 'value')))()
            self.assertEqual(steps, [(1, '#buffered')])
            self.assertNotIn('session_ready', broadcasts)
        finally:
            await comm.disconnect()

    async def test_pick_ready_is_not_routed_into_prep_gate(self):
        """批量拾取会话的 ready 仍走 pick 分流，不进入前置门禁。"""
        comm = await self.connect_agent()
        try:
            with patch.object(batch_pick_service, 'on_session_ready',
                              return_value=True) as pick_ready, \
                    patch.object(agent_service, 'accept_prep_session_ready',
                                 side_effect=AssertionError('pick 不应进入前置门禁')), \
                    patch.object(agent_service, 'has_live_prep_attempt',
                                 return_value=False):
                await comm.send_json_to({
                    'type': 'session_ready', 'seq': 2,
                    'ts': int(time.time() * 1000),
                    'payload': {'session_id': -7, 'request_seq': 3}})
                await asyncio.sleep(0.2)
            self.assertEqual(pick_ready.call_count, 1)
            self.assertTrue(await comm.receive_nothing(timeout=0.2))
        finally:
            await comm.disconnect()

# ---------------- 停止/崩溃/拒绝：结果与清理分离 ----------------

class PrepStopDoesNotReleaseTest(TestCase, RedisMixin, PrepFixturesMixin):
    """停止/崩溃/拒绝不得直接 stopped 释放未清理 attempt；recording 停止仍普通。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self.session = self.make_prep_session()
        state = self.prep_state(self.session)
        self.attempt_id = state['attempt_id']
        self.fingerprint = state['plan_fingerprint']
        self.assertTrue(agent_channel.acquire_session_map(
            self.agent.id, self.session.id))
        agent_service.accept_prep_started(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'plan_fingerprint': self.fingerprint})

    def assert_deferred_cleanup(self, reason_cancel='failed'):
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')
        state = self.prep_state(self.session)
        self.assertEqual(state['internal_phase'],
                         prep_attempt.PHASE_CLEANUP_PENDING)
        self.assertIsNone(state['cleanup_state'])
        self.assertEqual(state['cancel_reason'], reason_cancel)
        self.assertEqual(agent_channel.occupied_session_id(self.agent.id),
                         self.session.id)
        self.assertFalse(prep_attempt.attempt_released(state))
        with self.assertRaises(agent_service.PrepAttemptConflict):
            agent_service.retry_prep_attempt(self.session)

    def test_browser_crashed_defers_release(self):
        """session_closed/browser_crashed：只进清理协调，不释放映射、不写 stopped。"""
        outcome = {}
        closed = agent_service.finish_agent_session(
            self.agent, self.session.id, reason='browser_crashed', outcome=outcome)
        self.assertEqual(closed, self.session.id)
        self.assertTrue(outcome['deferred'])
        self.assert_deferred_cleanup('failed')
        state = self.prep_state(self.session)
        self.assertEqual(state['error']['category'], 'browser_lost')

    def test_agent_refusal_defers_release(self):
        """Agent 拒绝执行：同样不得把前置 attempt 直接释放。"""
        outcome = {}
        agent_service.finish_agent_session(
            self.agent, self.session.id, reason='agent_refused', outcome=outcome)
        self.assertTrue(outcome['deferred'])
        self.assert_deferred_cleanup('failed')
        self.assertEqual(self.prep_state(self.session)['error']['category'],
                         'protocol')

    def test_stop_agent_session_cancels_without_release(self):
        """REST 停止：下发带 attempt 的 stop_session，条件写取消但不释放。"""
        with patch.object(agent_channel, 'send_command',
                          return_value=77) as send:
            self.assertTrue(agent_service.stop_agent_session(self.session))
        payload = send.call_args.args[2]
        self.assertEqual(payload['attempt_id'], self.attempt_id)
        self.assertEqual(payload['reason'], 'cancelled')
        self.assert_deferred_cleanup('cancelled')
        # 二次停止幂等：不重复下发，也不释放
        with patch.object(agent_channel, 'send_command') as send2:
            self.assertTrue(agent_service.stop_agent_session(self.session))
        send2.assert_not_called()

    def test_recording_stop_still_releases_normally(self):
        """recording（attempt 已收口）停止沿用普通收口：释放映射 + stopped。"""
        agent_service.accept_prep_result(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'plan_fingerprint': self.fingerprint, 'ok': True, 'chain_vars': {}})
        agent_service.accept_prep_session_ready(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id})
        outcome = {}
        agent_service.finish_agent_session(
            self.agent, self.session.id, reason='stopped', outcome=outcome)
        self.assertFalse(outcome['deferred'])
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'stopped')
        self.assertIsNone(agent_channel.occupied_session_id(self.agent.id))

    def test_scan_covers_stopped_status_live_attempt(self):
        """status 被并发置 stopped 的 live attempt 仍会被截止扫描收口（不漏扫）。"""
        Agent.objects.filter(pk=self.agent.pk).update(status='offline')
        self.agent.refresh_from_db()
        self.redis.set(agent_channel.dispatch_key(self.session.id), '1', ex=300)
        RecordSession.objects.filter(id=self.session.id).update(status='stopped')
        prep_attempt.merge_prep_state(self.session.id, {
            'deadline_at': (timezone.now() - timedelta(seconds=1)).isoformat()})
        settled = agent_service.scan_prep_attempts()
        self.assertIn(self.session.id, settled)
        self.session.refresh_from_db()
        self.assertEqual(self.prep_state(self.session)['cleanup_state'],
                         prep_attempt.CLEANUP_LOST)
        self.assertIsNone(agent_channel.occupied_session_id(self.agent.id))
        self.assertTrue(prep_attempt.attempt_released(self.prep_state(self.session)))

    def test_local_stop_does_not_claim_cleaned(self):
        """本地停止且本进程无 worker：只进 cleanup_pending，不推断 cleaned。"""
        local = RecordSession.objects.create(
            project=self.project, name='本地前置', host=HOST, status='preparing',
            pre_cases=[self.pre.id], created_by=self.user)
        plan = RecordSessionService().build_pre_chain_plan(local)
        attempt = prep_attempt.create_attempt(
            local.id, plan_fingerprint=prep_attempt.plan_fingerprint(plan),
            deadline_at=timezone.now() + timedelta(seconds=60),
            total=len(plan['entries']), estimated_ms=plan['estimated_ms'],
            execution=prep_attempt.EXECUTION_LOCAL,
            secrets=[entry.get('secrets') for entry in plan['entries']])
        RecordSessionService().stop_session(local.id)
        local.refresh_from_db()
        self.assertEqual(local.status, 'prep_failed')
        state = prep_attempt.state_of(local)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_CLEANUP_PENDING)
        self.assertIsNone(state['cleanup_state'])
        self.assertFalse(prep_attempt.attempt_released(state))
        # 第二次取消不重复下发
        self.assertIsNone(agent_service.cancel_agent_prep(local))
        self.assertEqual(attempt['attempt_id'], state['attempt_id'])


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT, CHANNEL_LAYERS=IN_MEMORY_LAYER)
class PrepWsStopTest(TransactionTestCase, RedisMixin, PrepFixturesMixin):
    """WS：session_closed/browser_crashed/session_error 不得释放未清理 attempt。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()

    async def connect_agent(self):
        comm = WebsocketCommunicator(application, f'/ws/agent/{self.agent.id}/')
        connected, _ = await comm.connect()
        self.assertTrue(connected)
        await comm.send_json_to({
            'type': 'auth', 'seq': 1, 'ts': int(time.time() * 1000),
            'payload': {'agent_id': self.agent.id, 'token': 'wp3-token'}})
        self.assertEqual((await comm.receive_json_from(timeout=2))['type'], 'auth_ok')
        return comm

    async def _assert_deferred(self, session):
        await database_sync_to_async(session.refresh_from_db)()
        self.assertEqual(session.status, 'prep_failed')
        state = await database_sync_to_async(self.prep_state)(session)
        self.assertEqual(state['internal_phase'],
                         prep_attempt.PHASE_CLEANUP_PENDING)
        self.assertIsNone(state['cleanup_state'])
        self.assertEqual(
            await database_sync_to_async(agent_channel.occupied_session_id)(
                self.agent.id), session.id)

    async def test_session_closed_and_crashed_defer_release(self):
        session = await database_sync_to_async(self.make_prep_session)()
        await database_sync_to_async(agent_channel.acquire_session_map)(
            self.agent.id, session.id)
        comm = await self.connect_agent()
        try:
            await comm.send_json_to({
                'type': 'session_closed', 'seq': 2, 'ts': int(time.time() * 1000),
                'payload': {'session_id': session.id, 'reason': 'closed'}})
            await asyncio.sleep(0.2)
            await self._assert_deferred(session)
            await comm.send_json_to({
                'type': 'browser_crashed', 'seq': 3, 'ts': int(time.time() * 1000),
                'payload': {'session_id': session.id, 'reason': 'crashed'}})
            await asyncio.sleep(0.2)
            await self._assert_deferred(session)
        finally:
            await comm.disconnect()

    async def test_session_error_refusal_defers_release(self):
        session = await database_sync_to_async(self.make_prep_session)()
        await database_sync_to_async(agent_channel.acquire_session_map)(
            self.agent.id, session.id)
        comm = await self.connect_agent()
        try:
            await comm.send_json_to({
                'type': 'session_error', 'seq': 2, 'ts': int(time.time() * 1000),
                'payload': {'session_id': session.id, 'request_seq': 3,
                            'code': 'session_start_failed',
                            'message': '浏览器启动失败'}})
            await asyncio.sleep(0.2)
            await self._assert_deferred(session)
        finally:
            await comm.disconnect()

    async def test_ready_without_attempt_does_not_flush_buffer(self):
        """带前置会话缺 attempt 的 ready 不得落库任何缓冲步骤（不越门禁）。"""
        session = await database_sync_to_async(self.make_prep_session)()
        comm = await self.connect_agent()
        try:
            await comm.send_json_to({
                'type': 'session_step', 'seq': 2, 'ts': int(time.time() * 1000),
                'payload': {'session_id': session.id,
                            'step': {'action': 'click', 'value': '#buffered'}}})
            await comm.send_json_to({
                'type': 'session_ready', 'seq': 3, 'ts': int(time.time() * 1000),
                'payload': {'session_id': session.id, 'request_seq': 9}})
            await asyncio.sleep(0.2)
            count = await database_sync_to_async(
                lambda: RecordStep.objects.filter(session_id=session.id).count())()
            self.assertEqual(count, 0)
            await database_sync_to_async(session.refresh_from_db)()
            self.assertEqual(session.status, 'preparing')
        finally:
            await comm.disconnect()


# ---------------- status 进入 attempt CAS ----------------

class PrepStatusCasTest(TestCase, RedisMixin, PrepFixturesMixin):
    """status 与 attempt 条件写同一 CAS：停止先到则 ready 不得改写为 recording。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self.session = self.make_prep_session()
        state = self.prep_state(self.session)
        self.attempt_id = state['attempt_id']
        prep_attempt.accept_success(
            self.session.id, self.attempt_id,
            fingerprint=state['plan_fingerprint'], chain_vars={},
            secrets=prep_attempt.SecretMaterial([]))
        prep_attempt.mark_arming(self.session.id, self.attempt_id)

    def test_mark_recording_rejects_when_status_stopped(self):
        """并发停止先落 status=stopped → mark_recording CAS 失败，ready 不得覆盖。"""
        RecordSession.objects.filter(id=self.session.id).update(status='stopped')
        self.assertIsNone(prep_attempt.mark_recording(
            self.session.id, self.attempt_id))
        with self.assertRaises(prep_protocol.PrepProtocolRejected) as ctx:
            agent_service.accept_prep_session_ready(self.agent, {
                'session_id': self.session.id, 'attempt_id': self.attempt_id})
        self.assertEqual(ctx.exception.code, 'phase_conflict')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'stopped')

    def test_ready_cas_conflict_keeps_preparing(self):
        """ready 竞争失败（version 被并发推进）不写 recording，也不倒写其它状态。"""
        with patch.object(prep_attempt, 'mark_recording', return_value=None):
            with self.assertRaises(prep_protocol.PrepProtocolRejected) as ctx:
                agent_service.accept_prep_session_ready(self.agent, {
                    'session_id': self.session.id, 'attempt_id': self.attempt_id})
        self.assertEqual(ctx.exception.code, 'phase_conflict')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')


# ---------------- 敏感集合：同名/短值/下发材料 ----------------

class PrepSecretSetTest(TestCase, PrepFixturesMixin):
    """多前置同名 secret 不丢失；短 secret 参与校验与脱敏；材料只认下发时摘要。"""

    def setUp(self):
        self.make_fixtures()

    def test_same_name_secret_values_are_all_trusted(self):
        """两个前置同名键不同值：值全集都进可信集合（不被后者覆盖）。"""
        first, _ = _make_pre(
            self.project, self.user, name='同名前',
            secrets={SECRET_KEY: SECRET_VALUE})
        second, _ = _make_pre(
            self.project, self.user, name='同名后',
            secrets={SECRET_KEY: 'pw-WP3-second'})
        session = RecordSession.objects.create(
            project=self.project, name='同名会话', host=HOST, status='preparing',
            pre_cases=[first.id, second.id], created_by=self.user,
            agent=self.agent)
        payload = agent_service.ensure_agent_attempt(session)
        self.assertEqual(payload['secrets'][SECRET_KEY], SECRET_VALUE)
        self.assertEqual(payload['secrets'][f'{SECRET_KEY}#1'], 'pw-WP3-second')
        material = prep_attempt.SecretMaterial(
            [entry.get('secrets') for entry in payload['entries']])
        for value in (SECRET_VALUE, 'pw-WP3-second'):
            with self.assertRaises(prep_attempt.PrepVariablesRejected):
                prep_attempt.validate_chain_vars({'v': value}, material)
        self.assertEqual(
            sorted(prep_protocol.redaction_values([material.values])),
            sorted([SECRET_VALUE, 'pw-WP3-second']))

    def test_short_secret_rejected_and_redacted(self):
        """短 secret（2 位）同样参与变量校验与错误脱敏，不因长度被跳过。"""
        short, _ = _make_pre(
            self.project, self.user, name='短口令前置', secrets={'pin': 'ab'})
        session = RecordSession.objects.create(
            project=self.project, name='短口令会话', host=HOST, status='preparing',
            pre_cases=[short.id], created_by=self.user, agent=self.agent)
        agent_service.ensure_agent_attempt(session)
        material = prep_attempt.SecretMaterial([{'pin': 'ab'}])
        with self.assertRaises(prep_attempt.PrepVariablesRejected):
            prep_attempt.validate_chain_vars({'v': 'ab'}, material)
        redaction = prep_protocol.redaction_values([material.values])
        self.assertEqual(
            prep_protocol.sanitize_text('口令 ab 被拒绝', secrets=redaction),
            '口令 *** 被拒绝')

    def test_agent_result_uses_dispatched_secret_material(self):
        """下发后来源 secret 变更：无法核对下发值 → 变量 fail-closed，不 arm。"""
        pre, _ = _make_pre(
            self.project, self.user, name='材料前置',
            secrets={SECRET_KEY: SECRET_VALUE})
        session = RecordSession.objects.create(
            project=self.project, name='材料会话', host=HOST, status='preparing',
            pre_cases=[pre.id], created_by=self.user, agent=self.agent)
        payload = agent_service.ensure_agent_attempt(session)
        attempt_id = payload['attempt_id']
        agent_service.accept_prep_started(self.agent, {
            'session_id': session.id, 'attempt_id': attempt_id,
            'plan_fingerprint': payload['plan_fingerprint']})
        UiTestCase.objects.filter(id=pre.id).update(
            secrets={SECRET_KEY: 'pw-WP3-changed'})
        out = agent_service.accept_prep_result(self.agent, {
            'session_id': session.id, 'attempt_id': attempt_id,
            'plan_fingerprint': payload['plan_fingerprint'], 'ok': True,
            'chain_vars': {'welcome': '你好'}})
        self.assertEqual(out['action'], 'failed')
        self.assertNotIn('arm', out)
        session.refresh_from_db()
        self.assertEqual(session.pre_chain_vars, {})
        state = prep_attempt.state_of(session)
        self.assertEqual(state['error']['category'], 'sensitive_data')
        self.assertNotIn(SECRET_VALUE, json.dumps(state, ensure_ascii=False))
        self.assertNotIn('pw-WP3-changed', json.dumps(state, ensure_ascii=False))


# ---------------- 指纹覆盖与执行前校验 ----------------

class PrepFingerprintCoverageTest(TestCase, PrepFixturesMixin):
    """tag_html 等执行敏感字段进入指纹；执行前按存储指纹复核。"""

    def setUp(self):
        self.make_fixtures()

    def _plan(self, session):
        return RecordSessionService().build_pre_chain_plan(session)

    def test_tag_html_changes_fingerprint(self):
        session = self.make_prep_session(
            pre_cases=[self.pre.id], with_attempt=False, status='preparing')
        plan = self._plan(session)
        original = prep_attempt.plan_fingerprint(plan)
        plan['entries'][0]['steps'][0]['tag_html'] = '<button id="login2">'
        self.assertNotEqual(prep_attempt.plan_fingerprint(plan), original)
        with self.assertRaises(prep_attempt.PrepPlanInvalid):
            prep_attempt.validate_plan(plan, fingerprint=original)

    def test_locators_element_id_frame_chain_extra_covered(self):
        session = self.make_prep_session(
            pre_cases=[self.pre.id], with_attempt=False, status='preparing')
        base = self._plan(session)
        original = prep_attempt.plan_fingerprint(base)
        mutations = [
            ('element_id', 42),
            ('locators', [{'method': 'css selector', 'value': '#x'}]),
            ('frame_chain', ['iframe#1']),
            ('extra', {'extract_var': 'other'}),
        ]
        for field, value in mutations:
            plan = self._plan(session)
            plan['entries'][0]['steps'][0][field] = value
            self.assertNotEqual(prep_attempt.plan_fingerprint(plan), original, field)

    def test_local_chain_rejects_fingerprint_tamper_before_execution(self):
        """本地执行前用存储指纹复核：合法字段被改也一步不执行。"""
        session = self.make_prep_session(
            pre_cases=[self.pre.id], with_attempt=False, status='preparing')
        plan = self._plan(session)
        attempt = prep_attempt.create_attempt(
            session.id, plan_fingerprint=prep_attempt.plan_fingerprint(plan),
            deadline_at=timezone.now() + timedelta(seconds=120),
            total=len(plan['entries']), estimated_ms=plan['estimated_ms'],
            execution=prep_attempt.EXECUTION_LOCAL,
            secrets=[entry.get('secrets') for entry in plan['entries']])
        plan['attempt_id'] = attempt['attempt_id']
        plan['deadline_at'] = attempt['deadline_at']
        plan['entries'][0]['steps'][0]['value'] = '#tampered'
        service = RecordSessionService()
        with patch('apps.ui_auto.services.recorder_service.execute_step') as mock_exec:
            ok, _ = service._run_pre_chain(
                session.id, plan, MagicMock(), MagicMock(),
                threading.Event(), HOST)
        self.assertFalse(ok)
        mock_exec.assert_not_called()
        session.refresh_from_db()
        self.assertEqual(session.status, 'prep_failed')
        self.assertIn('指纹', session.prep_state['error']['error'])

    def test_dispatch_rejects_plan_changed_after_creation(self):
        """下发前按存储指纹校验：定位快照被改即拒绝下发。"""
        session = self.make_prep_session(
            pre_cases=[self.pre.id], with_attempt=False, status='preparing')
        agent_service.ensure_agent_attempt(session)
        step = RecordStep.objects.filter(session=self.source).first()
        step.tag_html = '<button id="moved">'
        step.save(update_fields=['tag_html'])
        with self.assertRaises(agent_service.PrepAttemptConflict):
            agent_service.build_session_config(session)


# ---------------- 失败回执与 CAS 竞争 ----------------

class PrepFailureGuardTest(TestCase, RedisMixin, PrepFixturesMixin):
    """失败回执必须指明当前 attempt；旧回执/缺 attempt 不得失败新 attempt。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self.session = self.make_prep_session()
        self.attempt_id = self.prep_state(self.session)['attempt_id']

    def test_record_failure_requires_attempt_id(self):
        self.assertIsNone(prep_attempt.record_failure(
            self.session.id, cancel_reason='failed'))
        state = self.prep_state(self.session)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_DISPATCHED)
        self.assertIsNone(state['cancel_reason'])
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')

    def test_old_attempt_failure_does_not_write(self):
        self.assertIsNone(prep_attempt.record_failure(
            self.session.id, attempt_id=OTHER_ATTEMPT, cancel_reason='failed'))
        state = self.prep_state(self.session)
        self.assertEqual(state['attempt_id'], self.attempt_id)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_DISPATCHED)

    def test_result_cas_conflict_not_reported_as_timeout(self):
        """accept_success 因并发竞争返回 None 时不得误判为超时。"""
        with patch.object(prep_attempt, 'accept_success', return_value=None):
            out = agent_service.accept_prep_result(self.agent, {
                'session_id': self.session.id, 'attempt_id': self.attempt_id,
                'plan_fingerprint': self.prep_state(self.session)['plan_fingerprint'],
                'ok': True, 'chain_vars': {}})
        self.assertEqual(out['action'], 'conflict')
        self.assertNotIn('stop', out)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')

# ---------------- 并发 CAS：线程级单赢家 ----------------

class PrepCasConcurrencyTest(TransactionTestCase, RedisMixin, PrepFixturesMixin):
    """thread-level：并发条件写只有一个赢家，且版本只前进一次（PG 全量留给 WP6）。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self.session = self.make_prep_session()

    def _run_two(self, first, second=None):
        results = []
        barrier = threading.Barrier(2)
        callbacks = (first, second or first)

        def worker(callback):
            from django.db import connection
            barrier.wait()
            try:
                results.append(callback())
            except Exception as e:  # noqa: BLE001 并发异常需暴露给断言
                results.append(e)
            finally:
                connection.close()

        threads = [threading.Thread(target=worker, args=(cb,))
                   for cb in callbacks]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        return results

    def test_threaded_accept_success_single_winner(self):
        state = self.prep_state(self.session)
        attempt_id = state['attempt_id']
        fingerprint = state['plan_fingerprint']
        prep_attempt.mark_started(self.session.id, attempt_id)
        base_version = self.prep_state(self.session)['version']
        results = self._run_two(lambda: prep_attempt.accept_success(
            self.session.id, attempt_id, fingerprint=fingerprint,
            chain_vars={'v': 'x'}, secrets={}))
        self.assertEqual(len(results), 2, results)
        self.assertTrue(all(not isinstance(item, Exception) for item in results),
                        results)
        winners = [item for item in results if isinstance(item, dict)]
        self.assertEqual(len(winners), 1, results)
        final = self.prep_state(self.session)
        self.assertEqual(final['version'], base_version + 1)
        self.assertEqual(final['internal_phase'],
                         prep_attempt.PHASE_SUCCEEDED_PENDING_ARM)

    def test_ready_and_stop_race_never_records_over_stopped(self):
        """ready 与停止并发：要么正常录制停止，要么停在清理协调，不得边停边录。"""
        state = self.prep_state(self.session)
        attempt_id = state['attempt_id']
        prep_attempt.accept_success(
            self.session.id, attempt_id, fingerprint=state['plan_fingerprint'],
            chain_vars={}, secrets=prep_attempt.SecretMaterial([]))
        prep_attempt.mark_arming(self.session.id, attempt_id)
        results = self._run_two(
            lambda: prep_attempt.mark_recording(self.session.id, attempt_id),
            lambda: agent_service.finish_agent_session(
                self.agent, self.session.id, reason='stopped'))
        self.assertTrue(all(not isinstance(item, Exception) for item in results),
                        results)
        self.session.refresh_from_db()
        state = self.prep_state(self.session)
        if self.session.status == 'stopped':
            # ready 先到、随后按普通录制停止：attempt 已 finished
            self.assertEqual(state['internal_phase'], prep_attempt.PHASE_FINISHED)
        else:
            # 停止先到：只进清理协调，映射保留到 prep_ack/丢失扫描
            self.assertEqual(self.session.status, 'prep_failed')
            self.assertEqual(state['internal_phase'],
                             prep_attempt.PHASE_CLEANUP_PENDING)
            self.assertIsNone(state['cleanup_state'])

    def test_stop_close_race_falls_back_to_normal_stop(self):
        """停止先判活、ready 后落库：收口 CAS 输给 mark_recording 时按普通停止收口。

        确定性复现旧缺陷（不用 sleep）：finish_agent_session 读到 live attempt 之后、
        真正写 record_failure 之前，ready 的 mark_recording 抢先提交。旧实现此时既不
        普通停止也不释放映射，会话卡在 recording；修复后必须 stopped + 映射释放。
        """
        state = self.prep_state(self.session)
        attempt_id = state['attempt_id']
        prep_attempt.accept_success(
            self.session.id, attempt_id, fingerprint=state['plan_fingerprint'],
            chain_vars={}, secrets=prep_attempt.SecretMaterial([]))
        prep_attempt.mark_arming(self.session.id, attempt_id)
        self.assertTrue(agent_channel.acquire_session_map(
            self.agent.id, self.session.id))
        original = prep_attempt.record_failure

        def record_failure_after_ready(session_id, **kwargs):
            prep_attempt.mark_recording(session_id, attempt_id)
            return original(session_id, **kwargs)

        outcome = {}
        with patch.object(prep_attempt, 'record_failure',
                          side_effect=record_failure_after_ready):
            closed = agent_service.finish_agent_session(
                self.agent, self.session.id, reason='stopped', outcome=outcome)
        self.assertEqual(closed, self.session.id)
        self.assertFalse(outcome['deferred'])
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'stopped')
        self.assertEqual(self.prep_state(self.session)['internal_phase'],
                         prep_attempt.PHASE_FINISHED)
        self.assertIsNone(agent_channel.occupied_session_id(self.agent.id))

    def test_stop_agent_session_falls_back_when_cancel_loses_to_ready(self):
        """REST 停止与 ready 竞争：取消条件写输给 mark_recording 后转为普通停止。"""
        state = self.prep_state(self.session)
        attempt_id = state['attempt_id']
        prep_attempt.accept_success(
            self.session.id, attempt_id, fingerprint=state['plan_fingerprint'],
            chain_vars={}, secrets=prep_attempt.SecretMaterial([]))
        prep_attempt.mark_arming(self.session.id, attempt_id)
        self.assertTrue(agent_channel.acquire_session_map(
            self.agent.id, self.session.id))
        original = prep_attempt.cancel_attempt

        def cancel_after_ready(session_id, attempt, **kwargs):
            prep_attempt.mark_recording(session_id, attempt)
            return original(session_id, attempt, **kwargs)

        with patch.object(prep_attempt, 'cancel_attempt',
                          side_effect=cancel_after_ready), \
                patch.object(agent_channel, 'send_command',
                             return_value=91) as send:
            self.assertTrue(agent_service.stop_agent_session(self.session))
        # 取消落空后必须补发不带 attempt 的普通 stop_session，不能只写库不通知 Agent
        self.assertTrue(send.called, '取消落空后未补发普通 stop_session')
        self.assertEqual(send.call_args.args, (self.agent.id, 'stop_session',
                                               {'session_id': self.session.id}))
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'stopped')
        self.assertEqual(self.prep_state(self.session)['internal_phase'],
                         prep_attempt.PHASE_FINISHED)
        self.assertIsNone(agent_channel.occupied_session_id(self.agent.id))



# ---------------- P0-1：prep-retry 端点按执行位置分流 ----------------

class PrepRetryEndpointTest(TestCase, RedisMixin, PrepFixturesMixin):
    """Agent 会话走 retry_prep_attempt，本地按 attempt_id/version 条件认领。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def _url(self, session):
        return f'/api/v1/ui/record-sessions/{session.id}/prep-retry/'

    def _agent_session_failed(self, *, cleanup_state='cleaned'):
        session = self.make_prep_session()
        state = self.prep_state(session)
        RecordSession.objects.filter(id=session.id).update(status='prep_failed')
        prep_attempt.record_failure(
            session.id, attempt_id=state['attempt_id'],
            legacy={'error': {'error': 'boom'}}, cancel_reason='failed')
        prep_attempt.mark_cleanup(
            session.id, state['attempt_id'], cleanup_state)
        session.refresh_from_db()
        return session, state['attempt_id']

    def test_agent_retry_conflicts_until_attempt_released(self):
        """旧 Agent attempt 未清理（cleanup_pending）→ 409，不建新 attempt、不本地启动。"""
        session = self.make_prep_session()
        state = self.prep_state(session)
        RecordSession.objects.filter(id=session.id).update(status='prep_failed')
        prep_attempt.record_failure(
            session.id, attempt_id=state['attempt_id'],
            legacy={'error': {'error': 'boom'}}, cancel_reason='failed')
        with patch('apps.ui_auto.recorder_views.recorder_service.start_session',
                   side_effect=AssertionError('Agent 会话不得启动本地 worker')):
            res = self.api.post(self._url(session), {}, format='json')
        self.assertEqual(res.status_code, 409, res.json())
        self.assertIn('清理未完成', res.data['message'])
        session.refresh_from_db()
        self.assertEqual(self.prep_state(session)['attempt_id'],
                         state['attempt_id'])

    def test_agent_retry_creates_new_attempt_and_dispatches(self):
        """清理完成 → 新 attempt + agent start_session 下发（不落本地、不重置 prep_state）。"""
        session, old_attempt = self._agent_session_failed()
        with patch('apps.ui_auto.recorder_views.recorder_service.start_session',
                   side_effect=AssertionError('Agent 会话不得启动本地 worker')), \
                patch.object(agent_channel, 'send_command', return_value=91) as send:
            res = self.api.post(self._url(session), {}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1], 'start_session')
        session.refresh_from_db()
        self.assertEqual(session.status, 'preparing')
        state = self.prep_state(session)
        self.assertNotEqual(state['attempt_id'], old_attempt)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_DISPATCHED)
        self.assertEqual(state['execution'], prep_attempt.EXECUTION_AGENT)
        # 旧失败留痕被新 attempt 取代，链变量已清空
        self.assertEqual(session.pre_chain_vars, {})

    def test_agent_retry_channel_failure_503(self):
        session, _ = self._agent_session_failed()
        with patch.object(agent_channel, 'send_command',
                          side_effect=agent_channel.ChannelUnavailable('down')):
            res = self.api.post(self._url(session), {}, format='json')
        self.assertEqual(res.status_code, 503, res.json())

    def _local_session(self, *, cleanup_state='cleaned'):
        session = RecordSession.objects.create(
            project=self.project, name='本地重试', host=HOST, status='preparing',
            pre_cases=[self.pre.id], created_by=self.user)
        plan = RecordSessionService().build_pre_chain_plan(session)
        attempt = prep_attempt.create_attempt(
            session.id, plan_fingerprint=prep_attempt.plan_fingerprint(plan),
            deadline_at=timezone.now() + timedelta(seconds=60),
            total=len(plan['entries']), estimated_ms=plan['estimated_ms'],
            execution=prep_attempt.EXECUTION_LOCAL,
            secrets=[entry.get('secrets') for entry in plan['entries']])
        RecordSession.objects.filter(id=session.id).update(status='prep_failed')
        prep_attempt.record_failure(
            session.id, attempt_id=attempt['attempt_id'],
            legacy={'error': {'error': 'boom'}}, cancel_reason='failed')
        if cleanup_state:
            prep_attempt.mark_cleanup(
                session.id, attempt['attempt_id'], cleanup_state)
        session.refresh_from_db()
        return session, attempt['attempt_id']

    def test_local_retry_conflicts_while_cleanup_pending(self):
        session, attempt_id = self._local_session(cleanup_state=None)
        with patch('apps.ui_auto.recorder_views.recorder_service.start_session') as start:
            res = self.api.post(self._url(session), {}, format='json')
        self.assertEqual(res.status_code, 409, res.json())
        self.assertIn('清理未完成', res.data['message'])
        start.assert_not_called()
        session.refresh_from_db()
        self.assertEqual(self.prep_state(session)['attempt_id'], attempt_id)

    def test_local_retry_keeps_previous_attempt_state(self):
        """认领不再整字段重置 prep_state（旧 attempt 留存到新 attempt 建立）。"""
        session, attempt_id = self._local_session()
        with patch('apps.ui_auto.recorder_views.recorder_service.start_session',
                   return_value=True):
            res = self.api.post(self._url(session), {}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        session.refresh_from_db()
        self.assertEqual(session.status, 'preparing')
        state = self.prep_state(session)
        self.assertEqual(state['attempt_id'], attempt_id)
        self.assertEqual(state['cleanup_state'], prep_attempt.CLEANUP_CLEANED)
        self.assertEqual(session.pre_chain_vars, {})

    def test_local_retry_rolls_back_claim_when_start_fails(self):
        session, attempt_id = self._local_session()
        with patch('apps.ui_auto.recorder_views.recorder_service.start_session',
                   return_value=False):
            res = self.api.post(self._url(session), {}, format='json')
        self.assertEqual(res.status_code, 500, res.json())
        session.refresh_from_db()
        self.assertEqual(session.status, 'prep_failed')
        self.assertEqual(self.prep_state(session)['attempt_id'], attempt_id)


# ---------------- P1-5：DELETE 不得让未清理 attempt 失去归属 ----------------

class PrepDeleteGuardTest(TestCase, RedisMixin, PrepFixturesMixin):
    """删除前必须收口前置 attempt：未清理 → 409；清理后可删。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def _url(self, session):
        return f'/api/v1/ui/record-sessions/{session.id}/'

    def test_delete_blocked_while_live_attempt(self):
        session = self.make_prep_session()
        agent_channel.acquire_session_map(self.agent.id, session.id)
        with patch.object(agent_channel, 'send_command', return_value=7) as send:
            res = self.api.delete(self._url(session))
        self.assertEqual(res.status_code, 409, res.json())
        self.assertIn('前置清理未完成', res.data['message'])
        self.assertTrue(RecordSession.objects.filter(id=session.id).exists())
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1], 'stop_session')

    def test_delete_after_cleanup_succeeds(self):
        session = self.make_prep_session()
        state = self.prep_state(session)
        RecordSession.objects.filter(id=session.id).update(status='prep_failed')
        prep_attempt.record_failure(
            session.id, attempt_id=state['attempt_id'],
            legacy={'error': {'error': 'boom'}}, cancel_reason='failed')
        prep_attempt.mark_cleanup(
            session.id, state['attempt_id'], prep_attempt.CLEANUP_CLEANED)
        res = self.api.delete(self._url(session))
        self.assertEqual(res.status_code, 200, res.json())
        self.assertFalse(RecordSession.objects.filter(id=session.id).exists())

    # ---- D1：prep_failed／stopped 的 cleanup_pending 会话不得被「成功」删除 ----

    def _failed_cleanup_pending(self, *, status='prep_failed'):
        """前置失败后停在清理协调中（cleanup_state 未落）的会话。"""
        session = self.make_prep_session()
        state = self.prep_state(session)
        prep_attempt.record_failure(
            session.id, attempt_id=state['attempt_id'],
            legacy={'error': {'error': 'boom'}}, cancel_reason='failed')
        if status != 'prep_failed':
            RecordSession.objects.filter(id=session.id).update(status=status)
        session.refresh_from_db()
        return session, state['attempt_id']

    def test_delete_cleanup_pending_409_keeps_session_and_maps(self):
        """D1：cleanup_pending 时删除必须 409 + 重发 stop，不得删行泄漏映射。"""
        session, attempt_id = self._failed_cleanup_pending()
        self.assertEqual(session.status, 'prep_failed')
        agent_channel.acquire_session_map(self.agent.id, session.id)
        agent_channel.mark_dispatch_pending(session.id)
        with patch.object(agent_channel, 'send_command', return_value=7) as send:
            res = self.api.delete(self._url(session))
        self.assertEqual(res.status_code, 409, res.json())
        self.assertIn('前置清理未完成', res.data['message'])
        self.assertTrue(RecordSession.objects.filter(id=session.id).exists())
        self.assertEqual(self.redis.get(f'agent:{self.agent.id}:session'),
                         str(session.id))
        self.assertEqual(self.redis.get(f'session:{session.id}'), str(self.agent.id))
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1], 'stop_session')
        self.assertEqual(send.call_args.args[2]['attempt_id'], attempt_id)
        self.assertEqual(self.prep_state(session)['internal_phase'],
                         prep_attempt.PHASE_CLEANUP_PENDING)

    def test_delete_stopped_status_cleanup_pending_409(self):
        """D1：状态已被写成 stopped 也不得跳过清理门禁。"""
        session, attempt_id = self._failed_cleanup_pending(status='stopped')
        agent_channel.acquire_session_map(self.agent.id, session.id)
        with patch.object(agent_channel, 'send_command', return_value=8) as send:
            res = self.api.delete(self._url(session))
        self.assertEqual(res.status_code, 409, res.json())
        self.assertTrue(RecordSession.objects.filter(id=session.id).exists())
        self.assertEqual(self.redis.get(f'agent:{self.agent.id}:session'),
                         str(session.id))
        self.assertEqual(send.call_args.args[2]['attempt_id'], attempt_id)

    def test_stop_cleanup_pending_409_and_does_not_claim_stopped(self):
        """D1 停止路径：清理未完成 → 409 + 下发 stop，不伪造「已停止」。"""
        session, attempt_id = self._failed_cleanup_pending()
        agent_channel.acquire_session_map(self.agent.id, session.id)
        with patch.object(agent_channel, 'send_command', return_value=9) as send:
            res = self.api.post(
                f'/api/v1/ui/record-sessions/{session.id}/stop/', {}, format='json')
        self.assertEqual(res.status_code, 409, res.json())
        session.refresh_from_db()
        self.assertEqual(session.status, 'prep_failed')
        self.assertEqual(prep_attempt.state_of(session)['internal_phase'],
                         prep_attempt.PHASE_CLEANUP_PENDING)
        self.assertEqual(send.call_args.args[1], 'stop_session')
        self.assertEqual(send.call_args.args[2]['attempt_id'], attempt_id)
        self.assertEqual(self.redis.get(f'agent:{self.agent.id}:session'),
                         str(session.id))

    def test_delete_releases_leaked_map_after_cleanup(self):
        """D1：清理（cleaned/lost）完成后删除要顺带释放遗留映射，不留 Redis 键。"""
        session, attempt_id = self._failed_cleanup_pending()
        prep_attempt.mark_cleanup(
            session.id, attempt_id, prep_attempt.CLEANUP_LOST)
        # 模拟历史泄漏：清理已收口但 agent/session 双键仍在
        agent_channel.acquire_session_map(self.agent.id, session.id)
        agent_channel.mark_dispatch_pending(session.id)
        res = self.api.delete(self._url(session))
        self.assertEqual(res.status_code, 200, res.json())
        self.assertFalse(RecordSession.objects.filter(id=session.id).exists())
        self.assertIsNone(self.redis.get(f'agent:{self.agent.id}:session'))
        self.assertIsNone(self.redis.get(f'session:{session.id}'))
        self.assertIsNone(agent_channel.read_dispatch_pending(session.id))
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.status, 'online')

    def test_delete_cleanup_pending_then_ack_then_delete(self):
        """D1：先 409 等待，prep_ack 收口后可删且不泄漏映射。"""
        session, attempt_id = self._failed_cleanup_pending()
        agent_channel.acquire_session_map(self.agent.id, session.id)
        with patch.object(agent_channel, 'send_command', return_value=11):
            blocked = self.api.delete(self._url(session))
        self.assertEqual(blocked.status_code, 409, blocked.json())

        agent_service.accept_prep_ack(self.agent, {
            'session_id': session.id, 'attempt_id': attempt_id,
            'cleanup_state': prep_attempt.CLEANUP_CLEANED})
        res = self.api.delete(self._url(session))
        self.assertEqual(res.status_code, 200, res.json())
        self.assertFalse(RecordSession.objects.filter(id=session.id).exists())
        self.assertIsNone(self.redis.get(f'agent:{self.agent.id}:session'))
        self.assertIsNone(self.redis.get(f'session:{session.id}'))

    def test_delete_local_cleanup_pending_409_then_cleaned_deletes(self):
        """边界：本地会话未收口同样 409，清理完成后可删。"""
        session = RecordSession.objects.create(
            project=self.project, name='本地前置', host=HOST, status='preparing',
            pre_cases=[self.pre.id], created_by=self.user)
        plan = RecordSessionService().build_pre_chain_plan(session)
        attempt = prep_attempt.create_attempt(
            session.id, plan_fingerprint=prep_attempt.plan_fingerprint(plan),
            deadline_at=timezone.now() + timedelta(minutes=5),
            total=len(plan['entries']), estimated_ms=plan['estimated_ms'],
            execution=prep_attempt.EXECUTION_LOCAL, agent_id=None)
        self.assertIsNotNone(attempt)
        prep_attempt.record_failure(
            session.id, attempt_id=attempt['attempt_id'],
            legacy={'error': {'error': 'boom'}}, cancel_reason='failed')
        with patch('apps.ui_auto.recorder_views.recorder_service.stop_session',
                   return_value=True) as stop:
            blocked = self.api.delete(self._url(session))
        self.assertEqual(blocked.status_code, 409, blocked.json())
        stop.assert_called_once_with(session.id)
        self.assertTrue(RecordSession.objects.filter(id=session.id).exists())

        prep_attempt.mark_cleanup(
            session.id, attempt['attempt_id'], prep_attempt.CLEANUP_CLEANED)
        res = self.api.delete(self._url(session))
        self.assertEqual(res.status_code, 200, res.json())
        self.assertFalse(RecordSession.objects.filter(id=session.id).exists())

    def test_delete_recording_prechain_session_still_allowed(self):
        """回归：已成功开录（attempt finished、无清理态）的会话照常可删。"""
        session = self.make_prep_session()
        state = self.prep_state(session)
        prep_attempt.accept_success(
            session.id, state['attempt_id'],
            fingerprint=state['plan_fingerprint'], chain_vars={},
            secrets=prep_attempt.SecretMaterial([]))
        prep_attempt.mark_arming(session.id, state['attempt_id'])
        prep_attempt.mark_recording(session.id, state['attempt_id'])
        session.refresh_from_db()
        self.assertEqual(session.status, 'recording')
        with patch.object(agent_channel, 'send_command', return_value=12):
            res = self.api.delete(self._url(session))
        self.assertEqual(res.status_code, 200, res.json())
        self.assertFalse(RecordSession.objects.filter(id=session.id).exists())

    def test_delete_without_prep_agent_session_unchanged(self):
        """回归：无前置 Agent 会话（无 attempt）删除口径不变。"""
        session = RecordSession.objects.create(
            project=self.project, name='无前置', host=HOST, status='recording',
            created_by=self.user, agent=self.agent)
        agent_channel.acquire_session_map(self.agent.id, session.id)
        with patch.object(agent_channel, 'send_command', return_value=13) as send:
            res = self.api.delete(self._url(session))
        self.assertEqual(res.status_code, 200, res.json())
        self.assertFalse(RecordSession.objects.filter(id=session.id).exists())
        self.assertEqual(send.call_args.args[1], 'stop_session')
        self.assertIsNone(self.redis.get(f'agent:{self.agent.id}:session'))
        self.assertIsNone(self.redis.get(f'session:{session.id}'))


# ---------------- D2：新进程「无活动现场」声明对账旧会话 ----------------

class PrepIdleReconcileTest(TestCase, RedisMixin, PrepFixturesMixin):
    """Agent 重启后心跳正常但旧会话仍 recording/preparing：按现场真相收口。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self._broadcast_patch = patch.object(
            agent_channel, 'broadcast', return_value=True)
        self.broadcast = self._broadcast_patch.start()
        self.addCleanup(self._broadcast_patch.stop)

    def _age(self, session, seconds=60):
        RecordSession.objects.filter(id=session.id).update(
            created_at=timezone.now() - timedelta(seconds=seconds))
        session.refresh_from_db()

    def closed_events(self):
        return [call for call in self.broadcast.call_args_list
                if call.args[1] == 'session_closed']

    def test_idle_declaration_marks_live_attempt_lost_and_releases(self):
        """有前置 attempt 但本机无现场：按 lost 收口（不伪称 cleaned）+ 释放映射。"""
        session = self.make_prep_session()
        self._age(session)
        agent_channel.acquire_session_map(self.agent.id, session.id)

        closed = agent_service.reconcile_idle_agent_sessions(self.agent)

        self.assertEqual(closed, [session.id])
        session.refresh_from_db()
        self.assertEqual(session.status, 'prep_failed')
        state = prep_attempt.state_of(session)
        self.assertEqual(state['cleanup_state'], prep_attempt.CLEANUP_LOST)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_FINISHED)
        self.assertNotEqual(state['cleanup_state'], prep_attempt.CLEANUP_CLEANED)
        self.assertTrue(prep_attempt.attempt_released(state))
        self.assertIsNone(self.redis.get(f'agent:{self.agent.id}:session'))
        self.assertIsNone(self.redis.get(f'session:{session.id}'))
        events = self.closed_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].args[2]['reason'], 'browser_lost')
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.status, 'online')  # 状态以心跳为准

    def test_idle_declaration_skips_dispatch_window(self):
        """派发看门狗仍在跑（刚下发）时不抢收口，交给 ready/超时看门狗。"""
        session = self.make_prep_session()
        self._age(session)
        agent_channel.acquire_session_map(self.agent.id, session.id)
        agent_channel.mark_dispatch_pending(session.id)

        self.assertEqual(agent_service.reconcile_idle_agent_sessions(self.agent), [])
        session.refresh_from_db()
        self.assertEqual(session.status, 'preparing')
        self.assertEqual(prep_attempt.state_of(session)['internal_phase'],
                         prep_attempt.PHASE_DISPATCHED)

    def test_idle_declaration_skips_just_created_session(self):
        """刚创建的会话（删行/派发窗口）不在本轮收口，避免误杀在场会话。"""
        session = self.make_prep_session()
        agent_channel.acquire_session_map(self.agent.id, session.id)

        self.assertEqual(agent_service.reconcile_idle_agent_sessions(self.agent), [])
        session.refresh_from_db()
        self.assertEqual(session.status, 'preparing')
        self.assertEqual(self.redis.get(f'session:{session.id}'), str(self.agent.id))

    def test_idle_declaration_keeps_other_agent_sessions(self):
        """只对账本 Agent 的会话（跨 Agent 不串味）。"""
        other = Agent.objects.create(
            project=self.project, user=self.user, name='Agent-other', status='online',
            token_hash=agent_service.hash_secret('other-token'),
            token_expires_at=timezone.now() + timedelta(days=90))
        session = self.make_prep_session()
        RecordSession.objects.filter(id=session.id).update(agent=other)
        self._age(session)
        agent_channel.acquire_session_map(other.id, session.id)

        self.assertEqual(agent_service.reconcile_idle_agent_sessions(self.agent), [])
        session.refresh_from_db()
        self.assertEqual(session.status, 'preparing')
        self.assertEqual(self.redis.get(f'session:{session.id}'), str(other.id))


class PrepDeleteConcurrencyTest(TransactionTestCase, RedisMixin, PrepFixturesMixin):
    """并发删除/停止：清理未完成时谁都删不掉；收口后删除不泄漏映射/键。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self._broadcast_patch = patch.object(
            agent_channel, 'broadcast', return_value=True)
        self._broadcast_patch.start()
        self.addCleanup(self._broadcast_patch.stop)

    def _url(self, session):
        return f'/api/v1/ui/record-sessions/{session.id}/'

    def _client(self):
        api = APIClient()
        api.force_authenticate(self.user)
        return api

    def _failed_cleanup_pending(self):
        session = self.make_prep_session()
        state = self.prep_state(session)
        prep_attempt.record_failure(
            session.id, attempt_id=state['attempt_id'],
            legacy={'error': {'error': 'boom'}}, cancel_reason='failed')
        session.refresh_from_db()
        return session, state['attempt_id']

    def _run_two(self, first, second):
        results = []
        barrier = threading.Barrier(2)

        def worker(callback):
            from django.db import connection
            barrier.wait()
            try:
                results.append(callback())
            except Exception as e:  # noqa: BLE001 并发异常需暴露给断言
                results.append(e)
            finally:
                connection.close()

        threads = [threading.Thread(target=worker, args=(cb,))
                   for cb in (first, second)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        return results

    def test_concurrent_delete_while_cleanup_pending_never_removes_row(self):
        """并发删除：清理未完成时两个请求都 409，会话与双键映射都保留。"""
        session, attempt_id = self._failed_cleanup_pending()
        agent_channel.acquire_session_map(self.agent.id, session.id)
        with patch.object(agent_channel, 'send_command', return_value=31) as send:
            results = self._run_two(
                lambda: self._client().delete(self._url(session)),
                lambda: self._client().delete(self._url(session)))

        self.assertTrue(all(not isinstance(item, Exception) for item in results),
                        results)
        self.assertEqual(sorted(item.status_code for item in results), [409, 409],
                         results)
        self.assertTrue(RecordSession.objects.filter(id=session.id).exists())
        self.assertEqual(self.redis.get(f'agent:{self.agent.id}:session'),
                         str(session.id))
        self.assertEqual(self.redis.get(f'session:{session.id}'), str(self.agent.id))
        self.assertEqual(
            {call.args[2]['attempt_id'] for call in send.call_args_list},
            {attempt_id})

    def test_concurrent_stop_and_delete_after_cleanup(self):
        """清理收口后 stop 与 delete 并发：删除成功且不留映射，stop 不得伪造成功。"""
        session, attempt_id = self._failed_cleanup_pending()
        prep_attempt.mark_cleanup(
            session.id, attempt_id, prep_attempt.CLEANUP_CLEANED)
        agent_channel.acquire_session_map(self.agent.id, session.id)
        with patch.object(agent_channel, 'send_command', return_value=32):
            results = self._run_two(
                lambda: self._client().post(
                    f'/api/v1/ui/record-sessions/{session.id}/stop/', {},
                    format='json'),
                lambda: self._client().delete(self._url(session)))

        self.assertTrue(all(not isinstance(item, Exception) for item in results),
                        results)
        codes = sorted(item.status_code for item in results)
        self.assertIn(200, codes, results)
        self.assertTrue(all(code in (200, 400, 404) for code in codes), codes)
        self.assertFalse(RecordSession.objects.filter(id=session.id).exists())
        self.assertIsNone(self.redis.get(f'agent:{self.agent.id}:session'))
        self.assertIsNone(self.redis.get(f'session:{session.id}'))


# ---------------- P0-2 / P1-3 / P1-4：重连与扫描兜底 ----------------

class PrepScanArmStopTest(TestCase, RedisMixin, PrepFixturesMixin):
    """无 preparation 的重连、截止前补发 arm、标 lost 前下发 stop。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self.session = self.make_prep_session()
        state = self.prep_state(self.session)
        self.attempt_id = state['attempt_id']
        self.fingerprint = state['plan_fingerprint']

    def _to_arming(self):
        agent_service.accept_prep_result(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'plan_fingerprint': self.fingerprint, 'ok': True, 'chain_vars': {}})
        self.assertEqual(self.prep_state(self.session)['internal_phase'],
                         prep_attempt.PHASE_ARMING)

    def test_reconcile_without_preparation_rearms_in_arming(self):
        """armed 后 Agent 只报 active（无 preparation）也必须补发 arm。"""
        self._to_arming()
        out = agent_service.reconcile_agent_session_state(self.agent, {
            'session_id': self.session.id, 'active': True})
        self.assertFalse(out['ready'])
        self.assertEqual(out['action'], 'rearm')
        self.assertEqual(out['arm'], {'session_id': self.session.id,
                                      'attempt_id': self.attempt_id})

    def test_reconcile_without_preparation_keeps_running_attempt_waiting(self):
        """未 arm 的执行中 attempt：只保持等待，不起播 ready/不补发。"""
        agent_service.accept_prep_started(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'plan_fingerprint': self.fingerprint})
        out = agent_service.reconcile_agent_session_state(self.agent, {
            'session_id': self.session.id, 'active': True})
        self.assertFalse(out['ready'])
        self.assertEqual(out['action'], 'preparing')
        self.assertNotIn('arm', out)

    def test_scan_resends_arm_before_deadline(self):
        """扫描在截止前对 pending_arm/arming 在线会话补发 arm。"""
        self._to_arming()
        with patch.object(agent_channel, 'send_command', return_value=88) as send:
            agent_service.scan_prep_attempts()
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1], 'arm_recorder')
        self.assertEqual(send.call_args.args[2]['attempt_id'], self.attempt_id)
        self.assertEqual(self.prep_state(self.session)['internal_phase'],
                         prep_attempt.PHASE_ARMING)

    def test_scan_arm_resend_failure_only_warns(self):
        self._to_arming()
        with patch.object(agent_channel, 'send_command',
                          side_effect=agent_channel.ChannelUnavailable('down')):
            self.assertEqual(agent_service.scan_prep_attempts(), [])
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')

    def test_scan_sends_stop_before_marking_lost(self):
        """在线 Agent 宽限过期：先下发 stop_session，再标 lost 释放（不谎称关闭）。"""
        self.redis.set(agent_channel.dispatch_key(self.session.id), '1', ex=300)
        agent_channel.acquire_session_map(self.agent.id, self.session.id)
        prep_attempt.merge_prep_state(self.session.id, {
            'deadline_at': (timezone.now() - timedelta(seconds=1)).isoformat(),
            'internal_phase': prep_attempt.PHASE_CLEANUP_PENDING,
            'cancel_reason': 'timeout'})
        order = []
        original_mark = prep_attempt.mark_cleanup

        def _mark(*args, **kwargs):
            order.append(('mark', args[2]))
            return original_mark(*args, **kwargs)

        with patch.object(agent_channel, 'send_command',
                          side_effect=lambda *a, **k: order.append(
                              ('send', a[1], a[2].get('attempt_id'))) or 5), \
                patch.object(prep_attempt, 'mark_cleanup', side_effect=_mark):
            settled = agent_service.scan_prep_attempts(
                now=timezone.now() + timedelta(seconds=3600))
        self.assertIn(self.session.id, settled)
        self.assertEqual(order, [
            ('send', 'stop_session', self.attempt_id),
            ('mark', prep_attempt.CLEANUP_LOST),
        ])
        state = self.prep_state(self.session)
        self.assertEqual(state['cleanup_state'], prep_attempt.CLEANUP_LOST)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_FINISHED)
        self.assertIsNone(agent_channel.occupied_session_id(self.agent.id))


# ---------------- P2：preparation null / 重复 ready / 本地失败脱敏 ----------------

class PrepReconnectNullTest(TestCase, RedisMixin, PrepFixturesMixin):
    """preparation: null 视为「无准备」，不当作协议错误。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self.session = self.make_prep_session()

    def test_preparation_null_is_accepted(self):
        self.assertIsNone(prep_protocol.preparation_of({'preparation': None}))
        out = agent_service.reconcile_agent_session_state(self.agent, {
            'session_id': self.session.id, 'active': True, 'preparation': None})
        self.assertFalse(out['ready'])
        self.assertEqual(out['action'], 'preparing')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')


class PrepLocalFailureSanitizeTest(TestCase, RedisMixin, PrepFixturesMixin):
    """本地失败留痕走 prep_protocol 脱敏；本地 attempt 落 secrets 摘要。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()

    def test_mark_prep_failed_sanitizes_secret_url_and_screenshot(self):
        session = RecordSession.objects.create(
            project=self.project, name='本地失败', host=HOST, status='preparing',
            pre_cases=[self.pre.id], created_by=self.user)
        plan = RecordSessionService().build_pre_chain_plan(session)
        attempt = prep_attempt.create_attempt(
            session.id, plan_fingerprint=prep_attempt.plan_fingerprint(plan),
            deadline_at=timezone.now() + timedelta(seconds=60),
            total=len(plan['entries']), estimated_ms=plan['estimated_ms'],
            execution=prep_attempt.EXECUTION_LOCAL,
            secrets=[entry.get('secrets') for entry in plan['entries']])
        RecordSessionService()._mark_prep_failed(
            session.id,
            f'打开 {PRE_HOST}/login?token=abc 失败，密码 {SECRET_VALUE}',
            case_id=self.pre.id, case_name='前置登录', step_seq=1,
            step_action='input', screenshot='data:image/png;base64,AAAA',
            attempt_id=attempt['attempt_id'], cancel_reason='failed',
            category='navigation', secrets=[{'login_pwd': SECRET_VALUE}])
        session.refresh_from_db()
        state = prep_attempt.state_of(session)
        dump = json.dumps(state, ensure_ascii=False)
        self.assertNotIn('token=abc', dump)
        self.assertNotIn(SECRET_VALUE, dump)
        # 本地失败卡片沿用 US-RECORD-05：服务端自产截图保留（Agent 上行仍丢弃 data URL）
        self.assertTrue(state['error']['screenshot'].startswith('data:image/png;base64,'))
        self.assertEqual(state['error']['category'], 'navigation')
        self.assertEqual(state['error']['code'], 'prep_failed')
        self.assertIn('失败', state['error']['error'])
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_CLEANUP_PENDING)

    def test_local_attempt_stores_secret_digests(self):
        """本地 start_session 建 attempt 时传入全部 entries secrets（只落摘要）。"""
        session = RecordSession.objects.create(
            project=self.project, name='本地摘要', host=HOST, status='preparing',
            pre_cases=[self.pre.id], created_by=self.user)
        captured = {}

        def fake_create(session_id, **kwargs):
            captured.update(kwargs)
            return None

        with patch.object(prep_attempt, 'create_attempt', side_effect=fake_create):
            RecordSessionService().start_session(session.id)
        self.assertIn('secrets', captured)
        self.assertEqual(captured['secrets'], [{'login_pwd': SECRET_VALUE}])

# ---------------- arming 幂等补发 ----------------

class PrepArmResendTest(TestCase, RedisMixin, PrepFixturesMixin):
    """arming 阶段允许幂等补发 arm；对账在 arming 且截止前也补发。"""

    def setUp(self):
        self.start_redis()
        self.make_fixtures()
        self.session = self.make_prep_session()
        state = self.prep_state(self.session)
        self.attempt_id = state['attempt_id']
        self.fingerprint = state['plan_fingerprint']
        agent_service.accept_prep_started(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'plan_fingerprint': self.fingerprint})
        agent_service.accept_prep_result(self.agent, {
            'session_id': self.session.id, 'attempt_id': self.attempt_id,
            'plan_fingerprint': self.fingerprint, 'ok': True, 'chain_vars': {}})
        self.assertEqual(self.prep_state(self.session)['internal_phase'],
                         prep_attempt.PHASE_ARMING)

    def test_prepare_arm_resends_in_arming(self):
        arm = agent_service.prepare_arm(self.session.id, self.attempt_id)
        self.assertTrue(arm['armed'])
        self.assertTrue(arm['resend'])
        self.assertEqual(arm['payload'], {'session_id': self.session.id,
                                          'attempt_id': self.attempt_id})
        self.assertEqual(self.prep_state(self.session)['internal_phase'],
                         prep_attempt.PHASE_ARMING)

    def test_reconcile_resends_arm_in_arming(self):
        out = agent_service.reconcile_agent_session_state(self.agent, {
            'session_id': self.session.id, 'active': True,
            'preparation': {'attempt_id': self.attempt_id,
                            'plan_fingerprint': self.fingerprint,
                            'phase': 'arming', 'progress_seq': 1,
                            'result_pending': False}})
        self.assertEqual(out['action'], 'rearm')
        self.assertEqual(out['arm']['attempt_id'], self.attempt_id)

    def test_arming_resend_blocked_after_cancel_or_deadline(self):
        agent_service.cancel_agent_prep(self.session, reason='cancelled')
        self.assertFalse(agent_service.prepare_arm(
            self.session.id, self.attempt_id)['armed'])
        other = self.make_prep_session(deadline_at=timezone.now())
        state = self.prep_state(other)
        prep_attempt.merge_prep_state(other.id, {
            'internal_phase': prep_attempt.PHASE_SUCCEEDED_PENDING_ARM})
        self.assertEqual(
            agent_service.prepare_arm(other.id, state['attempt_id'])['reason'],
            'deadline_expired')
