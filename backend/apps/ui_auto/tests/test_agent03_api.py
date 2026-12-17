"""US-AGENT-03 PBI-03：Agent REST 端点组（绑定码/注册/心跳/列表/详情/吊销/会话下发）。

隔离口径：Redis 一律 fakeredis（不触真实实例），Channel layer 覆盖为 InMemory；
文件系统（Project 信号创建的 clients/client_<id>）重定向到临时目录并清理。
"""
import json
import uuid
import shutil
import tempfile
from datetime import timedelta
from unittest.mock import patch

import fakeredis
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto import recorder_views
from apps.ui_auto.models import Agent, AgentBindCode, RecordSession, RecordStep
from apps.ui_auto.services import agent_channel, agent_service, redis_runtime
from apps.ui_auto.services.execution_queue import executor

def _op() -> str:
    """#128 D1 批二：每个创建/重录请求携带唯一 operation_id（D-3 无 id 400）。"""
    return str(uuid.uuid4())


IN_MEMORY_LAYER = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}}
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_agent03_api_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


def _hash(raw):
    return agent_service.hash_secret(raw)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT, CHANNEL_LAYERS=IN_MEMORY_LAYER)
class AgentApiTestCase(TestCase):
    def setUp(self):
        self.client = APIClient()
        # 外部通道（注册/心跳）走无会话客户端：force_authenticate 会替换认证器，
        # 掩盖 AgentTokenAuthentication 的真实行为
        self.anon_client = APIClient()
        self.user = User.objects.create_user(username='agentuser', password='12345')
        self.project = Project.objects.create(
            name='Agent 项目', owner=self.user, created_by=self.user)
        # 外部项目属他人：跨项目访问可真实触发 404（owner 本人可访问一切自家项目）
        self.foreign_user = User.objects.create_user(username='foreign', password='12345')
        self.other_project = Project.objects.create(
            name='其它项目', owner=self.foreign_user, created_by=self.foreign_user)
        self.redis = fakeredis.FakeStrictRedis(
            server=fakeredis.FakeServer(), decode_responses=True)
        self._patches = [
            patch.object(redis_runtime, 'get_client', return_value=self.redis),
            patch.object(redis_runtime, 'is_available', return_value=True),
        ]
        for p in self._patches:
            p.start()
        self.client.force_authenticate(user=self.user)

    def tearDown(self):
        for p in self._patches:
            p.stop()

    # ---- 夹具 ----

    def create_agent(self, name='Agent-1', status='online', project=None, user=None,
                     token=None, expires_in_days=90):
        token = token or f'raw-token-{name}'
        agent = Agent.objects.create(
            project=project or self.project,
            user=user or self.user,
            name=name,
            status=status,
            token_hash=_hash(token) if token else None,
            token_expires_at=(timezone.now() + timedelta(days=expires_in_days)
                              if token else None),
            host_info={'version': '1.0.0'},
        )
        return agent, token

    def create_bind_code(self, raw='bind-code-1', project=None, user=None,
                         expires_minutes=30, consumed=False):
        return AgentBindCode.objects.create(
            project=project or self.project,
            code_hash=_hash(raw),
            expires_at=timezone.now() + timedelta(minutes=expires_minutes),
            created_by=user or self.user,
            consumed_at=timezone.now() if consumed else None,
        )

    def create_session(self, name='录制会话', status='recording', project=None, agent=None):
        return RecordSession.objects.create(
            project=project or self.project, name=name, status=status,
            host='https://example.com', created_by=self.user, agent=agent)

    def bind_code(self, project_id=None):
        return self.client.post('/api/agent/bind-code/',
                               {'operation_id': _op(), 'project_id': project_id or self.project.id}, format='json')

    def register(self, bind_code, name='Agent-A', **extra):
        payload = {'bind_code': bind_code, 'name': name}
        payload.update(extra)
        return self.anon_client.post('/api/agent/register/', payload, format='json')

    def heartbeat(self, agent_id, token, busy=False, header='Authorization'):
        value = f'Bearer {token}' if header == 'Authorization' else token
        key = 'HTTP_AUTHORIZATION' if header == 'Authorization' else 'HTTP_X_CLIENT_TOKEN'
        return self.anon_client.post('/api/agent/heartbeat/',
                                     {'operation_id': _op(), 'agent_id': agent_id, 'busy': busy},
                                     format='json', **{key: value})


