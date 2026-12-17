"""WP2：纯 JSON 前置计划、attempt 权威状态、变量提交与恢复扫描。

覆盖任务书 WP2：计划序列化／未知关键字段执行前拒绝、指纹稳定与变化（含同长度
不同内容回归）、创建／重试单赢家、进度单调、旧回执、变量原子提交与不可信集合
fail-closed、DB／Redis／日志无秘密和未提交变量、重启恢复／合法断线／进程丢失、
prep_failed 未释放、清理前重试冲突。

不覆盖（任务书边界）：consumers／WS 协议（WP3）、agent_runtime（WP4）、三入口与
前端（WP5）；本模块不解除 Agent＋pre_cases 400。
"""
import json
import threading
import time
from datetime import timedelta
from unittest.mock import MagicMock, patch

import fakeredis
from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from apps.core.models import Project
from apps.ui_auto.models import (
    Agent, AuthProfile, RecordSession, RecordStep, TestCase as UiTestCase,
)
from apps.ui_auto.services import agent_service, prep_attempt, redis_runtime
from apps.ui_auto.services.execution_queue import ExecutionQueue
from apps.ui_auto.services.recorder_service import (
    RecordSessionService, steps_fingerprint,
)
from client_runtime.public import step_executor

HOST = 'https://example.com'
PRE_HOST = 'https://pre.example.com'
SECRET_VALUE = 'pw-WP2-9f3c1a'
SECRET_KEY = 'login_pwd'
AUTH_COOKIE = 'tok-WP2-77c1'


def _make_pre(project, user, *, name='前置登录', secrets=None, steps=None,
              host=PRE_HOST):
    """录制形态前置：用例 + 来源会话（有步骤），可带 secret。"""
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


def _redis_dump(redis_client):
    parts = []
    for key in redis_client.keys('*'):
        parts.append(str(key))
        parts.append(str(redis_client.get(key)))
    return ' '.join(parts)


