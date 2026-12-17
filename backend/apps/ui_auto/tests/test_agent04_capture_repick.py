"""Issue #100：远程人工会话（捕获 + repick 迁 Agent 通道）测试。

覆盖：
- 捕获 Agent 通路（service 级）：下发 config(kind=capture)/ready 转 waiting_login/
  complete 直写落库收口/取消/服务端单时钟超时/1MB 体积护栏/会话中断 failed/离线扫描收口/
  日志红线（storage_state 值不落日志）。
- 捕获端点：携 agent 成功消息、Agent 离线 409 引导（不静默回退）、未知 Agent 400、
  忙 409、通道不可用 503。
- repick Agent 通路（service + 端点）：scope=step/element 下发语义、pick_result 写入、
  confirm 双落点复用（已绑改库 + repick 审计）、取消/超时/中断/离线/下发即失败。
- Consumer 分流：session_ready/pick_result/capture_result/session_closed 路由到
  repick/capture 钩子；陌生负数会话不串扰。
- P1 跨进程回归（CrossProcessClaimTest）：web/asgi 两个 service 实例共享同一
  FakeServer（内存登记表互不可见），asgi 实例仅凭 Redis 状态标记完成认领/直写落库/
  picked 暂存——原缺陷（asgi 无登记 → ready 无人认领 → 45s 502）的复现场景。

隔离口径：Agent 通道边界（agent_service 下发/收口方法）mock，Redis 运行态走
fakeredis.FakeServer（patch get_client/is_available，结束 reset_for_tests），
不连真实 Redis/Channel layer、不起真实浏览器；捕获管理线程跨线程写库用
TransactionTestCase，repick watcher 不写库用 TestCase；Project 信号预建目录重定向
临时 CLIENT_ROOT。所有启动的管理/看守线程在用例收尾 join。
"""
import asyncio
import itertools
import json
import shutil
import tempfile
import threading
import time
from datetime import timedelta
from unittest.mock import patch

import fakeredis
from django.contrib.auth.models import User
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto import auth_views, repick_views
from apps.ui_auto.consumers import AgentConsumer
from apps.ui_auto.models import (
    Agent, AuthProfile, Element, ElementChangeLog, RecordSession, RecordStep,
    TestCase as UiTestCase,
)
from apps.ui_auto.services import agent_channel, agent_service, redis_runtime
from apps.ui_auto.services.auth_service import AuthCaptureService
from apps.ui_auto.services.repick_service import RepickService

HOST = 'http://x.com'
PICKED_PAYLOAD = {
    'method': 'css selector', 'value': '#new-btn', 'elem_index': 2,
    'locators': [{'method': 'xpath', 'value': '//button[1]'}],
    'tag_html': '<button id="new-btn">保存</button>', 'text': '保存',
    'frame_chain': [{'selector': '#frame-a', 'url': ''}],
    'page_url': 'http://x.com/form',
}

# 项目创建信号会预建 clients/client_<id>/，重定向临时目录避免污染仓库运行目录
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_agent04_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


def make_fixtures(tc):
    tc.user = User.objects.create_user(username='agent04_user', password='12345')
    tc.project = Project.objects.create(name='P100', owner=tc.user, environments=[HOST])
    tc.session = RecordSession.objects.create(
        project=tc.project, name='S', host=f'{HOST}/login', status='stopped',
        created_by=tc.user)
    tc.agent = Agent.objects.create(
        project=tc.project, user=tc.user, name='Agent-100', status='online',
        last_heartbeat_at=timezone.now(), token_hash='hash-100',
        token_expires_at=timezone.now() + timedelta(days=90))