class AgentBindCodeApiTest(AgentApiTestCase):
    def test_create_bind_code_returns_plaintext_once_and_stores_hash(self):
        """T-03-1：返回明文码+命令；库内仅 hash；expires_at≈+30min"""
        response = self.bind_code()

        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertTrue(data['bind_code'])
        self.assertTrue(data['command'].startswith('start_agent.cmd '))
        self.assertIn('--mode=agent', data['command'])
        self.assertIn(f'--bind={data["bind_code"]}', data['command'])
        self.assertEqual(data['expires_in'], 1800)

        code = AgentBindCode.objects.get(project=self.project)
        self.assertEqual(code.code_hash, _hash(data['bind_code']))
        self.assertNotEqual(code.code_hash, data['bind_code'])
        self.assertIsNone(code.consumed_at)
        self.assertEqual(code.created_by_id, self.user.id)
        self.assertAlmostEqual((code.expires_at - timezone.now()).total_seconds(),
                               1800, delta=60)

    def test_bind_code_name_hint_appended_to_command(self):
        """name_hint：仅拼进启动命令（api-spec 可选字段），不改变落库口径"""
        response = self.client.post(
            '/api/agent/bind-code/',
            {'project_id': self.project.id, 'name_hint': '办公室电脑'},
            format='json')

        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertIn('--name=办公室电脑', data['command'])
        self.assertEqual(data['name_hint'], '办公室电脑')

    def test_bind_code_kylin_uses_shell_launcher(self):
        response = self.client.post(
            '/api/agent/bind-code/',
            {'project_id': self.project.id, 'platform': 'kylin-v10-arm64'},
            format='json')

        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['platform'], 'kylin-v10-arm64')
        self.assertTrue(data['command'].startswith('sh start_agent.sh '))
        self.assertIn('--mode=agent', data['command'])
        self.assertIn(f'--bind={data["bind_code"]}', data['command'])

    def test_bind_code_rejects_unknown_platform_without_creating_code(self):
        response = self.client.post(
            '/api/agent/bind-code/',
            {'project_id': self.project.id, 'platform': 'linux-generic'},
            format='json')

        self.assertEqual(response.status_code, 400)
        self.assertFalse(AgentBindCode.objects.exists())

    def test_create_bind_code_rejects_non_member(self):
        """非项目成员 403，且不落码"""
        outsider = User.objects.create_user(username='outsider', password='12345')
        self.client.force_authenticate(user=outsider)

        response = self.bind_code()

        self.assertEqual(response.status_code, 403)
        self.assertFalse(AgentBindCode.objects.exists())

    def test_create_bind_code_requires_project_id(self):
        response = self.client.post('/api/agent/bind-code/', {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_bind_code_plaintext_never_logged(self):
        """T-03-13：日志不含绑定码明文"""
        with self.assertLogs('apps.ui_auto.services.agent_service', level='INFO') as logs:
            response = self.bind_code()

        raw_code = response.data['data']['bind_code']
        self.assertNotIn(raw_code, '\n'.join(logs.output))


class AgentRegisterApiTest(AgentApiTestCase):
    def test_register_with_valid_code_creates_agent_and_consumes_code(self):
        """T-03-2：project/user 取自码；返回 int agent_id + 明文 token；码置 consumed"""
        self.create_bind_code('code-ok')

        response = self.register(
            'code-ok', 'Agent-A', version='1.0.0', os='Windows',
            browser={'name': 'chromium'}, device_name='PC-01')

        self.assertEqual(response.status_code, 201)
        data = response.data['data']
        self.assertIsInstance(data['agent_id'], int)
        self.assertTrue(data['client_token'])
        agent = Agent.objects.get(id=data['agent_id'])
        self.assertEqual(agent.project_id, self.project.id)
        self.assertEqual(agent.user_id, self.user.id)
        self.assertEqual(agent.token_hash, _hash(data['client_token']))
        self.assertNotEqual(agent.token_hash, data['client_token'])
        self.assertEqual(agent.host_info['device_name'], 'PC-01')
        self.assertEqual(agent.host_info['browser'], {'name': 'chromium'})
        self.assertAlmostEqual((agent.token_expires_at - timezone.now()).total_seconds(),
                               90 * 86400, delta=120)
        code = AgentBindCode.objects.get(code_hash=_hash('code-ok'))
        self.assertIsNotNone(code.consumed_at)

    def test_register_invalid_codes_are_uniform_403(self):
        """T-03-3：过期/已消费/不存在码统一 403 且响应体不可区分"""
        self.create_bind_code('code-expired', expires_minutes=-1)
        self.create_bind_code('code-used', consumed=True)

        responses = [self.register('code-expired'), self.register('code-used'),
                     self.register('code-missing')]

        for response in responses:
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.data['message'], '绑定码无效，请到平台重新获取')
        self.assertFalse(Agent.objects.exists())

    def test_register_name_conflict_409_and_code_not_consumed(self):
        """T-03-4：同项目 name 冲突 409，码不作废，改名可重试"""
        Agent.objects.create(
            project=self.project, user=self.user, name='Dup',
            token_hash=_hash('dup-token'),
            token_expires_at=timezone.now() + timedelta(days=90))
        self.create_bind_code('code-dup')

        conflict = self.register('code-dup', 'Dup')
        self.assertEqual(conflict.status_code, 409)
        code = AgentBindCode.objects.get(code_hash=_hash('code-dup'))
        self.assertIsNone(code.consumed_at)

        retry = self.register('code-dup', 'Dup-2')
        self.assertEqual(retry.status_code, 201)
        self.assertIsNotNone(
            AgentBindCode.objects.get(code_hash=_hash('code-dup')).consumed_at)

    def test_register_same_name_allowed_in_other_project(self):
        Agent.objects.create(project=self.other_project, user=self.user, name='Dup')
        self.create_bind_code('code-dup')

        response = self.register('code-dup', 'Dup')

        self.assertEqual(response.status_code, 201)
        self.assertEqual(Agent.objects.filter(name='Dup').count(), 2)

    def test_register_reuses_revoked_agent_same_name(self):
        """P2-1：吊销后同名可重新绑定——复用原 agent id，令牌轮换、旧令牌失效"""
        agent, old_token = self.create_agent(name='Agent-Reuse', status='online')
        with patch.object(agent_channel, 'close_agent', return_value=True):
            self.assertEqual(
                self.client.post(f'/api/agent/{agent.id}/revoke/').status_code, 200)
        rebind_user = User.objects.create_user(username='rebind', password='12345')
        self.create_bind_code('code-reuse', user=rebind_user)

        response = self.register('code-reuse', 'Agent-Reuse',
                                 version='2.0.0', device_name='PC-02')

        self.assertEqual(response.status_code, 201)
        data = response.data['data']
        self.assertEqual(data['agent_id'], agent.id)
        self.assertEqual(
            Agent.objects.filter(project=self.project, name='Agent-Reuse').count(), 1)
        agent.refresh_from_db()
        self.assertEqual(agent.token_hash, _hash(data['client_token']))
        self.assertNotEqual(agent.token_hash, _hash(old_token))
        self.assertEqual(agent.status, 'offline')
        # 绑定者跟随本次绑定码的创建人（复用行不等于沿用旧绑定者）
        self.assertEqual(agent.user_id, rebind_user.id)
        self.assertEqual(agent.created_by_id, rebind_user.id)
        self.assertEqual(agent.host_info.get('device_name'), 'PC-02')
        self.assertAlmostEqual((agent.token_expires_at - timezone.now()).total_seconds(),
                               90 * 86400, delta=120)
        self.assertIsNotNone(
            AgentBindCode.objects.get(code_hash=_hash('code-reuse')).consumed_at)
        # 旧令牌失效、新令牌可用
        self.assertEqual(self.heartbeat(agent.id, old_token).status_code, 401)
        self.assertEqual(
            self.heartbeat(agent.id, data['client_token']).status_code, 200)

    def test_register_same_name_in_use_still_409(self):
        """P2-1 回归：令牌在手（未吊销）的同名 Agent 仍 409，码不作废"""
        self.create_agent(name='Agent-Active', status='online')
        self.create_bind_code('code-active')

        response = self.register('code-active', 'Agent-Active')

        self.assertEqual(response.status_code, 409)
        self.assertIsNone(
            AgentBindCode.objects.get(code_hash=_hash('code-active')).consumed_at)

    def test_register_revoked_agent_with_recording_session_still_409(self):
        """P2-1 边界：已吊销但仍有 recording 会话 → 不复用，仍 409"""
        agent, _ = self.create_agent(name='Agent-Busy', status='offline')
        Agent.objects.filter(pk=agent.pk).update(token_hash=None, token_expires_at=None)
        self.create_session('占用中的会话', agent=agent)
        self.create_bind_code('code-busy')

        response = self.register('code-busy', 'Agent-Busy')

        self.assertEqual(response.status_code, 409)
        agent.refresh_from_db()
        self.assertIsNone(agent.token_hash)
        self.assertIsNone(
            AgentBindCode.objects.get(code_hash=_hash('code-busy')).consumed_at)

    def test_register_missing_name_400_and_missing_code_403(self):
        self.assertEqual(self.register('code-any', '').status_code, 400)
        self.assertEqual(self.register('', 'Agent-X').status_code, 403)

    def test_register_token_plaintext_never_logged(self):
        """T-03-13：注册日志不打印令牌明文"""
        self.create_bind_code('code-log')
        with self.assertLogs('apps.ui_auto.services.agent_service', level='INFO') as logs:
            response = self.register('code-log', 'Agent-Log')

        token = response.data['data']['client_token']
        self.assertNotIn(token, '\n'.join(logs.output))


class AgentHeartbeatApiTest(AgentApiTestCase):
    def test_heartbeat_refreshes_db_and_redis_ttl(self):
        """T-03-5：last_heartbeat_at 刷新 + Redis heartbeat key TTL≈90"""
        agent, token = self.create_agent(status='offline')

        response = self.heartbeat(agent.id, token)

        self.assertEqual(response.status_code, 200)
        agent.refresh_from_db()
        self.assertEqual(agent.status, 'online')
        self.assertIsNotNone(agent.last_heartbeat_at)
        ttl = self.redis.ttl(f'agent:{agent.id}:heartbeat')
        self.assertTrue(0 < ttl <= 90, f'unexpected ttl {ttl}')

    def test_heartbeat_busy_marks_agent_busy(self):
        agent, token = self.create_agent(status='online')

        response = self.heartbeat(agent.id, token, busy=True)

        self.assertEqual(response.status_code, 200)
        agent.refresh_from_db()
        self.assertEqual(agent.status, 'busy')
        self.assertEqual(response.data['data']['status'], 'busy')

    def test_heartbeat_accepts_x_client_token_header(self):
        """兼容既有 X-Client-Token 头风格"""
        agent, token = self.create_agent()

        response = self.heartbeat(agent.id, token, header='X-Client-Token')

        self.assertEqual(response.status_code, 200)

    def test_heartbeat_expired_token_401(self):
        """T-03-6：token_expires_at < now → 401"""
        agent, token = self.create_agent(expires_in_days=-1)

        response = self.heartbeat(agent.id, token)

        self.assertEqual(response.status_code, 401)

    def test_heartbeat_revoked_token_401(self):
        agent, token = self.create_agent()
        agent.token_hash = None
        agent.save(update_fields=['token_hash'])

        self.assertEqual(self.heartbeat(agent.id, token).status_code, 401)

    def test_heartbeat_without_token_401(self):
        agent, _ = self.create_agent()

        response = self.anon_client.post('/api/agent/heartbeat/',
                                         {'operation_id': _op(), 'agent_id': agent.id}, format='json')

        self.assertEqual(response.status_code, 401)

    def test_heartbeat_agent_id_mismatch_401(self):
        agent, token = self.create_agent()
        other, _ = self.create_agent(name='Agent-2', token='raw-token-2')

        response = self.heartbeat(other.id, token)

        self.assertEqual(response.status_code, 401)


class AgentQueryApiTest(AgentApiTestCase):
    def test_list_is_scoped_to_current_project(self):
        """T-03-8：仅返回当前项目 Agent"""
        self.create_agent(name='Agent-A')
        self.create_agent(name='Agent-B')
        self.create_agent(name='Agent-C', project=self.other_project)

        response = self.client.get(f'/api/agent/?project_id={self.project.id}')

        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['count'], 2)
        self.assertEqual({row['name'] for row in data['results']}, {'Agent-A', 'Agent-B'})

    def test_list_user_me_filter_and_page_size(self):
        """T-03-9：?user_id=me&page_size=1 → 仅本人绑定记录（GUIDE-01 数据源契约）"""
        other_user = User.objects.create_user(username='other', password='12345')
        self.project.members.add(other_user)
        self.create_agent(name='Mine')
        self.create_agent(name='Others', user=other_user)

        response = self.client.get(
            f'/api/agent/?project_id={self.project.id}&user_id=me&page_size=1')

        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['count'], 1)
        self.assertEqual(len(data['results']), 1)
        self.assertEqual(data['results'][0]['name'], 'Mine')
        self.assertEqual(data['results'][0]['user'], self.user.id)

    def test_list_requires_project_and_membership(self):
        self.assertEqual(self.client.get('/api/agent/').status_code, 400)
        outsider = User.objects.create_user(username='outsider2', password='12345')
        self.client.force_authenticate(user=outsider)
        self.assertEqual(
            self.client.get(f'/api/agent/?project_id={self.project.id}').status_code, 403)

    def test_detail_cross_project_404(self):
        """T-03-8：跨项目 id 访问详情 404"""
        foreign, _ = self.create_agent(name='Agent-Foreign', project=self.other_project)

        response = self.client.get(f'/api/agent/{foreign.id}/')

        self.assertEqual(response.status_code, 404)

    def test_detail_and_list_never_expose_token(self):
        agent, token = self.create_agent()
        agent.token_hash = _hash(token)
        agent.save(update_fields=['token_hash'])

        detail = self.client.get(f'/api/agent/{agent.id}/')
        listing = self.client.get(f'/api/agent/?project_id={self.project.id}')

        self.assertEqual(detail.status_code, 200)
        for payload in (detail.data['data'], listing.data['data']['results'][0]):
            text = json.dumps(payload, ensure_ascii=False)
            self.assertNotIn(token, text)
            self.assertNotIn('token_hash', text)
            self.assertNotIn(_hash(token), text)