class PrepPlanTest(TestCase):
    """2.1／2.2：纯 JSON 计划、未知字段拒绝、指纹稳定与变化。"""

    def setUp(self):
        self.user = User.objects.create_user(username='wp2_plan', password='12345')
        self.project = Project.objects.create(name='WP2 计划', owner=self.user)
        self.secrets = {SECRET_KEY: SECRET_VALUE}
        self.pre, self.source = _make_pre(
            self.project, self.user, secrets=self.secrets)
        self.pre2, _ = _make_pre(
            self.project, self.user, name='前置二',
            steps=[{'action': 'assert_text', 'method': 'css selector',
                    'value': '#welcome', 'input_value': '欢迎',
                    'extra': {'extract_var': 'welcome'}}])
        self.auth = AuthProfile.objects.create(
            project=self.project, host=HOST, name='登录态',
            storage_state={'cookies': [{'name': 'sid', 'value': AUTH_COOKIE}]},
            last_refreshed_at=timezone.now())
        self.session = RecordSession.objects.create(
            project=self.project, name='主会话', host=HOST, status='preparing',
            pre_cases=[self.pre.id, self.pre2.id], auth_profile=self.auth,
            created_by=self.user)

    def _plan(self, session=None):
        return RecordSessionService().build_pre_chain_plan(session or self.session)

    def test_plan_is_pure_json_with_ordered_entries(self):
        plan = self._plan()
        json.dumps(plan)  # 不得含 ORM 对象
        self.assertEqual([e['case_id'] for e in plan['entries']],
                         [self.pre.id, self.pre2.id])
        self.assertEqual([e['index'] for e in plan['entries']], [0, 1])
        self.assertEqual(plan['host'], HOST)
        self.assertEqual(plan['viewport'], {'width': 1280, 'height': 720})
        self.assertFalse(plan['ignore_https_errors'])
        self.assertEqual(plan['auth']['storage_state'],
                         {'cookies': [{'name': 'sid', 'value': AUTH_COOKIE}]})
        self.assertEqual(plan['entries'][0]['storage_state'], None)
        self.assertEqual(plan['entries'][0]['secrets'], self.secrets)
        self.assertEqual(plan['entries'][0]['host'], PRE_HOST)
        self.assertEqual(plan['entries'][0]['source_session_id'], self.source.id)
        self.assertEqual(plan['entries'][0]['steps_fingerprint'],
                         steps_fingerprint(self.source.steps.all().order_by('seq')))
        step = plan['entries'][0]['steps'][0]
        self.assertIsInstance(step, dict)
        self.assertEqual(step['action'], 'click')
        self.assertLessEqual(set(step), set(step_executor.STEP_FIELDS))
        # 第二个前置的声明式提取信息只保留在执行字段里
        self.assertEqual(
            plan['entries'][1]['steps'][0]['extra']['extract_var'], 'welcome')
        self.assertGreaterEqual(plan['timeout_seconds'], 120)
        self.assertTrue(plan['deadline_at'])

    def test_plan_unknown_step_field_rejected_before_execution(self):
        plan = self._plan()
        plan['entries'][0]['steps'][0]['bogus_field'] = 'x'
        with self.assertRaises(prep_attempt.PrepPlanInvalid):
            prep_attempt.validate_plan(plan)

    def test_plan_unknown_entry_and_top_field_rejected(self):
        plan = self._plan()
        plan['entries'][0]['capabilities'] = ['evaluate']
        with self.assertRaises(prep_attempt.PrepPlanInvalid):
            prep_attempt.validate_plan(plan)
        plan = self._plan()
        plan['provider'] = 'agent-v9'
        with self.assertRaises(prep_attempt.PrepPlanInvalid):
            prep_attempt.validate_plan(plan)

    def test_plan_agent_only_action_rejected(self):
        RecordStep.objects.create(
            session=self.source, seq=2, action='open', value=PRE_HOST)
        plan = self._plan()
        plan['entries'][0]['steps'][0]['action'] = 'evaluate'
        with self.assertRaises(prep_attempt.PrepPlanInvalid):
            prep_attempt.validate_plan(plan)

    def test_plan_with_non_json_payload_rejected(self):
        """计划必须可原样 JSON 序列化（不得夹带 ORM 对象/任意实例）。"""
        plan = self._plan()
        plan['entries'][0]['steps'][0]['extra']['element'] = object()
        with self.assertRaises(prep_attempt.PrepPlanInvalid):
            prep_attempt.validate_plan(plan)
        plan = self._plan()
        plan['viewport'] = {'width': '1280', 'height': 720}
        with self.assertRaises(prep_attempt.PrepPlanInvalid):
            prep_attempt.validate_plan(plan)

    def test_fingerprint_stable_ignores_secrets_and_auth(self):
        fp = prep_attempt.plan_fingerprint(self._plan())
        self.assertEqual(fp, prep_attempt.plan_fingerprint(self._plan()))
        # secrets 变化不进指纹
        self.pre.secrets = {SECRET_KEY: 'another-value'}
        self.pre.save(update_fields=['secrets'])
        self.assertEqual(fp, prep_attempt.plan_fingerprint(self._plan()))
        # storage_state 变化不进指纹
        self.auth.storage_state = {'cookies': [{'name': 'sid', 'value': 'rotated'}]}
        self.auth.save(update_fields=['storage_state'])
        self.assertEqual(fp, prep_attempt.plan_fingerprint(self._plan()))

    def test_fingerprint_changes_on_same_length_step_content(self):
        """同长度不同内容回归：steps_fingerprint 与计划指纹都必须变化。"""
        before_steps = steps_fingerprint(self.source.steps.all().order_by('seq'))
        before_fp = prep_attempt.plan_fingerprint(self._plan())
        step = self.source.steps.get(seq=1)
        self.assertEqual(len(step.value), len('#logon'))
        step.value = '#logon'
        step.save(update_fields=['value'])
        after_steps = steps_fingerprint(self.source.steps.all().order_by('seq'))
        after_fp = prep_attempt.plan_fingerprint(self._plan())
        self.assertNotEqual(before_steps, after_steps)
        self.assertNotEqual(before_fp, after_fp)
        # 计划条目内的步骤 dict 同样生效（Agent 侧核对口径）
        plan = self._plan()
        self.assertEqual(plan['entries'][0]['steps'][0]['value'], '#logon')

    def test_validate_plan_rejects_fingerprint_mismatch(self):
        plan = self._plan()
        fp = prep_attempt.plan_fingerprint(plan)
        prep_attempt.validate_plan(plan, fingerprint=fp)
        plan['entries'][0]['steps'][0]['value'] = '#other'
        with self.assertRaises(prep_attempt.PrepPlanInvalid):
            prep_attempt.validate_plan(plan, fingerprint=fp)

    def test_forged_steps_fingerprint_same_length_still_changes_plan_fingerprint(self):
        """伪造/改写 steps_fingerprint（同长度）也必须被计划指纹发现。"""
        plan = self._plan()
        fp = prep_attempt.plan_fingerprint(plan)
        original = plan['entries'][0]['steps_fingerprint']
        forged = ('0' if original[0] != '0' else '1') + original[1:]
        self.assertEqual(len(forged), len(original))
        self.assertNotEqual(forged, original)
        plan['entries'][0]['steps_fingerprint'] = forged
        self.assertNotEqual(prep_attempt.plan_fingerprint(plan), fp)
        with self.assertRaises(prep_attempt.PrepPlanInvalid):
            prep_attempt.validate_plan(plan, fingerprint=fp)

    def test_tampered_plan_not_executed_by_local_chain(self):
        """未知关键字段在任何步骤执行前拒绝（本地 worker 同一校验入口）。"""
        service = RecordSessionService()
        plan = self._plan()
        attempt = prep_attempt.create_attempt(
            self.session.id,
            plan_fingerprint=prep_attempt.plan_fingerprint(plan),
            deadline_at=timezone.now() + timedelta(seconds=120),
            total=len(plan['entries']), estimated_ms=plan['estimated_ms'],
            execution=prep_attempt.EXECUTION_LOCAL)
        plan['attempt_id'] = attempt['attempt_id']
        plan['deadline_at'] = attempt['deadline_at']
        plan['entries'][0]['steps'][0]['unexpected'] = 'x'
        with patch('apps.ui_auto.services.recorder_service.execute_step') as mock_exec:
            ok, _ = service._run_pre_chain(
                self.session.id, plan, MagicMock(), MagicMock(),
                threading.Event(), HOST)
        self.assertFalse(ok)
        mock_exec.assert_not_called()
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')
        self.assertIn('校验', self.session.prep_state['error']['error'])

    def test_legacy_no_attempt_path_fail_closed_on_secret_vars(self):
        """无 attempt 旧口径路径直写 DB 前同样 fail-closed：命中 secrets 值不落库。"""
        service = RecordSessionService()
        plan = self._plan()

        def fake_exec(ctx, step):
            ctx.render_context['chain_vars'][SECRET_KEY] = SECRET_VALUE

        with patch('apps.ui_auto.services.recorder_service.execute_step',
                   side_effect=fake_exec):
            ok, _ = service._run_pre_chain(
                self.session.id, plan, MagicMock(), MagicMock(),
                threading.Event(), HOST)
        self.assertFalse(ok)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')
        self.assertEqual(self.session.prep_state['error']['category'], 'sensitive_data')
        self.assertNotIn(SECRET_VALUE, str(self.session.prep_state))
        self.assertEqual(self.session.pre_chain_vars, {})

    def test_legacy_no_attempt_path_accepts_safe_vars(self):
        """无 attempt 旧口径路径：不命中 secrets 的链变量照常校验后落库。"""
        service = RecordSessionService()
        plan = self._plan()

        def fake_exec(ctx, step):
            ctx.render_context['chain_vars']['welcome'] = 'u_1'

        with patch('apps.ui_auto.services.recorder_service.execute_step',
                   side_effect=fake_exec):
            ok, _ = service._run_pre_chain(
                self.session.id, plan, MagicMock(), MagicMock(),
                threading.Event(), HOST)
        self.assertTrue(ok)
        self.session.refresh_from_db()
        self.assertEqual(self.session.pre_chain_vars, {'welcome': 'u_1'})
        self.assertEqual(self.session.status, 'preparing')