def _wait_status(svc_get, item_id, expected, timeout=10):
    """轮询内存状态机直到目标状态（管理/看守线程异步收口）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        entry = svc_get(item_id)
        if entry is not None and entry['state']['status'] == expected:
            return entry
        time.sleep(0.2)
    return svc_get(item_id)


def _fire_later(fn, args, delay=0.3):
    """延迟触发上行钩子（模拟 asgi 侧异步回传，避免与下行登记在途字段赛跑）。"""
    timer = threading.Timer(delay, fn, args=args)
    timer.daemon = True
    timer.start()
    return timer


class _AgentChannelMockMixin:
    """Agent 通道边界 mock（不下发真实 WS）+ Redis 运行态 fakeredis（状态标记真实读写）。"""

    def _start_channel_mocks(self):
        self.redis_server = fakeredis.FakeServer()
        self.redis_client = fakeredis.FakeStrictRedis(server=self.redis_server)
        patches = [
            patch.object(redis_runtime, 'get_client', return_value=self.redis_client),
            patch.object(redis_runtime, 'is_available', return_value=True),
            patch.object(agent_service, 'send_capture_command', return_value=1),
            patch.object(agent_service, 'finish_pick_session'),
            patch.object(agent_channel, 'clear_dispatch_pending'),
            patch.object(agent_channel, 'release_session_map'),
            patch.object(agent_channel, 'broadcast', return_value=True),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(redis_runtime.reset_for_tests)
        self.mock_send_capture = agent_service.send_capture_command
        self.mock_finish_pick = agent_service.finish_pick_session

    def _join_threads(self, *services):
        """用例收尾：所有管理/看守线程 join，不越过 patch 生命周期。"""
        for svc in services:
            entries = list(getattr(svc, '_captures', {}).values()) + \
                list(getattr(svc, '_pickings', {}).values())
            for entry in entries:
                thread = entry.get('thread')
                if thread is not None:
                    thread.join(timeout=5)
                    self.assertFalse(thread.is_alive(), f'线程未退出: {thread.name}')


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class AgentCaptureLifecycleTest(_AgentChannelMockMixin, TransactionTestCase):
    """捕获 Agent 通路：管理线程跨线程写库（_upsert_profile），TransactionTestCase 防锁表。"""

    def setUp(self):
        make_fixtures(self)
        self.svc = AuthCaptureService()
        self._start_channel_mocks()
        # start_capture_session side_effect：下发即就绪（模拟 Agent 导航成功回 session_ready）
        self.sent_configs = []

        def _start(agent, session_id, config):
            self.sent_configs.append((session_id, dict(config)))
            self.svc.on_session_ready(agent, session_id)

        p = patch.object(agent_service, 'start_capture_session', side_effect=_start)
        p.start()
        self.addCleanup(p.stop)

    def _start(self, name='admin'):
        return self.svc.start_capture(self.project, HOST, name, agent=self.agent)

    def _session_id(self, capture_id):
        return AuthCaptureService.capture_session_id(capture_id)

    def test_happy_path_complete_upsert(self):
        storage_state = {'cookies': [{'name': 'sid', 'value': 'v1'}], 'origins': []}

        def _send(agent, session_id, action):
            if action == 'complete':
                _fire_later(self.svc.on_capture_result, (agent, session_id, {
                    'ok': True, 'storage_state': storage_state, 'request_seq': 1}))
            return 1

        self.mock_send_capture.side_effect = _send
        cid = self._start()
        session_id = self._session_id(cid)
        # 下发配置：kind=capture + host + 项目级 HTTPS 放行
        self.assertEqual(self.sent_configs[0][0], session_id)
        self.assertEqual(self.sent_configs[0][1]['kind'], 'capture')
        self.assertEqual(self.sent_configs[0][1]['host'], HOST)
        self.assertEqual(self.svc.get_capture(cid)['state']['status'], 'waiting_login')
        # P1：就绪以 Redis 状态标记为准（asgi 侧翻转）
        self.assertEqual(agent_channel.read_capture_state(cid)['status'], 'waiting_login')

        profile = self.svc.complete_capture(cid)
        self.assertEqual(self.svc.get_capture(cid)['state']['status'], 'completed')
        self.assertTrue(AuthProfile.objects.filter(id=profile.id).exists())
        self.assertEqual(profile.storage_state['cookies'][0]['name'], 'sid')
        marker = agent_channel.read_capture_state(cid)
        self.assertEqual(marker['status'], 'completed')
        self.assertEqual(marker['result_profile_id'], profile.id)
        # 红线：storage_state 零暂存——标记自始至终不含凭证字段
        self.assertNotIn('storage_state', marker)
        self.mock_finish_pick.assert_called_with(self.agent, session_id)  # 收口复用
        self._join_threads(self.svc)

    def test_oversize_guard_rejects_without_db_write(self):
        big = 'A' * (1024 * 1024)  # 序列化后必然 >1MB
        storage_state = {'cookies': [{'name': 'sid', 'value': big}], 'origins': []}

        def _send(agent, session_id, action):
            if action == 'complete':
                _fire_later(self.svc.on_capture_result, (agent, session_id, {
                    'ok': True, 'storage_state': storage_state, 'request_seq': 1}))
            return 1

        self.mock_send_capture.side_effect = _send
        cid = self._start()
        with self.assertRaises(RuntimeError) as ctx:
            self.svc.complete_capture(cid)
        self.assertIn('异常过大', str(ctx.exception))
        self.assertEqual(self.svc.get_capture(cid)['state']['status'], 'failed')
        self.assertFalse(AuthProfile.objects.filter(name='admin').exists())  # 护栏拒入库
        marker = agent_channel.read_capture_state(cid)
        self.assertEqual(marker['status'], 'failed')
        self.assertIn('异常过大', marker['error'])
        self._join_threads(self.svc)

    @patch('apps.ui_auto.services.auth_service.CAPTURE_WAIT_SECONDS', 1)
    def test_timeout_sends_cancel_and_marks_timeout(self):
        cid = self._start()
        entry = _wait_status(self.svc.get_capture, cid, 'timeout')
        self.assertIsNotNone(entry)
        self.assertEqual(entry['state']['status'], 'timeout')
        cancel_calls = [c for c in self.mock_send_capture.call_args_list
                        if c[0][2] == 'cancel']
        self.assertTrue(cancel_calls)  # 超时收口前尽力下发 cancel
        self.assertEqual(agent_channel.read_capture_state(cid)['status'], 'timeout')
        self.mock_finish_pick.assert_called_with(self.agent, self._session_id(cid))
        self._join_threads(self.svc)

    def test_session_closed_midway_marks_failed(self):
        cid = self._start()
        session_id = self._session_id(cid)
        handled = self.svc.on_session_closed(self.agent, session_id, 'user_closed')
        self.assertTrue(handled)
        state = self.svc.get_capture(cid)['state']
        self.assertEqual(state['status'], 'failed')
        self.assertIn('已断开', state['error'])
        marker = agent_channel.read_capture_state(cid)
        self.assertEqual(marker['status'], 'failed')
        with self.assertRaises(RuntimeError):
            self.svc.complete_capture(cid)  # 终态后不可导出
        self._join_threads(self.svc)

    def test_agent_offline_sweep_fails_active_capture(self):
        cid = self._start()
        closed = self.svc.on_agent_offline(self.agent)
        self.assertEqual(closed, 1)
        state = self.svc.get_capture(cid)['state']
        self.assertEqual(state['status'], 'failed')
        self.assertIn('Agent 离线', state['error'])
        self.assertEqual(agent_channel.read_capture_state(cid)['status'], 'failed')
        self.assertEqual(self.svc.on_agent_offline(self.agent), 0)  # 幂等
        self._join_threads(self.svc)

    def test_cancel_releases_agent_session(self):
        cid = self._start()
        self.assertTrue(self.svc.cancel_capture(cid))
        self.assertEqual(self.svc.get_capture(cid)['state']['status'], 'cancelled')
        cancel_calls = [c for c in self.mock_send_capture.call_args_list
                        if c[0][2] == 'cancel']
        self.assertTrue(cancel_calls)
        self.assertEqual(agent_channel.read_capture_state(cid)['status'], 'cancelled')
        self.mock_finish_pick.assert_called_with(self.agent, self._session_id(cid))
        self._join_threads(self.svc)

    def test_storage_state_never_logged(self):
        marker_text = 'SECRET-COOKIE-MARKER-100'
        storage_state = {'cookies': [{'name': 'sid', 'value': marker_text}], 'origins': []}

        def _send(agent, session_id, action):
            if action == 'complete':
                _fire_later(self.svc.on_capture_result, (agent, session_id, {
                    'ok': True, 'storage_state': storage_state, 'request_seq': 1}))
            return 1

        self.mock_send_capture.side_effect = _send
        with self.assertLogs('apps.ui_auto.services.auth_service', level='DEBUG') as logs:
            cid = self._start()
            self.svc.complete_capture(cid)
        text = '\n'.join(logs.output)
        self.assertNotIn(marker_text, text)  # 红线：值不落日志
        self.assertNotIn('storage_state', text)  # 字段名也不落日志
        self._join_threads(self.svc)

    def _other_agent(self):
        return Agent.objects.create(
            project=self.project, user=self.user, name='Agent-100B', status='online',
            last_heartbeat_at=timezone.now(), token_hash='hash-100b',
            token_expires_at=timezone.now() + timedelta(days=90))

    def test_capture_result_from_wrong_agent_discarded(self):
        cid = self._start()
        session_id = self._session_id(cid)
        agent_channel.update_capture_state(cid, completing=True, complete_seq=1)
        handled = self.svc.on_capture_result(self._other_agent(), session_id, {
            'ok': True, 'storage_state': {'cookies': []}, 'request_seq': 1})
        self.assertTrue(handled)  # 认领但丢弃：非归属 Agent 不翻转不写库
        self.assertEqual(agent_channel.read_capture_state(cid)['status'], 'waiting_login')
        self.assertFalse(AuthProfile.objects.filter(name='admin').exists())
        self.svc.cancel_capture(cid)
        self._join_threads(self.svc)

    def test_capture_result_before_complete_discarded(self):
        cid = self._start()
        session_id = self._session_id(cid)
        handled = self.svc.on_capture_result(self.agent, session_id, {
            'ok': True, 'storage_state': {'cookies': []}, 'request_seq': 1})
        self.assertTrue(handled)
        # complete 未下发（标记 completing=False），提前到达即弃
        self.assertEqual(agent_channel.read_capture_state(cid)['status'], 'waiting_login')
        self.assertFalse(AuthProfile.objects.filter(name='admin').exists())
        self.svc.cancel_capture(cid)
        self._join_threads(self.svc)

    def test_capture_result_seq_mismatch_discarded(self):
        cid = self._start()
        session_id = self._session_id(cid)
        agent_channel.update_capture_state(cid, completing=True, complete_seq=7)
        handled = self.svc.on_capture_result(self.agent, session_id, {
            'ok': True, 'storage_state': {'cookies': []}, 'request_seq': 1})
        self.assertTrue(handled)
        # 非本次下行的结果不翻转不写库
        self.assertEqual(agent_channel.read_capture_state(cid)['status'], 'waiting_login')
        self.assertFalse(AuthProfile.objects.filter(name='admin').exists())
        handled = self.svc.on_capture_result(self.agent, session_id, {
            'ok': True, 'storage_state': {'cookies': [{'name': 'sid', 'value': 'v'}]},
            'request_seq': 7})
        self.assertTrue(handled)
        marker = agent_channel.read_capture_state(cid)
        self.assertEqual(marker['status'], 'completed')  # seq 匹配才落库翻转
        self.assertTrue(AuthProfile.objects.filter(id=marker['result_profile_id']).exists())
        self._join_threads(self.svc)

    def test_late_result_after_terminal_not_written(self):
        cid = self._start()
        session_id = self._session_id(cid)
        self.svc.cancel_capture(cid)
        self.assertEqual(agent_channel.read_capture_state(cid)['status'], 'cancelled')
        handled = self.svc.on_capture_result(self.agent, session_id, {
            'ok': True, 'storage_state': {'cookies': [{'name': 'sid', 'value': 'v'}]},
            'request_seq': 1})
        self.assertTrue(handled)
        # 红线：终态后迟到结果不翻转不写库
        self.assertEqual(agent_channel.read_capture_state(cid)['status'], 'cancelled')
        self.assertFalse(AuthProfile.objects.filter(name='admin').exists())
        self._join_threads(self.svc)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class AgentCaptureEndpointTest(_AgentChannelMockMixin, TestCase):
    """捕获端点：Agent 参数校验与错误映射（成功/离线/未知/忙/通道）。"""

    def setUp(self):
        make_fixtures(self)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self._start_channel_mocks()
        self._orig_auth_service = auth_views.auth_service
        auth_views.auth_service = AuthCaptureService()
        self.addCleanup(self._restore_singleton)

    def _restore_singleton(self):
        # 还原原单例对象：其他测试模块可能在导入期按名绑定了它（test_auth03）
        auth_views.auth_service = self._orig_auth_service

    def _url(self):
        return f'/api/v1/ui/projects/{self.project.id}/auth-profiles/captures/'

    def test_create_with_agent_success_message(self):
        def _start(agent, session_id, config):
            auth_views.auth_service.on_session_ready(agent, session_id)

        with patch.object(agent_service, 'start_capture_session', side_effect=_start):
            res = self.client.post(self._url(), {
                'host': HOST, 'name': 'admin', 'agent': self.agent.id}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertIn('Agent 设备', res.json()['message'])
        cid = res.json()['data']['capture_id']
        state = auth_views.auth_service.get_capture(cid)['state']
        self.assertEqual(state['status'], 'waiting_login')
        auth_views.auth_service.cancel_capture(cid)
        self._join_threads(auth_views.auth_service)

    def test_offline_agent_explicit_409_no_fallback(self):
        self.agent.status = 'offline'
        self.agent.save(update_fields=['status'])
        res = self.client.post(self._url(), {
            'host': HOST, 'name': 'admin', 'agent': self.agent.id}, format='json')
        self.assertEqual(res.status_code, 409)
        self.assertIn('无可用 Agent', res.json()['message'])
        self.assertEqual(auth_views.auth_service._captures, {})  # 不静默回退单机路径

    def test_unknown_agent_400(self):
        res = self.client.post(self._url(), {
            'host': HOST, 'name': 'admin', 'agent': 99999}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('Agent 不存在', res.json()['message'])

    def test_busy_agent_409(self):
        with patch.object(agent_channel, 'acquire_session_map', return_value=False), \
                patch.object(agent_channel, 'occupied_session_id', return_value=None):
            res = self.client.post(self._url(), {
                'host': HOST, 'name': 'admin', 'agent': self.agent.id}, format='json')
        self.assertEqual(res.status_code, 409)

    def test_channel_unavailable_503(self):
        with patch.object(agent_channel, 'acquire_session_map', return_value=None):
            res = self.client.post(self._url(), {
                'host': HOST, 'name': 'admin', 'agent': self.agent.id}, format='json')
        self.assertEqual(res.status_code, 503)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class AgentRepickLifecycleTest(_AgentChannelMockMixin, TestCase):
    """repick Agent 通路：watcher 线程不写库（标记读写走 fakeredis），TestCase 可用。"""

    def setUp(self):
        make_fixtures(self)
        self.element = Element.objects.create(
            project=self.project, name='保存按钮', method='css selector', value='#old')
        self.step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#old', element=self.element)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self._start_channel_mocks()
        self.svc = RepickService()
        self._orig_repick_service = repick_views.repick_service
        repick_views.repick_service = self.svc
        self.addCleanup(self._restore_singleton)
        self.sent_configs = []

        def _start(agent, session_id, config):
            self.sent_configs.append((session_id, dict(config)))
            self.svc.on_session_ready(agent, session_id)

        p = patch.object(agent_service, 'start_pick_session', side_effect=_start)
        p.start()
        self._pick_patch = p  # 离线路径用例需停掉它走真实 _start_kind_session 检查
        self.addCleanup(p.stop)
        self.addCleanup(self._teardown_all)

    def _restore_singleton(self):
        repick_views.repick_service = self._orig_repick_service

    def _teardown_all(self):
        for rid in list(self.svc._pickings):
            self.svc.cancel_repick(rid)
        self._join_threads(self.svc)

    def _session_id(self, repick_id):
        return RepickService.repick_agent_session_id(repick_id)

    def test_step_repick_config_and_pick_result(self):
        rid = self.svc.start_repick(self.step, agent=self.agent)
        session_id, config = self.sent_configs[0]
        self.assertEqual(session_id, self._session_id(rid))
        self.assertEqual(config['scope'], 'step')
        self.assertEqual(config['target'], self.step.id)
        self.assertEqual(config['host'], f'{HOST}/login')
        self.assertIsNone(config['auth_storage_state'])
        state = self.svc.get_picking(rid)['state']
        self.assertEqual(state['status'], 'waiting')

        handled = self.svc.on_pick_result(self.agent, session_id, PICKED_PAYLOAD)
        self.assertTrue(handled)
        state = self.svc.get_picking(rid)['state']
        self.assertEqual(state['status'], 'picked')
        self.assertEqual(state['picked']['value'], '#new-btn')
        # P1：载荷暂存 picked 键（非凭证，confirm 后即取即删）
        self.assertEqual(agent_channel.read_repick_picked(rid)['value'], '#new-btn')
        self.assertEqual(agent_channel.read_repick_state(rid)['status'], 'picked')

    def test_repick_config_includes_bound_case_auth_profile(self):
        storage_state = {
            'cookies': [{'name': 'sid', 'value': 'test-session', 'domain': 'x.com', 'path': '/'}],
            'origins': [],
        }
        profile = AuthProfile.objects.create(
            project=self.project, name='admin', host=self.session.host,
            storage_state=storage_state, last_refreshed_at=timezone.now())
        case = UiTestCase.objects.create(
            project=self.project, name='登录态用例', auth_profile=profile)
        self.session.bound_case = case
        self.session.save(update_fields=['bound_case'])

        self.svc.start_repick(self.step, agent=self.agent)

        _, config = self.sent_configs[0]
        self.assertEqual(config['auth_storage_state'], storage_state)

    def test_anonymous_session_does_not_inherit_environment_default(self):
        AuthProfile.objects.create(
            project=self.project, name='环境默认', host=self.session.host,
            storage_state={'cookies': [], 'origins': []}, is_default=True,
            last_refreshed_at=timezone.now())
        self.session.auth_mode = 'anonymous'
        self.session.save(update_fields=['auth_mode'])

        self.svc.start_repick(self.step, agent=self.agent)

        _, config = self.sent_configs[0]
        self.assertIsNone(config['auth_storage_state'])

    def test_pick_result_from_wrong_agent_discarded(self):
        other = Agent.objects.create(
            project=self.project, user=self.user, name='Agent-100B', status='online',
            last_heartbeat_at=timezone.now(), token_hash='hash-100b',
            token_expires_at=timezone.now() + timedelta(days=90))
        rid = self.svc.start_repick(self.step, agent=self.agent)
        session_id = self._session_id(rid)
        handled = self.svc.on_pick_result(other, session_id, PICKED_PAYLOAD)
        self.assertTrue(handled)  # 认领但丢弃：非归属 Agent 不写入拾取结果
        state = self.svc.get_picking(rid)['state']
        self.assertEqual(state['status'], 'waiting')
        self.assertIsNone(state['picked'])
        self.assertIsNone(agent_channel.read_repick_picked(rid))

    def test_confirm_reuses_element_landing(self):
        """confirm 双落点复用：已绑元素 → 改库 + repick 审计 + completed 收口 + picked 即删。"""
        rid = self.svc.start_repick(self.step, agent=self.agent)
        self.svc.on_pick_result(self.agent, self._session_id(rid), PICKED_PAYLOAD)
        res = self.client.post(f'/api/v1/ui/repick/{rid}/confirm/', {}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['data']['updated'], 'element')
        self.element.refresh_from_db()
        self.assertEqual(self.element.value, '#new-btn')
        self.assertEqual(self.element.elem_index, 2)
        self.assertEqual((self.element.extra or {}).get('frame_chain'),
                         PICKED_PAYLOAD['frame_chain'])
        self.assertTrue(ElementChangeLog.objects.filter(
            element=self.element, source='repick').exists())
        self.assertEqual(self.svc.get_picking(rid)['state']['status'], 'completed')
        self.assertEqual(agent_channel.read_repick_state(rid)['status'], 'completed')
        self.assertIsNone(agent_channel.read_repick_picked(rid))  # 即取即删
        self.mock_finish_pick.assert_called_with(self.agent, self._session_id(rid))

    def test_element_scope_config(self):
        rid = self.svc.start_repick(element=self.element, url=f'{HOST}/form',
                                    agent=self.agent)
        _, config = self.sent_configs[0]
        self.assertEqual(config['scope'], 'element')
        self.assertEqual(config['target'], self.element.id)
        state = self.svc.get_picking(rid)['state']
        self.assertIsNone(state['step_id'])
        self.assertEqual(state['element_id'], self.element.id)

    def test_cancel_releases_agent_session(self):
        rid = self.svc.start_repick(self.step, agent=self.agent)
        self.assertTrue(self.svc.cancel_repick(rid))
        self.assertEqual(self.svc.get_picking(rid)['state']['status'], 'cancelled')
        self.assertEqual(agent_channel.read_repick_state(rid)['status'], 'cancelled')
        self.mock_finish_pick.assert_called_with(self.agent, self._session_id(rid))
        self.assertNotIn(self.step.id, self.svc._by_step)  # 互斥释放

    @patch('apps.ui_auto.services.repick_service.REPICK_WAIT_SECONDS', 1)
    def test_watcher_timeout(self):
        rid = self.svc.start_repick(self.step, agent=self.agent)
        entry = _wait_status(self.svc.get_picking, rid, 'timeout')
        self.assertIsNotNone(entry)
        self.assertEqual(entry['state']['status'], 'timeout')
        self.assertEqual(agent_channel.read_repick_state(rid)['status'], 'timeout')
        self.mock_finish_pick.assert_called_with(self.agent, self._session_id(rid))

    def test_session_closed_midway_marks_cancelled(self):
        """进行中 Agent 会话断开 = 既有「用户关浏览器=取消」口径。"""
        rid = self.svc.start_repick(self.step, agent=self.agent)
        handled = self.svc.on_session_closed(self.agent, self._session_id(rid), 'user_closed')
        self.assertTrue(handled)
        self.assertEqual(self.svc.get_picking(rid)['state']['status'], 'cancelled')
        self.assertEqual(agent_channel.read_repick_state(rid)['status'], 'cancelled')
        self.assertNotIn(self.step.id, self.svc._by_step)

    def test_agent_offline_sweep_cancels_active(self):
        rid = self.svc.start_repick(self.step, agent=self.agent)
        self.assertEqual(self.svc.on_agent_offline(self.agent), 1)
        self.assertEqual(self.svc.get_picking(rid)['state']['status'], 'cancelled')
        self.assertEqual(agent_channel.read_repick_state(rid)['status'], 'cancelled')
        self.assertEqual(self.svc.on_agent_offline(self.agent), 0)  # 幂等

    def test_agent_refusal_fails_and_wakes_caller(self):
        def _refuse(agent, session_id, config):
            self.svc.on_agent_refusal(agent, session_id, 'Agent 已有活跃会话')

        with patch.object(agent_service, 'start_pick_session', side_effect=_refuse):
            with self.assertRaises(RuntimeError) as ctx:
                self.svc.start_repick(element=self.element, url=f'{HOST}/form',
                                      agent=self.agent)
        self.assertIn('Agent 无法启动拾取会话', str(ctx.exception))
        self.assertEqual(self.svc._pickings, {})  # 启动失败整条移除

    def test_step_repick_endpoint_with_agent_message(self):
        res = self.client.post(f'/api/v1/ui/record-steps/{self.step.id}/repick/',
                               {'agent': self.agent.id}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertIn('Agent 设备', res.json()['message'])

    def test_step_repick_endpoint_offline_409(self):
        self._pick_patch.stop()  # 走真实 _start_kind_session：离线检查在通道调用之前
        self.agent.status = 'offline'
        self.agent.save(update_fields=['status'])
        res = self.client.post(f'/api/v1/ui/record-steps/{self.step.id}/repick/',
                               {'agent': self.agent.id}, format='json')
        self.assertEqual(res.status_code, 409)
        self.assertIn('无可用 Agent', res.json()['message'])
        self.assertEqual(self.svc._pickings, {})  # 不静默回退

    def test_element_repick_endpoint_with_agent(self):
        res = self.client.post(f'/api/v1/ui/elements/{self.element.id}/repick/',
                               {'url': f'{HOST}/form', 'agent': self.agent.id},
                               format='json')
        self.assertEqual(res.status_code, 200)
        self.assertIn('Agent 设备', res.json()['message'])


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class ConsumerRoutingTest(_AgentChannelMockMixin, TransactionTestCase):
    """WS 分流：consumer 线程经 database_sync_to_async 读库，TransactionTestCase 可见。"""

    def setUp(self):
        make_fixtures(self)
        self.element = Element.objects.create(
            project=self.project, name='按钮', method='css selector', value='#old')
        self.step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#old', element=self.element)
        self._start_channel_mocks()
        self.repick_svc = RepickService()
        self.capture_svc = AuthCaptureService()
        self._orig_repick_service = repick_views.repick_service
        self._orig_auth_service = auth_views.auth_service
        repick_views.repick_service = self.repick_svc
        auth_views.auth_service = self.capture_svc
        self.addCleanup(self._restore_singletons)
        self.addCleanup(self._teardown_all)
        self.consumer = AgentConsumer()
        self.consumer.agent = self.agent
        self.consumer.agent_id = self.agent.id
        self._seq = itertools.count(1)  # request_seq 去重缓存：同一 consumer 每条消息独立序号

    def _restore_singletons(self):
        repick_views.repick_service = self._orig_repick_service
        auth_views.auth_service = self._orig_auth_service

    def _teardown_all(self):
        for rid in list(self.repick_svc._pickings):
            self.repick_svc.cancel_repick(rid)
        for cid in list(self.capture_svc._captures):
            self.capture_svc.cancel_capture(cid)
        self._join_threads(self.repick_svc, self.capture_svc)

    def _start_repick(self):
        def _start(agent, session_id, config):
            pass  # 不自动 ready：由 consumer 分流驱动

        with patch.object(agent_service, 'start_pick_session', side_effect=_start):
            # start_repick 等 ready 45s——后台线程发起，consumer 侧推 ready
            holder = {}
            thread = threading.Thread(
                target=lambda: holder.setdefault(
                    'rid', self.repick_svc.start_repick(self.step, agent=self.agent)),
                daemon=True)
            thread.start()
            deadline = time.time() + 10
            while 'rid' not in holder and time.time() < deadline:
                rid = self._pending_repick_id()
                if rid is not None:
                    asyncio.run(self.consumer._on_session_ready(
                        {'session_id': RepickService.repick_agent_session_id(rid),
                         'request_seq': next(self._seq)}, {}))
                time.sleep(0.1)
            thread.join(timeout=10)
        return holder['rid']

    def _pending_repick_id(self):
        for rid, entry in self.repick_svc._pickings.items():
            if entry['state']['status'] == 'starting':
                return rid
        return None

    def _start_capture(self):
        def _start(agent, session_id, config):
            pass

        with patch.object(agent_service, 'start_capture_session', side_effect=_start):
            holder = {}
            thread = threading.Thread(
                target=lambda: holder.setdefault(
                    'cid', self.capture_svc.start_capture(
                        self.project, HOST, 'admin', agent=self.agent)),
                daemon=True)
            thread.start()
            deadline = time.time() + 10
            while 'cid' not in holder and time.time() < deadline:
                cid = self._pending_capture_id()
                if cid is not None:
                    asyncio.run(self.consumer._on_session_ready(
                        {'session_id': AuthCaptureService.capture_session_id(cid),
                         'request_seq': next(self._seq)}, {}))
                time.sleep(0.1)
            thread.join(timeout=10)
        return holder['cid']

    def _pending_capture_id(self):
        for cid, entry in self.capture_svc._captures.items():
            if entry['state']['status'] == 'starting':
                return cid
        return None

    def test_session_ready_routes_to_repick(self):
        rid = self._start_repick()
        state = self.repick_svc.get_picking(rid)['state']
        self.assertEqual(state['status'], 'waiting')  # ready 经 consumer 分流生效

    def test_pick_result_routes_to_repick(self):
        rid = self._start_repick()
        session_id = RepickService.repick_agent_session_id(rid)
        asyncio.run(self.consumer._on_pick_result(
            {'session_id': session_id, 'request_seq': next(self._seq),
             'picked': PICKED_PAYLOAD}, {}))
        state = self.repick_svc.get_picking(rid)['state']
        self.assertEqual(state['status'], 'picked')
        self.assertEqual(state['picked']['value'], '#new-btn')

    def test_capture_result_routes_to_capture(self):
        cid = self._start_capture()
        session_id = AuthCaptureService.capture_session_id(cid)
        seq = next(self._seq)
        agent_channel.update_capture_state(cid, completing=True, complete_seq=seq)
        asyncio.run(self.consumer._on_capture_result(
            {'session_id': session_id, 'request_seq': seq, 'ok': False,
             'error': '导出失败'}, {}))
        marker = agent_channel.read_capture_state(cid)
        self.assertEqual(marker['status'], 'failed')  # 失败上行经分流翻转标记
        self.assertIn('导出失败', marker['error'])

    def test_session_closed_routes_to_repick_and_capture(self):
        rid = self._start_repick()
        cid = self._start_capture()
        asyncio.run(self.consumer._on_session_closed(
            {'session_id': RepickService.repick_agent_session_id(rid),
             'request_seq': next(self._seq), 'reason': 'user_closed'}, {}, 'session_closed'))
        self.assertEqual(self.repick_svc.get_picking(rid)['state']['status'], 'cancelled')
        asyncio.run(self.consumer._on_session_closed(
            {'session_id': AuthCaptureService.capture_session_id(cid),
             'request_seq': next(self._seq), 'reason': 'user_closed'}, {}, 'session_closed'))
        self.assertEqual(self.capture_svc.get_capture(cid)['state']['status'], 'failed')

    def test_unknown_negative_session_no_crosstalk(self):
        """陌生负数会话（非任何一族）：各钩子返回 False，不炸不串扰。"""
        rid = self._start_repick()
        stranger = -(800_000_000 + 99999)  # repick 段但无登记标记
        asyncio.run(self.consumer._on_pick_result(
            {'session_id': stranger, 'request_seq': next(self._seq),
             'picked': PICKED_PAYLOAD}, {}))
        state = self.repick_svc.get_picking(rid)['state']
        self.assertEqual(state['status'], 'waiting')  # 既有会话不受影响
        self.assertIsNone(agent_channel.read_repick_picked(rid))

    def test_capture_config_carries_no_picker_script_read(self):
        """带 agent 的捕获/repick 不读本机 picker 脚本（Agent 侧自带注入链）。"""
        with patch('apps.ui_auto.services.repick_service._read_picker_scripts') as mock_read:
            self._start_repick()
            mock_read.assert_not_called()


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class CrossProcessClaimTest(_AgentChannelMockMixin, TransactionTestCase):
    """P1 跨进程回归：web/asgi 两个 service 实例共享同一 FakeServer（内存登记表互不可见）。

    原缺陷：web 进程登记的会话在 asgi 进程无内存条目 → session_ready 无人认领 →
    45s 超时 502。修复后 asgi 实例仅凭 Redis 状态标记完成认领（ready 翻转）、
    直写落库（capture_result → AuthProfile）与 picked 暂存（pick_result → picked 键）。
    """

    def setUp(self):
        make_fixtures(self)
        self.element = Element.objects.create(
            project=self.project, name='保存按钮', method='css selector', value='#old')
        self.step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#old', element=self.element)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self._start_channel_mocks()
        # web 实例=发起方（API 进程）；asgi 实例=认领方（WS 消费进程），内存互不可见
        self.web_capture = AuthCaptureService()
        self.asgi_capture = AuthCaptureService()
        self.web_repick = RepickService()
        self.asgi_repick = RepickService()
        self._orig_repick_service = repick_views.repick_service
        repick_views.repick_service = self.web_repick
        self.addCleanup(self._restore_singleton)
        self.addCleanup(self._teardown_all)

    def _restore_singleton(self):
        repick_views.repick_service = self._orig_repick_service

    def _teardown_all(self):
        for rid in list(self.web_repick._pickings):
            self.web_repick.cancel_repick(rid)
        for cid in list(self.web_capture._captures):
            self.web_capture.cancel_capture(cid)
        self._join_threads(self.web_repick, self.web_capture)

    @staticmethod
    def _await_registration(registry, timeout=10):
        """等发起方实例完成登记（标记已写、管理/看守线程已起）。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            ids = list(registry)
            if ids:
                return ids[0]
            time.sleep(0.1)
        return None

    def test_capture_full_chain_across_processes(self):
        """web 登记 → asgi 认领 ready → asgi 直写落库 → web 读标记收口（原 502 场景）。"""
        storage_state = {'cookies': [{'name': 'sid', 'value': 'xp'}], 'origins': []}
        with patch.object(agent_service, 'start_capture_session', side_effect=lambda *a: None):
            holder = {}

            def _run():
                try:
                    holder['cid'] = self.web_capture.start_capture(
                        self.project, HOST, 'admin', agent=self.agent)
                except Exception as e:  # noqa: BLE001 原缺陷下此处 45s 后抛超时
                    holder['error'] = e

            thread = threading.Thread(target=_run, daemon=True)
            thread.start()
            cid = self._await_registration(self.web_capture._captures)
            self.assertIsNotNone(cid)
            session_id = AuthCaptureService.capture_session_id(cid)
            # asgi 实例内存无登记（分进程事实），但凭标记认领成功
            self.assertEqual(self.asgi_capture._captures, {})
            self.assertTrue(self.asgi_capture.on_session_ready(self.agent, session_id))
            thread.join(timeout=15)
            self.assertNotIn('error', holder)  # 不再 45s 超时
            self.assertEqual(holder.get('cid'), cid)

            # 用户完成登录 → web 下发 complete → asgi 直写落库（跨进程唯一可见面=DB）
            def _send(agent, sid, action):
                if action == 'complete':
                    _fire_later(self.asgi_capture.on_capture_result, (agent, sid, {
                        'ok': True, 'storage_state': storage_state, 'request_seq': 1}))
                return 1

            self.mock_send_capture.side_effect = _send
            entry = self.web_capture.get_capture(cid)
            local = {**entry, 'state': {**entry['state'], 'status': 'starting'}}
            original_get_capture = self.web_capture.get_capture

            def get_stale_capture(capture_id):
                if threading.current_thread() is threading.main_thread():
                    return local
                return original_get_capture(capture_id)

            with patch.object(self.web_capture, 'get_capture', side_effect=get_stale_capture):
                profile = self.web_capture.complete_capture(cid)
            self.assertTrue(AuthProfile.objects.filter(id=profile.id).exists())
            self.assertEqual(profile.storage_state['cookies'][0]['value'], 'xp')
            marker = agent_channel.read_capture_state(cid)
            self.assertEqual(marker['status'], 'completed')
            self.assertEqual(marker['result_profile_id'], profile.id)
            self.assertNotIn('storage_state', marker)  # 红线：标记零凭证
            self.assertEqual(self.asgi_capture._captures, {})  # asgi 侧自始至终无内存登记

    def test_repick_full_chain_across_processes(self):
        """web 登记 → asgi 认领 ready/picked → web 镜像 → confirm 双落点改库 + picked 即删。"""
        with patch.object(agent_service, 'start_pick_session', side_effect=lambda *a: None):
            holder = {}

            def _run():
                try:
                    holder['rid'] = self.web_repick.start_repick(self.step, agent=self.agent)
                except Exception as e:  # noqa: BLE001
                    holder['error'] = e

            thread = threading.Thread(target=_run, daemon=True)
            thread.start()
            rid = self._await_registration(self.web_repick._pickings)
            self.assertIsNotNone(rid)
            session_id = RepickService.repick_agent_session_id(rid)
            self.assertEqual(self.asgi_repick._pickings, {})
            self.assertTrue(self.asgi_repick.on_session_ready(self.agent, session_id))
            thread.join(timeout=15)
            self.assertNotIn('error', holder)
            self.assertEqual(holder.get('rid'), rid)

            # 用户点选 → asgi 收 pick_result 暂存 picked 键（web 看守线程镜像回本地）
            self.assertTrue(self.asgi_repick.on_pick_result(
                self.agent, session_id, PICKED_PAYLOAD))
            entry = _wait_status(self.web_repick.get_picking, rid, 'picked')
            self.assertIsNotNone(entry)
            self.assertEqual(entry['state']['picked']['value'], '#new-btn')

            # confirm（web 进程）：载荷落库双落点复用 + 收口 + picked 即取即删
            res = self.client.post(f'/api/v1/ui/repick/{rid}/confirm/', {}, format='json')
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()['data']['updated'], 'element')
            self.element.refresh_from_db()
            self.assertEqual(self.element.value, '#new-btn')
            self.assertTrue(ElementChangeLog.objects.filter(
                element=self.element, source='repick').exists())
            self.assertIsNone(agent_channel.read_repick_picked(rid))
            self.assertEqual(agent_channel.read_repick_state(rid)['status'], 'completed')

    def test_orphan_upstreams_without_marker_not_claimed(self):
        """无标记的孤儿上行（陌生会话/已过期）：不认领、不写库、不暂存。"""
        capture_sid = AuthCaptureService.capture_session_id(99999)
        self.assertFalse(self.asgi_capture.on_session_ready(self.agent, capture_sid))
        self.assertFalse(self.asgi_capture.on_capture_result(
            self.agent, capture_sid, {'ok': True, 'request_seq': 1,
                                      'storage_state': {'cookies': []}}))
        repick_sid = RepickService.repick_agent_session_id(99999)
        self.assertFalse(self.asgi_repick.on_session_ready(self.agent, repick_sid))
        self.assertFalse(self.asgi_repick.on_pick_result(
            self.agent, repick_sid, PICKED_PAYLOAD))
        self.assertFalse(AuthProfile.objects.filter(name='admin').exists())
        self.assertIsNone(agent_channel.read_repick_picked(99999))