class AgentRevokeApiTest(AgentApiTestCase):
    def test_revoke_clears_token_offline_and_disconnects_ws(self):
        """T-03-7：清 token_hash + offline + 主动断开（4401）+ 旧 token 401"""
        agent, token = self.create_agent(status='online')

        with patch.object(agent_channel, 'close_agent', return_value=True) as close:
            response = self.client.post(f'/api/agent/{agent.id}/revoke/', {'operation_id': _op(), }, format='json')

        self.assertEqual(response.status_code, 200)
        agent.refresh_from_db()
        self.assertIsNone(agent.token_hash)
        self.assertIsNone(agent.token_expires_at)
        self.assertEqual(agent.status, 'offline')
        close.assert_called_once_with(agent.id, code=4401)
        self.assertEqual(self.heartbeat(agent.id, token).status_code, 401)

    def test_revoke_cross_project_404(self):
        foreign, _ = self.create_agent(name='Agent-Foreign', project=self.other_project)

        response = self.client.post(f'/api/agent/{foreign.id}/revoke/', {'operation_id': _op(), }, format='json')

        self.assertEqual(response.status_code, 404)
        foreign.refresh_from_db()
        self.assertIsNotNone(foreign.token_hash)


class AgentSessionApiTest(AgentApiTestCase):
    def setUp(self):
        super().setUp()
        self.agent, self.token = self.create_agent(status='online')
        self.session = self.create_session('录制 A')

    def dispatch(self, agent_id=None, session_id=None, session_type='record'):
        return self.client.post(
            f'/api/agent/{agent_id or self.agent.id}/session/',
            {'session_id': session_id or self.session.id, 'session_type': session_type},
            format='json')

    def test_dispatch_rejects_removed_session_types(self):
        """#93：debug/repick 假枚举收窄为仅 record；400 文案指向真实通道且不建映射"""
        for value in ('debug', 'repick', 'unknown'):
            response = self.dispatch(session_type=value)
            self.assertEqual(response.status_code, 400)
            self.assertIn('仅支持 record', response.data['message'])
            self.assertIn('kind=pick', response.data['message'])
        self.assertIsNone(self.redis.get(f'agent:{self.agent.id}:session'))
        self.session.refresh_from_db()
        self.assertIsNone(self.session.agent_id)

    @patch.object(agent_channel, 'send_command', return_value=7)
    def test_dispatch_free_agent_acquires_maps_and_writes_session(self, send_command):
        """T-03-10：SET NX 成功、session.agent 写入、下发 start_session"""
        response = self.dispatch()

        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['agent_id'], self.agent.id)
        self.assertEqual(data['request_seq'], 7)
        self.assertEqual(self.redis.get(f'agent:{self.agent.id}:session'),
                         str(self.session.id))
        self.assertEqual(self.redis.get(f'session:{self.session.id}'), str(self.agent.id))
        self.session.refresh_from_db()
        self.assertEqual(self.session.agent_id, self.agent.id)
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.status, 'busy')
        args = send_command.call_args.args
        self.assertEqual(args[0], self.agent.id)
        self.assertEqual(args[1], 'start_session')
        self.assertEqual(args[2]['session_id'], self.session.id)
        self.assertEqual(args[2]['config']['host'], 'https://example.com')

    def test_dispatch_busy_agent_409_and_mapping_untouched(self):
        """T-03-11：映射已存在 → 409，映射不被覆盖"""
        occupying = self.create_session('占用的会话')
        self.redis.set(f'agent:{self.agent.id}:session', str(occupying.id))
        self.redis.set(f'session:{occupying.id}', str(self.agent.id))

        response = self.dispatch()

        self.assertEqual(response.status_code, 409)
        self.assertIn('占用的会话', response.data['message'])
        self.assertEqual(self.redis.get(f'agent:{self.agent.id}:session'), str(occupying.id))
        self.session.refresh_from_db()
        self.assertIsNone(self.session.agent_id)

    def test_dispatch_session_claimed_by_other_agent_releases_agent_key(self):
        """E-5：会话映射已被其它 Agent 占用 → 409 且不残留半占用"""
        other_agent, _ = self.create_agent(name='Agent-2', token='raw-token-2')
        self.redis.set(f'session:{self.session.id}', str(other_agent.id))

        response = self.dispatch()

        self.assertEqual(response.status_code, 409)
        self.assertIsNone(self.redis.get(f'agent:{self.agent.id}:session'))
        self.assertEqual(self.redis.get(f'session:{self.session.id}'), str(other_agent.id))

    def test_dispatch_offline_agent_409(self):
        agent, _ = self.create_agent(name='Agent-Offline', status='offline',
                                     token='raw-token-off')

        response = self.dispatch(agent_id=agent.id)

        self.assertEqual(response.status_code, 409)
        self.assertIn('离线', response.data['message'])

    def test_dispatch_cross_project_session_404(self):
        """T-03-12：跨项目会话 → 404"""
        foreign_session = self.create_session('外部会话', project=self.other_project)

        response = self.dispatch(session_id=foreign_session.id)

        self.assertEqual(response.status_code, 404)
        self.assertIsNone(self.redis.get(f'agent:{self.agent.id}:session'))

    def test_dispatch_cross_project_agent_404(self):
        """T-03-12：跨项目 Agent → 404"""
        foreign, _ = self.create_agent(name='Agent-Foreign', project=self.other_project,
                                       user=self.foreign_user)

        response = self.dispatch(agent_id=foreign.id)

        self.assertEqual(response.status_code, 404)

    def test_dispatch_redis_unavailable_503(self):
        """E-1：Redis 不可用 → 503 明确提示（不回退内存映射）"""
        with patch.object(redis_runtime, 'is_available', return_value=False):
            response = self.dispatch()

        self.assertEqual(response.status_code, 503)
        self.session.refresh_from_db()
        self.assertIsNone(self.session.agent_id)

    def test_dispatch_stopped_session_400(self):
        stopped = self.create_session('已停止', status='stopped')

        response = self.dispatch(session_id=stopped.id)

        self.assertEqual(response.status_code, 400)

    def test_repeat_dispatch_same_session_is_idempotent(self):
        """API-7 幂等：映射已属本会话时重复提交返回既有分配"""
        self.redis.set(f'agent:{self.agent.id}:session', str(self.session.id))
        self.redis.set(f'session:{self.session.id}', str(self.agent.id))

        response = self.dispatch()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['data'].get('reused'))