class PrepAttemptStateTest(TestCase):
    """2.3／2.4：attempt 条件写、单赢家、进度单调、旧回执、失败未释放。"""

    def setUp(self):
        self.user = User.objects.create_user(username='wp2_state', password='12345')
        self.project = Project.objects.create(name='WP2 状态', owner=self.user)
        self.pre, _ = _make_pre(self.project, self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host=HOST, status='preparing',
            pre_cases=[self.pre.id], created_by=self.user)
        self.plan = RecordSessionService().build_pre_chain_plan(self.session)
        self.fp = prep_attempt.plan_fingerprint(self.plan)

    def _create(self, **kwargs):
        params = dict(
            plan_fingerprint=self.fp,
            deadline_at=timezone.now() + timedelta(seconds=120),
            total=len(self.plan['entries']),
            estimated_ms=self.plan['estimated_ms'],
            execution=prep_attempt.EXECUTION_LOCAL)
        params.update(kwargs)
        return prep_attempt.create_attempt(self.session.id, **params)

    def test_create_attempt_single_winner(self):
        first = self._create()
        self.assertIsNotNone(first)
        second = self._create()
        self.assertIsNone(second)
        self.session.refresh_from_db()
        self.assertEqual(self.session.prep_state['attempt_id'], first['attempt_id'])
        self.assertEqual(self.session.prep_state['version'], 1)

    def test_attempt_state_has_required_keys_and_no_plan_or_secrets(self):
        attempt = self._create()
        for key in prep_attempt.ATTEMPT_KEYS:
            self.assertIn(key, attempt)
        self.assertEqual(attempt['internal_phase'], prep_attempt.PHASE_DISPATCHED)
        self.assertEqual(attempt['progress_seq'], 0)
        self.assertIsNone(attempt['cleanup_state'])
        dump = json.dumps(attempt, ensure_ascii=False)
        self.assertNotIn('entries', attempt)
        self.assertNotIn('#login', dump)
        self.assertNotIn(SECRET_VALUE, dump)
        # prep_progress 兼容键仍在（序列化器旧口径可读）
        self.assertEqual(attempt['total'], 1)
        self.assertEqual(attempt['completed'], [])
        self.assertIsNone(attempt['error'])

    def test_progress_monotonic_and_completed_not_shrinking(self):
        attempt = self._create()
        aid = attempt['attempt_id']
        self.assertIsNotNone(prep_attempt.mark_started(self.session.id, aid))
        self.assertIsNotNone(prep_attempt.record_progress(
            self.session.id, aid, progress_seq=1, current_index=1,
            completed=[self.pre.id]))
        # 旧序号／重复序号不生效
        self.assertIsNone(prep_attempt.record_progress(
            self.session.id, aid, progress_seq=1, current_index=1,
            completed=[self.pre.id]))
        self.assertIsNone(prep_attempt.record_progress(
            self.session.id, aid, progress_seq=0, current_index=0, completed=[]))
        # completed 不得回退
        self.assertIsNone(prep_attempt.record_progress(
            self.session.id, aid, progress_seq=2, current_index=0, completed=[]))
        self.assertIsNone(prep_attempt.record_progress(
            self.session.id, aid, progress_seq=2, current_index=0,
            completed=[999]))
        state = prep_attempt.record_progress(
            self.session.id, aid, progress_seq=2, current_index=1,
            completed=[self.pre.id])
        self.assertEqual(state['progress_seq'], 2)
        self.session.refresh_from_db()
        self.assertEqual(self.session.prep_state['completed'], [self.pre.id])
        # 另一进程（新查询）看到同一 DB 事实源
        row = RecordSession.objects.filter(id=self.session.id).values_list(
            'prep_state', flat=True).first()
        self.assertEqual(row['progress_seq'], 2)

    def test_no_redis_dependency_for_attempt_state(self):
        with patch.object(redis_runtime, 'get_client',
                          side_effect=AssertionError('attempt 状态不得依赖 Redis')):
            attempt = self._create()
            aid = attempt['attempt_id']
            prep_attempt.mark_started(self.session.id, aid)
            prep_attempt.record_progress(
                self.session.id, aid, progress_seq=1, current_index=1,
                completed=[self.pre.id])
        self.session.refresh_from_db()
        self.assertEqual(self.session.prep_state['progress_seq'], 1)

    def test_success_commits_vars_atomically_replacing_old(self):
        attempt = self._create()
        aid = attempt['attempt_id']
        prep_attempt.mark_started(self.session.id, aid)
        RecordSession.objects.filter(id=self.session.id).update(
            pre_chain_vars={'stale': 'old'})
        state = prep_attempt.accept_success(
            self.session.id, aid, fingerprint=self.fp,
            chain_vars={'welcome': '你好', 'blank': '  ', 'none': ''},
            secrets={})
        self.assertEqual(state['internal_phase'],
                         prep_attempt.PHASE_SUCCEEDED_PENDING_ARM)
        self.assertTrue(state['result_pending'])
        self.session.refresh_from_db()
        self.assertEqual(self.session.pre_chain_vars, {'welcome': '你好'})
        self.assertNotIn('stale', self.session.pre_chain_vars)

    def test_vars_rejected_fail_closed(self):
        attempt = self._create()
        aid = attempt['attempt_id']
        prep_attempt.mark_started(self.session.id, aid)
        RecordSession.objects.filter(id=self.session.id).update(
            pre_chain_vars={'stale': 'old'})
        cases = [
            # 未提供可信集合（None）→ 不提交
            dict(chain_vars={'a': 'b'}, secrets=None),
            # 值命中真实 secret
            dict(chain_vars={'a': SECRET_VALUE}, secrets={SECRET_KEY: SECRET_VALUE}),
            # 值内嵌 secret
            dict(chain_vars={'a': f'https://x/?token={SECRET_VALUE}'},
                 secrets={SECRET_KEY: SECRET_VALUE}),
            # 变量名命中 secret 键
            dict(chain_vars={SECRET_KEY: 'x'}, secrets={SECRET_KEY: SECRET_VALUE}),
            # 非字符串值
            dict(chain_vars={'a': {'cookies': []}}, secrets={}),
        ]
        for case in cases:
            with self.assertRaises(prep_attempt.PrepVariablesRejected):
                prep_attempt.accept_success(
                    self.session.id, aid, fingerprint=self.fp, **case)
            self.session.refresh_from_db()
            self.assertEqual(self.session.pre_chain_vars, {'stale': 'old'})
            self.assertEqual(self.session.prep_state['internal_phase'],
                             prep_attempt.PHASE_RUNNING)

    def test_success_rejected_after_deadline_or_cancel(self):
        expired = self._create(plan_fingerprint=self.fp,
                               deadline_at=timezone.now() - timedelta(seconds=1))
        self.assertIsNotNone(expired)
        self.assertIsNotNone(prep_attempt.mark_started(
            self.session.id, expired['attempt_id']))
        self.assertIsNone(prep_attempt.accept_success(
            self.session.id, expired['attempt_id'], fingerprint=self.fp,
            chain_vars={'a': 'b'}, secrets={}))
        self.session.refresh_from_db()
        self.assertEqual(self.session.pre_chain_vars, {})
        # 取消后成功回执失效
        prep_attempt.cancel_attempt(
            self.session.id, expired['attempt_id'], reason='cancelled')
        self.assertIsNone(prep_attempt.accept_success(
            self.session.id, expired['attempt_id'], fingerprint=self.fp,
            chain_vars={'a': 'b'}, secrets={}))

    def test_commit_service_only_current_accepted_attempt(self):
        attempt = self._create()
        aid = attempt['attempt_id']
        prep_attempt.mark_started(self.session.id, aid)
        self.assertFalse(prep_attempt.commit_pre_chain_vars(
            self.session.id, aid, chain_vars={'a': 'b'}, secrets={}))
        prep_attempt.accept_success(
            self.session.id, aid, fingerprint=self.fp, chain_vars={'a': 'b'},
            secrets={})
        self.assertTrue(prep_attempt.commit_pre_chain_vars(
            self.session.id, aid, chain_vars={'a': 'c'}, secrets={}))
        self.session.refresh_from_db()
        self.assertEqual(self.session.pre_chain_vars, {'a': 'c'})
        with self.assertRaises(prep_attempt.PrepVariablesRejected):
            prep_attempt.commit_pre_chain_vars(
                self.session.id, aid, chain_vars={'a': SECRET_VALUE},
                secrets={SECRET_KEY: SECRET_VALUE})

    def test_failure_enters_cleanup_pending_and_blocks_retry(self):
        attempt = self._create()
        aid = attempt['attempt_id']
        prep_attempt.mark_started(self.session.id, aid)
        state = prep_attempt.record_failure(
            self.session.id, attempt_id=aid,
            legacy={'current_index': 0, 'total': 1, 'completed': [],
                    'error': {'error': '元素定位失败'}},
            cancel_reason='failed')
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_CLEANUP_PENDING)
        self.assertIsNone(state['cleanup_state'])  # prep_failed 不等于释放
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')
        # 清理完成前重试冲突
        self.assertIsNone(prep_attempt.retry_attempt(
            self.session.id, plan_fingerprint=self.fp,
            deadline_at=timezone.now() + timedelta(seconds=120), total=1))
        # 清理完成（在线 cleaned）后允许新 attempt，旧变量/回执全部失效
        self.assertIsNotNone(prep_attempt.mark_cleanup(
            self.session.id, aid, prep_attempt.CLEANUP_CLEANED))
        new_attempt = prep_attempt.retry_attempt(
            self.session.id, plan_fingerprint=self.fp,
            deadline_at=timezone.now() + timedelta(seconds=120), total=1)
        self.assertIsNotNone(new_attempt)
        self.assertNotEqual(new_attempt['attempt_id'], aid)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')
        self.assertEqual(self.session.pre_chain_vars, {})
        self.assertEqual(self.session.prep_state['attempt_id'],
                         new_attempt['attempt_id'])
        for stale in (
                prep_attempt.mark_started(self.session.id, aid),
                prep_attempt.record_progress(
                    self.session.id, aid, progress_seq=1, current_index=1,
                    completed=[self.pre.id]),
                prep_attempt.accept_success(
                    self.session.id, aid, fingerprint=self.fp,
                    chain_vars={'a': 'b'}, secrets={}),
                prep_attempt.mark_cleanup(
                    self.session.id, aid, prep_attempt.CLEANUP_LOST)):
            self.assertIsNone(stale)
        self.session.refresh_from_db()
        self.assertEqual(self.session.prep_state['attempt_id'],
                         new_attempt['attempt_id'])

    def test_failure_with_cleanup_can_retry_immediately(self):
        """本地在线清理完成（cleaned）时失败收口直接 finished，用户可立即重试。"""
        attempt = self._create()
        aid = attempt['attempt_id']
        prep_attempt.mark_started(self.session.id, aid)
        state = prep_attempt.record_failure(
            self.session.id, attempt_id=aid, legacy={'total': 1},
            cancel_reason='failed', cleanup_state=prep_attempt.CLEANUP_CLEANED)
        self.assertEqual(state['cleanup_state'], prep_attempt.CLEANUP_CLEANED)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_FINISHED)
        new_attempt = prep_attempt.retry_attempt(
            self.session.id, plan_fingerprint=self.fp,
            deadline_at=timezone.now() + timedelta(seconds=120), total=1)
        self.assertIsNotNone(new_attempt)
        self.assertNotEqual(new_attempt['attempt_id'], aid)

    def test_retry_conflicts_while_cleanup_pending_even_if_second_caller(self):
        first = self._create()
        aid = first['attempt_id']
        prep_attempt.mark_started(self.session.id, aid)
        prep_attempt.record_failure(
            self.session.id, attempt_id=aid, legacy={'total': 1},
            cancel_reason='timeout')
        results = [prep_attempt.retry_attempt(
            self.session.id, plan_fingerprint=self.fp,
            deadline_at=timezone.now() + timedelta(seconds=120), total=1)
            for _ in range(2)]
        self.assertEqual(results, [None, None])

    def test_mark_recording_finishes_attempt_and_late_failure_ignored(self):
        attempt = self._create()
        aid = attempt['attempt_id']
        prep_attempt.mark_started(self.session.id, aid)
        prep_attempt.accept_success(
            self.session.id, aid, fingerprint=self.fp, chain_vars={}, secrets={})
        arming = prep_attempt.mark_arming(self.session.id, aid)
        self.assertEqual(arming['internal_phase'], prep_attempt.PHASE_ARMING)
        state = prep_attempt.mark_recording(self.session.id, aid)
        self.assertEqual(state['internal_phase'], prep_attempt.PHASE_FINISHED)
        self.assertFalse(state['result_pending'])
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'recording')
        # recording 后迟到的 prep 失败不得倒写
        self.assertIsNone(prep_attempt.record_failure(
            self.session.id, attempt_id=aid, legacy={'total': 1},
            cancel_reason='failed'))
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'recording')
        self.assertEqual(self.session.prep_state['internal_phase'],
                         prep_attempt.PHASE_FINISHED)

    def test_cleanup_ack_idempotent_and_conflicting_ack_rejected(self):
        attempt = self._create()
        aid = attempt['attempt_id']
        prep_attempt.mark_started(self.session.id, aid)
        prep_attempt.record_failure(
            self.session.id, attempt_id=aid, legacy={'total': 1},
            cancel_reason='cancelled')
        first = prep_attempt.mark_cleanup(
            self.session.id, aid, prep_attempt.CLEANUP_CLEANED)
        self.assertEqual(first['cleanup_state'], prep_attempt.CLEANUP_CLEANED)
        again = prep_attempt.mark_cleanup(
            self.session.id, aid, prep_attempt.CLEANUP_CLEANED)
        self.assertEqual(again['cleanup_state'], prep_attempt.CLEANUP_CLEANED)
        self.assertIsNone(prep_attempt.mark_cleanup(
            self.session.id, aid, prep_attempt.CLEANUP_LOST))