class AgentRecordSessionLifecycleTest(AgentApiTestCase):
    def setUp(self):
        super().setUp()
        self.agent, self.token = self.create_agent(status='online')

    def create_session_via_api(self, name='Agent 录制', agent_id=None, host='https://example.com'):
        payload = {'operation_id': _op(), 'name': name, 'host': host}
        if agent_id is not None:
            payload['agent'] = agent_id
        return self.client.post(
            f'/api/v1/ui/projects/{self.project.id}/record-sessions/', payload, format='json')

    @patch.object(agent_channel, 'send_command', return_value=11)
    def test_create_session_with_agent_skips_local_browser(self, send_command):
        """scope-3：创建时可选 agent → 校验并写 session.agent，不启本地浏览器"""
        with patch.object(recorder_views.recorder_service, 'start_session') as start_local:
            response = self.create_session_via_api(agent_id=self.agent.id)

        self.assertEqual(response.status_code, 201)
        start_local.assert_not_called()
        session = RecordSession.objects.get(id=response.data['data']['id'])
        self.assertEqual(session.agent_id, self.agent.id)
        self.assertEqual(session.status, 'recording')
        self.assertEqual(self.redis.get(f'agent:{self.agent.id}:session'), str(session.id))
        self.assertEqual(send_command.call_args.args[1], 'start_session')

    def test_create_session_with_foreign_agent_400(self):
        foreign, _ = self.create_agent(name='Agent-Foreign', project=self.other_project)

        response = self.create_session_via_api(agent_id=foreign.id)

        self.assertEqual(response.status_code, 400)
        self.assertFalse(RecordSession.objects.exists())

    def test_create_session_with_offline_agent_409_and_no_session(self):
        agent, _ = self.create_agent(name='Agent-Offline', status='offline',
                                     token='raw-token-off')

        response = self.create_session_via_api(agent_id=agent.id)

        self.assertEqual(response.status_code, 409)
        self.assertFalse(RecordSession.objects.exists())

    @patch.object(agent_channel, 'send_command', return_value=12)
    def test_stop_agent_session_sends_command_and_releases_mapping(self, send_command):
        session = self.create_session('Agent 会话', agent=self.agent)
        self.redis.set(f'agent:{self.agent.id}:session', str(session.id))
        self.redis.set(f'session:{session.id}', str(self.agent.id))

        response = self.client.post(
            f'/api/v1/ui/record-sessions/{session.id}/stop/', {}, format='json')

        self.assertEqual(response.status_code, 200)
        session.refresh_from_db()
        self.assertEqual(session.status, 'stopped')
        self.assertEqual(send_command.call_args.args[1], 'stop_session')
        self.assertEqual(send_command.call_args.args[2]['session_id'], session.id)
        self.assertIsNone(self.redis.get(f'agent:{self.agent.id}:session'))
        self.assertIsNone(self.redis.get(f'session:{session.id}'))
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.status, 'online')

    @patch.object(agent_channel, 'send_command', return_value=13)
    def test_delete_agent_session_sends_stop_command(self, send_command):
        session = self.create_session('Agent 会话', agent=self.agent)
        self.redis.set(f'agent:{self.agent.id}:session', str(session.id))
        self.redis.set(f'session:{session.id}', str(self.agent.id))

        response = self.client.delete(f'/api/v1/ui/record-sessions/{session.id}/')

        self.assertEqual(response.status_code, 200)
        self.assertFalse(RecordSession.objects.filter(id=session.id).exists())
        self.assertEqual(send_command.call_args.args[1], 'stop_session')
        self.assertIsNone(self.redis.get(f'agent:{self.agent.id}:session'))

    def test_persist_step_rejects_foreign_agent_session(self):
        """项目/Agent 隔离：非本 Agent 会话的步骤不落库"""
        other_agent, _ = self.create_agent(name='Agent-2', token='raw-token-2')
        session = self.create_session('他人会话', agent=other_agent)

        result = agent_service.persist_agent_step(
            self.agent, session.id, {'action': 'click', 'value': '#x'})

        self.assertIsNone(result)
        self.assertFalse(RecordStep.objects.filter(session=session).exists())


class AgentChannelMapTest(AgentApiTestCase):
    """Redis 运行态映射（US-AGENT-01 客户端封装 + 本 Story 双键 NX 口径）。"""

    def test_acquire_both_keys_and_release_roundtrip(self):
        self.assertTrue(agent_channel.acquire_session_map(11, 22))
        self.assertEqual(self.redis.get('agent:11:session'), '22')
        self.assertEqual(self.redis.get('session:22'), '11')
        self.assertTrue(0 < self.redis.ttl('agent:11:session') <= 3 * 60 * 60)

        agent_channel.release_session_map(11, 22)

        self.assertIsNone(self.redis.get('agent:11:session'))
        self.assertIsNone(self.redis.get('session:22'))

    def test_acquire_fails_when_agent_key_held(self):
        self.redis.set('agent:11:session', '99')
        self.assertFalse(agent_channel.acquire_session_map(11, 22))
        self.assertIsNone(self.redis.get('session:22'))

    def test_release_does_not_touch_foreign_mapping(self):
        self.redis.set('agent:11:session', '99')
        self.redis.set('session:99', '77')

        agent_channel.release_session_map(11, 22)

        self.assertEqual(self.redis.get('agent:11:session'), '99')
        self.assertEqual(self.redis.get('session:99'), '77')

    def test_occupied_session_id_and_touch(self):
        self.assertIsNone(agent_channel.occupied_session_id(11))
        self.redis.set('agent:11:session', '22')
        self.redis.set('session:22', '11', ex=60)
        self.assertEqual(agent_channel.occupied_session_id(11), 22)

        agent_channel.touch_session_map(11, 22)

        self.assertGreater(self.redis.ttl('session:22'), 60)

    def test_request_seq_is_monotonic(self):
        self.assertEqual(agent_channel.next_request_seq(11), 1)
        self.assertEqual(agent_channel.next_request_seq(11), 2)
        self.assertEqual(agent_channel.next_request_seq(12), 1)


class AgentStartupRecoveryTest(AgentApiTestCase):
    def test_recover_on_startup_keeps_agent_sessions_recording(self):
        """scope-3：启动恢复不得把 Agent recording 会话置 stopped"""
        agent, _ = self.create_agent()
        agent_session = self.create_session('Agent 会话', agent=agent)
        local_session = self.create_session('本地会话')

        with patch.object(executor, '_use_redis', return_value=False), \
                patch.object(executor, 'ensure_started'), \
                patch('apps.ui_auto.services.recorder_service.RecordSessionService.stop_session',
                      autospec=True) as stop_session:
            executor.recover_on_startup()

        stop_session.assert_called_once()
        self.assertEqual(stop_session.call_args.args[1], local_session.id)
        agent_session.refresh_from_db()
        self.assertEqual(agent_session.status, 'recording')