class PrepAgentConfigTest(TestCase):
    """2.5：build_session_config 只对带前置 Agent 会话下发 config.pre_chain。"""

    def setUp(self):
        self.user = User.objects.create_user(username='wp2_cfg', password='12345')
        self.project = Project.objects.create(name='WP2 配置', owner=self.user)
        self.pre, _ = _make_pre(
            self.project, self.user, secrets={SECRET_KEY: SECRET_VALUE})
        self.auth = AuthProfile.objects.create(
            project=self.project, host=HOST, name='登录态',
            storage_state={'cookies': [{'name': 'sid', 'value': AUTH_COOKIE}]},
            last_refreshed_at=timezone.now())
        self.agent = Agent.objects.create(
            project=self.project, user=self.user, name='A1', status='online',
            token_hash=agent_service.hash_secret('tok-1'),
            token_expires_at=timezone.now() + timedelta(days=90))
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host=HOST, status='preparing',
            pre_cases=[self.pre.id], agent=self.agent,
            auth_profile=self.auth, created_by=self.user)

    def test_config_without_pre_cases_unchanged(self):
        plain = RecordSession.objects.create(
            project=self.project, name='无前置', host=HOST, status='recording',
            agent=self.agent, created_by=self.user)
        config = agent_service.build_session_config(plain)
        self.assertNotIn('pre_chain', config)
        self.assertEqual(set(config), {
            'host', 'viewport', 'ignore_https_errors', 'auth_storage_state'})

    def test_anonymous_session_never_builds_auth_storage_state(self):
        self.auth.is_default = True
        self.auth.save(update_fields=['is_default'])
        self.session.auth_mode = 'anonymous'
        self.session.pre_cases = []
        config = agent_service.build_session_config(self.session)
        self.assertIsNone(config['auth_storage_state'])

    def test_config_requires_active_attempt(self):
        with self.assertRaises(agent_service.PrepAttemptConflict):
            agent_service.build_session_config(self.session)

    def test_config_payload_contains_plan_identity(self):
        payload = agent_service.ensure_agent_attempt(self.session)
        self.assertEqual(set(payload), {
            'attempt_id', 'plan_fingerprint', 'deadline_at', 'entries',
            'host', 'viewport', 'ignore_https_errors', 'estimated_ms',
            'timeout_seconds', 'storage_state', 'secrets'})
        self.assertEqual(payload['storage_state'],
                         {'cookies': [{'name': 'sid', 'value': AUTH_COOKIE}]})
        self.assertEqual(payload['secrets'], {SECRET_KEY: SECRET_VALUE})
        self.assertTrue(payload['entries'][0]['steps'][0]['action'])
        json.dumps(payload)
        config = agent_service.build_session_config(self.session)
        self.assertEqual(config['pre_chain']['attempt_id'], payload['attempt_id'])
        self.assertEqual(config['pre_chain']['plan_fingerprint'],
                         payload['plan_fingerprint'])
        self.session.refresh_from_db()
        self.assertEqual(self.session.prep_state['attempt_id'],
                         payload['attempt_id'])
        self.assertEqual(self.session.prep_state['execution'],
                         prep_attempt.EXECUTION_AGENT)

    def test_config_rejects_plan_changed_after_attempt_created(self):
        agent_service.ensure_agent_attempt(self.session)
        step = RecordStep.objects.get(session=self.pre.source_sessions.first())
        step.value = '#logon'
        step.save(update_fields=['value'])
        with self.assertRaises(agent_service.PrepAttemptConflict):
            agent_service.build_session_config(self.session)


class PrepSecretsIsolationTest(TestCase):
    """2.3／2.5 安全负向：DB／Redis／日志无 secrets、storage_state 与完整计划。"""

    def setUp(self):
        self.user = User.objects.create_user(username='wp2_sec', password='12345')
        self.project = Project.objects.create(name='WP2 安全', owner=self.user)
        self.pre, _ = _make_pre(
            self.project, self.user, secrets={SECRET_KEY: SECRET_VALUE})
        self.auth = AuthProfile.objects.create(
            project=self.project, host=HOST, name='登录态',
            storage_state={'cookies': [{'name': 'sid', 'value': AUTH_COOKIE}]},
            last_refreshed_at=timezone.now())
        self.agent = Agent.objects.create(
            project=self.project, user=self.user, name='A2', status='online',
            token_hash=agent_service.hash_secret('tok-2'),
            token_expires_at=timezone.now() + timedelta(days=90))
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host=HOST, status='preparing',
            pre_cases=[self.pre.id], agent=self.agent,
            auth_profile=self.auth, created_by=self.user)
        self.redis = fakeredis.FakeStrictRedis(
            server=fakeredis.FakeServer(), decode_responses=True)
        self._patches = [
            patch.object(redis_runtime, 'get_client', return_value=self.redis),
            patch.object(redis_runtime, 'is_available', return_value=True),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()

    def test_agent_dispatch_keeps_secrets_out_of_db_redis_logs(self):
        captured = {}

        def fake_send(agent_id, message_type, payload):
            captured['agent_id'] = agent_id
            captured['type'] = message_type
            captured['payload'] = payload
            return 77

        with patch('apps.ui_auto.services.agent_channel.send_command',
                   side_effect=fake_send), \
                self.assertLogs('apps.ui_auto', level='INFO') as logs:
            result = agent_service.start_agent_session(self.agent, self.session)
        self.assertEqual(result['request_seq'], 77)
        self.assertEqual(captured['type'], 'start_session')
        pre_chain = captured['payload']['config']['pre_chain']
        # 合法下行通道仍携带本次 secrets（Agent 内存使用）
        self.assertEqual(pre_chain['secrets'], {SECRET_KEY: SECRET_VALUE})
        self.assertEqual(pre_chain['storage_state'],
                         {'cookies': [{'name': 'sid', 'value': AUTH_COOKIE}]})
        # DB 只存非敏感 attempt 元数据
        self.session.refresh_from_db()
        db_dump = json.dumps(self.session.prep_state, ensure_ascii=False)
        self.assertNotIn(SECRET_VALUE, db_dump)
        self.assertNotIn(AUTH_COOKIE, db_dump)
        self.assertNotIn('#login', db_dump)
        self.assertNotIn('entries', self.session.prep_state)
        self.assertEqual(self.session.pre_chain_vars, {})
        # Redis 只有活跃映射/序号，不含秘密或完整计划
        redis_dump = _redis_dump(self.redis)
        self.assertNotIn(SECRET_VALUE, redis_dump)
        self.assertNotIn(AUTH_COOKIE, redis_dump)
        self.assertNotIn('#login', redis_dump)
        # 日志不含秘密
        joined = '\n'.join(logs.output)
        self.assertNotIn(SECRET_VALUE, joined)
        self.assertNotIn(AUTH_COOKIE, joined)


class PrepRecoveryScanTest(TestCase):
    """2.7：重启恢复区分本地／Agent、截止等待、进程丢失 lost 释放、不永久等 ack。"""

    def setUp(self):
        self.user = User.objects.create_user(username='wp2_scan', password='12345')
        self.project = Project.objects.create(name='WP2 扫描', owner=self.user)
        self.pre, _ = _make_pre(self.project, self.user)
        self.agent = Agent.objects.create(
            project=self.project, user=self.user, name='A3', status='offline',
            token_hash=agent_service.hash_secret('tok-3'),
            token_expires_at=timezone.now() + timedelta(days=90))
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host=HOST, status='preparing',
            pre_cases=[self.pre.id], agent=self.agent, created_by=self.user)
        self.redis = fakeredis.FakeStrictRedis(
            server=fakeredis.FakeServer(), decode_responses=True)
        self._patches = [
            patch.object(redis_runtime, 'get_client', return_value=self.redis),
            patch.object(redis_runtime, 'is_available', return_value=True),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()

    def _create_attempt(self, session, execution, deadline_delta=120):
        from apps.ui_auto.services.recorder_service import RecordSessionService
        plan = RecordSessionService().build_pre_chain_plan(session)
        state = prep_attempt.create_attempt(
            session.id,
            plan_fingerprint=prep_attempt.plan_fingerprint(plan),
            deadline_at=timezone.now() + timedelta(seconds=deadline_delta),
            total=len(plan['entries']), estimated_ms=plan['estimated_ms'],
            execution=execution,
            agent_id=session.agent_id)
        self.assertIsNotNone(state)
        return state

    def test_recover_on_startup_keeps_agent_preparing_and_stops_local(self):
        from apps.ui_auto.services import agent_channel
        self._create_attempt(self.session, prep_attempt.EXECUTION_AGENT)
        agent_channel.acquire_session_map(self.agent.id, self.session.id)
        local = RecordSession.objects.create(
            project=self.project, name='本地', host=HOST, status='preparing',
            pre_cases=[self.pre.id], created_by=self.user)
        self._create_attempt(local, prep_attempt.EXECUTION_LOCAL)

        with patch.object(ExecutionQueue, '_recover_queued_tasks'), \
                patch.object(ExecutionQueue, '_recover_processing_tasks'):
            ExecutionQueue().recover_on_startup()

        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')
        self.assertEqual(self.session.prep_state['internal_phase'],
                         prep_attempt.PHASE_DISPATCHED)
        self.assertEqual(self.redis.get(f'agent:{self.agent.id}:session'),
                         str(self.session.id))
        local.refresh_from_db()
        self.assertEqual(local.status, 'prep_failed')
        # 平台重启后本地现场不可恢复：恢复动作标记 lost（不再伪造 cleaned）
        self.assertEqual(local.prep_state['cleanup_state'],
                         prep_attempt.CLEANUP_LOST)
        self.assertEqual(local.prep_state['internal_phase'],
                         prep_attempt.PHASE_FINISHED)
        # 现场已明确不可恢复 → 允许用户显式重试（不必等一个不存在的清理回执）
        self.assertTrue(prep_attempt.attempt_released(local.prep_state))

    def test_offline_before_deadline_waits_for_reconnect(self):
        attempt = self._create_attempt(self.session, prep_attempt.EXECUTION_AGENT)
        from apps.ui_auto.services import agent_channel
        agent_channel.acquire_session_map(self.agent.id, self.session.id)
        closed = agent_service.scan_prep_attempts()
        self.assertEqual(closed, [])
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')
        self.assertEqual(self.session.prep_state['attempt_id'],
                         attempt['attempt_id'])
        self.assertEqual(self.redis.get(f'agent:{self.agent.id}:session'),
                         str(self.session.id))

    def test_offline_agent_scan_does_not_stop_preparing(self):
        self._create_attempt(self.session, prep_attempt.EXECUTION_AGENT)
        stale = timezone.now() - timedelta(
            seconds=int(settings.AGENT_OFFLINE_AFTER) + 30)
        Agent.objects.filter(pk=self.agent.pk).update(
            status='busy', last_heartbeat_at=stale)
        self.agent.refresh_from_db()
        agent_service.scan_offline_agents()
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')
        self.assertEqual(self.session.agent_id, self.agent.id)

    def test_lost_after_deadline_marks_cleanup_lost_and_releases(self):
        from apps.ui_auto.services import agent_channel
        attempt = self._create_attempt(
            self.session, prep_attempt.EXECUTION_AGENT, deadline_delta=-1)
        agent_channel.acquire_session_map(self.agent.id, self.session.id)
        agent_channel.mark_dispatch_pending(self.session.id)
        closed = agent_service.scan_prep_attempts()
        self.assertIn(self.session.id, closed)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')
        self.assertEqual(self.session.prep_state['cleanup_state'],
                         prep_attempt.CLEANUP_LOST)
        self.assertEqual(self.session.prep_state['internal_phase'],
                         prep_attempt.PHASE_FINISHED)
        self.assertEqual(self.session.prep_state['cancel_reason'], 'timeout')
        self.assertEqual(self.session.prep_state['attempt_id'],
                         attempt['attempt_id'])
        self.assertIsNone(self.redis.get(f'agent:{self.agent.id}:session'))
        self.assertIsNone(self.redis.get(f'session:{self.session.id}'))
        self.assertIsNone(self.redis.get(f'dispatch:{self.session.id}'))
        # 不再等待一个不存在进程的 prep_ack
        self.assertEqual(agent_service.scan_prep_attempts(), [])

    def test_online_after_deadline_cleans_then_marks_lost_after_grace(self):
        from apps.ui_auto.services import agent_channel
        Agent.objects.filter(pk=self.agent.pk).update(status='online')
        self.agent.refresh_from_db()
        self._create_attempt(
            self.session, prep_attempt.EXECUTION_AGENT, deadline_delta=-1)
        agent_channel.acquire_session_map(self.agent.id, self.session.id)
        agent_service.scan_prep_attempts()
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'prep_failed')
        self.assertEqual(self.session.prep_state['internal_phase'],
                         prep_attempt.PHASE_CLEANUP_PENDING)
        self.assertIsNone(self.session.prep_state['cleanup_state'])
        # 在线等待 cleaned 回执期间保留占用
        self.assertEqual(self.redis.get(f'agent:{self.agent.id}:session'),
                         str(self.session.id))
        later = timezone.now() + timedelta(seconds=3600)
        agent_service.scan_prep_attempts(now=later)
        self.session.refresh_from_db()
        self.assertEqual(self.session.prep_state['cleanup_state'],
                         prep_attempt.CLEANUP_LOST)
        self.assertIsNone(self.redis.get(f'agent:{self.agent.id}:session'))

    def test_retry_requires_cleanup_and_free_occupancy(self):
        """显式重试数据服务：清理未完成或 Agent 仍被占用 → 冲突；都释放后新 attempt。"""
        from apps.ui_auto.services import agent_channel
        payload = agent_service.ensure_agent_attempt(self.session)
        aid = payload['attempt_id']
        prep_attempt.mark_started(self.session.id, aid)
        prep_attempt.record_failure(
            self.session.id, attempt_id=aid, legacy={'total': 1},
            cancel_reason='failed')
        with self.assertRaises(agent_service.PrepAttemptConflict):
            agent_service.retry_prep_attempt(self.session)
        prep_attempt.mark_cleanup(
            self.session.id, aid, prep_attempt.CLEANUP_CLEANED)
        # 清理完成但仍持有映射 → 冲突
        agent_channel.acquire_session_map(self.agent.id, self.session.id)
        with self.assertRaises(agent_service.PrepAttemptConflict):
            agent_service.retry_prep_attempt(self.session)
        # Agent 被其它会话占用 → 冲突
        agent_channel.release_session_map(self.agent.id, self.session.id)
        agent_channel.acquire_session_map(self.agent.id, 987654)
        with self.assertRaises(agent_service.PrepAttemptConflict):
            agent_service.retry_prep_attempt(self.session)
        agent_channel.release_session_map(self.agent.id, 987654)
        new_payload = agent_service.retry_prep_attempt(self.session)
        self.assertNotEqual(new_payload['attempt_id'], aid)
        self.assertEqual(new_payload['attempt_id'],
                         self.session.prep_state['attempt_id'])
        self.assertEqual(self.session.prep_state['internal_phase'],
                         prep_attempt.PHASE_DISPATCHED)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'preparing')
        self.assertEqual(self.session.pre_chain_vars, {})

    def test_stuck_dispatch_does_not_kill_arming_attempt(self):
        """arm／注入阶段由 attempt 截止时间收口，不用 30s 无 ready 看门狗误杀。"""
        attempt = self._create_attempt(
            self.session, prep_attempt.EXECUTION_AGENT)
        aid = attempt['attempt_id']
        prep_attempt.mark_started(self.session.id, aid)
        plan = RecordSessionService().build_pre_chain_plan(self.session)
        prep_attempt.accept_success(
            self.session.id, aid, fingerprint=prep_attempt.plan_fingerprint(plan),
            chain_vars={}, secrets={})
        prep_attempt.mark_arming(self.session.id, aid)
        self.redis.set(f'dispatch:{self.session.id}',
                       str(int(time.time()) - 3600))
        RecordSession.objects.filter(id=self.session.id).update(
            status='recording')
        self.assertEqual(agent_service.scan_stuck_dispatches(), [])
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'recording')


class PrepLocalWorkerAttemptTest(TransactionTestCase):
    """2.3：本地 worker 前置链走同一 attempt 事实源（不读改写裸竞争）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='wp2_worker', password='12345')
        self.project = Project.objects.create(name='WP2 worker', owner=self.user)
        self.pre, _ = _make_pre(self.project, self.user)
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

    def test_local_success_finishes_attempt_with_committed_vars(self):
        mock_pw = MagicMock()
        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_page.url = f'{PRE_HOST}/login'
        mock_pw.return_value.start.return_value = mock_pw
        mock_pw.chromium.launch.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page
        locator = MagicMock()
        armed, release = threading.Event(), threading.Event()
        original = prep_attempt.mark_recording

        def finish(*args):
            armed.set()
            if not release.wait(timeout=15):
                raise RuntimeError('等待测试放行超时')
            return original(*args)

        with patch('apps.ui_auto.services.recorder_service.sync_playwright',
                   mock_pw), \
                patch('client_runtime.public.tools.find_element',
                      return_value=locator), \
                patch.object(prep_attempt, 'mark_recording', side_effect=finish), \
                patch.object(RecordSessionService, '_kill_stale_processes'):
            self.assertTrue(self.service.start_session(self.session.id))
            worker = self.service.get_browser(self.session.id)['thread']
            try:
                self.assertTrue(armed.wait(timeout=15))
                self.session.refresh_from_db()
                self.assertEqual((self.session.status, self.session.prep_state['internal_phase']),
                                 ('preparing', prep_attempt.PHASE_ARMING))
                release.set()
                self.assertEqual(self._wait_status(('recording', 'prep_failed')), 'recording')
                self.session.refresh_from_db()
                self.assertEqual(self.session.prep_state['internal_phase'], prep_attempt.PHASE_FINISHED)
                self.assertFalse(self.session.prep_state['result_pending'])
                self.assertEqual(self.session.prep_state['completed'], [self.pre.id])
                self.assertEqual(self.session.prep_state['progress_seq'], 2)
                self.assertIsNone(self.session.prep_state['cleanup_state'])
            finally:
                release.set()
                self.service.stop_session(self.session.id)
                worker.join(timeout=5)

    def test_stop_during_injection_cannot_reopen_the_session(self):
        entered, release = threading.Event(), threading.Event()
        original = RecordSessionService._arm_recorder

        def arm_after_stop(*args):
            entered.set()
            if not release.wait(timeout=15):
                raise RuntimeError('等待停止操作超时')
            return original(*args)
        with patch('apps.ui_auto.services.recorder_service.sync_playwright') as playwright, \
                patch('client_runtime.public.tools.find_element'), \
                patch.object(RecordSessionService, '_kill_stale_processes'), \
                patch.object(RecordSessionService, '_arm_recorder', arm_after_stop), \
                patch.object(RecordSessionService, '_pump_loop') as pump:
            browser = playwright.return_value.start.return_value.chromium.launch.return_value
            page = browser.new_context.return_value.new_page.return_value
            page.url = f'{PRE_HOST}/login'
            self.assertTrue(self.service.start_session(self.session.id))
            worker = self.service.get_browser(self.session.id)['thread']
            try:
                self.assertTrue(entered.wait(timeout=15))
                RecordSession.objects.filter(pk=self.session.pk).update(status='stopped')
            finally:
                release.set()
                worker.join(timeout=15)
            self.assertFalse(worker.is_alive())
            pump.assert_not_called()
            self.session.refresh_from_db()
            self.assertEqual(self.session.status, 'stopped')

    def test_local_failure_does_not_commit_partial_vars(self):
        """失败前已生成的链变量不提交（未提交变量零落点）。"""
        first_pre, _ = _make_pre(
            self.project, self.user, name='前置一',
            steps=[{'action': 'input', 'method': 'css selector',
                    'value': '#user', 'input_value': '{{chain.user}}'}])
        second_pre, _ = _make_pre(
            self.project, self.user, name='前置二',
            steps=[{'action': 'click', 'method': 'css selector',
                    'value': '#boom'}])
        session = RecordSession.objects.create(
            project=self.project, name='失败录制', host=HOST, status='preparing',
            pre_cases=[first_pre.id, second_pre.id], created_by=self.user)
        mock_pw = MagicMock()
        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_page.url = f'{PRE_HOST}/login'
        mock_page.screenshot.return_value = b'failshot'
        mock_pw.return_value.start.return_value = mock_pw
        mock_pw.chromium.launch.return_value = mock_browser
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page
        locator = MagicMock()
        with patch('apps.ui_auto.services.recorder_service.sync_playwright',
                   mock_pw), \
                patch('client_runtime.public.tools.find_element',
                      side_effect=[locator, RuntimeError('元素定位失败')]), \
                patch.object(RecordSessionService, '_kill_stale_processes'):
            self.assertTrue(self.service.start_session(session.id))
            deadline = time.time() + 20
            status = None
            while time.time() < deadline:
                status = (RecordSession.objects.filter(id=session.id)
                          .values_list('status', flat=True).first())
                if status == 'prep_failed':
                    break
                time.sleep(0.1)
            self.assertEqual(status, 'prep_failed')
            session.refresh_from_db()
            self.assertEqual(session.pre_chain_vars, {})
            self.assertEqual(session.prep_state['internal_phase'],
                             prep_attempt.PHASE_FINISHED)
            self.assertEqual(session.prep_state['cleanup_state'],
                             prep_attempt.CLEANUP_CLEANED)
            self.assertIn('元素定位失败', session.prep_state['error']['error'])
