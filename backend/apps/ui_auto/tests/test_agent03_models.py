"""US-AGENT-03 PBI-01：Agent / AgentBindCode 表与 RecordSession.agent 关联的模型约束。"""
import os
import shutil
import sys
import tempfile
from datetime import timedelta
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth.models import User
from django.db import IntegrityError
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.core.models import Project
from apps.ui_auto.models import Agent, AgentBindCode, RecordSession

# 项目创建信号会预建 clients/client_<id>/，重定向到临时目录并整目录清理（不污染 CLIENT_ROOT）
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_agent03_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class AgentModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='agentowner', password='12345')
        self.project = Project.objects.create(
            name='Agent 项目', owner=self.user, created_by=self.user)

    def test_agent_defaults(self):
        """默认口径：status=offline、mode=agent、无令牌、从未心跳、host_info 为空 dict"""
        agent = Agent.objects.create(project=self.project, user=self.user, name='Agent-1')

        self.assertEqual(agent.status, 'offline')
        self.assertEqual(agent.mode, 'agent')
        self.assertIsNone(agent.token_hash)
        self.assertIsNone(agent.token_expires_at)
        self.assertIsNone(agent.last_heartbeat_at)
        self.assertEqual(agent.host_info, {})
        self.assertIsNotNone(agent.created_at)
        self.assertIsNotNone(agent.updated_at)

    def test_token_and_host_info_persisted(self):
        """token_hash/token_expires_at/host_info 落库后可读回（host_info 保持 dict）"""
        expires_at = timezone.now() + timedelta(days=90)
        agent = Agent.objects.create(
            project=self.project, user=self.user, name='Agent-1',
            token_hash='a' * 64, token_expires_at=expires_at,
            host_info={'version': '1.0.0', 'os': 'Windows', 'browser': 'chromium',
                       'device_name': 'PC-01'})
        agent.refresh_from_db()

        self.assertEqual(agent.token_hash, 'a' * 64)
        self.assertEqual(agent.token_expires_at, expires_at)
        self.assertEqual(agent.host_info['device_name'], 'PC-01')

    def test_revoke_clears_token_hash_and_keeps_row(self):
        """吊销语义：清空 token_hash 后 Agent 记录保留，可与其它无令牌 Agent 共存"""
        revoked = Agent.objects.create(
            project=self.project, user=self.user, name='Agent-1',
            token_hash='b' * 64, token_expires_at=timezone.now())
        revoked.token_hash = None
        revoked.token_expires_at = None
        revoked.save()
        other = Agent.objects.create(project=self.project, user=self.user, name='Agent-2')

        self.assertIsNone(Agent.objects.get(pk=revoked.pk).token_hash)
        self.assertEqual(
            Agent.objects.filter(token_hash__isnull=True).count(), 2)
        self.assertIsNone(other.token_hash)

    def test_record_session_agent_nullable_for_existing_rows(self):
        """存量会话不回填：不传 agent 即可创建，读回 agent_id 为 NULL"""
        session = RecordSession.objects.create(project=self.project, name='存量会话')
        session.refresh_from_db()

        self.assertIsNone(session.agent_id)
        self.assertIsNone(session.agent)

    def test_agent_record_sessions_related_name(self):
        """RecordSession.agent 反向 related_name=record_sessions"""
        agent = Agent.objects.create(project=self.project, user=self.user, name='Agent-1')
        session = RecordSession.objects.create(
            project=self.project, name='Agent 会话', agent=agent)

        self.assertEqual(list(agent.record_sessions.all()), [session])
        self.assertEqual(session.agent_id, agent.id)

    def test_agent_delete_sets_session_agent_null(self):
        """删除 Agent 置空会话外键（SET_NULL）：会话本身保留"""
        agent = Agent.objects.create(project=self.project, user=self.user, name='Agent-1')
        session = RecordSession.objects.create(
            project=self.project, name='Agent 会话', agent=agent)

        agent.delete()

        session.refresh_from_db()
        self.assertIsNone(session.agent_id)
        self.assertEqual(RecordSession.objects.filter(pk=session.pk).count(), 1)

    def test_project_cascade_deletes_agent(self):
        """删除项目级联删除 Agent（project FK CASCADE）"""
        agent = Agent.objects.create(project=self.project, user=self.user, name='Agent-1')
        agent_id = agent.id

        self.project.delete()

        self.assertEqual(Agent.objects.filter(id=agent_id).count(), 0)

    def test_user_cascade_deletes_agent(self):
        """删除绑定用户级联删除 Agent（user FK CASCADE）"""
        owner = User.objects.create_user(username='agentbound', password='12345')
        agent = Agent.objects.create(project=self.project, user=owner, name='Agent-1')
        agent_id = agent.id

        owner.delete()

        self.assertEqual(Agent.objects.filter(id=agent_id).count(), 0)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class AgentBindCodeModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='agentowner', password='12345')
        self.project = Project.objects.create(
            name='Agent 项目', owner=self.user, created_by=self.user)

    def test_bind_code_defaults(self):
        """关联码初始未消费（consumed_at=NULL），created_by 记录生成者"""
        expires_at = timezone.now() + timedelta(minutes=30)
        code = AgentBindCode.objects.create(
            project=self.project, code_hash='c' * 64, expires_at=expires_at,
            created_by=self.user)

        self.assertIsNone(code.consumed_at)
        self.assertEqual(code.expires_at, expires_at)
        self.assertEqual(code.created_by_id, self.user.id)
        self.assertEqual(self.project.agent_bind_codes.get(pk=code.pk), code)

    def test_project_cascade_deletes_bind_code(self):
        """删除项目级联删除关联码（project FK CASCADE）"""
        code = AgentBindCode.objects.create(
            project=self.project, code_hash='d' * 64, expires_at=timezone.now())
        code_id = code.id

        self.project.delete()

        self.assertEqual(AgentBindCode.objects.filter(id=code_id).count(), 0)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class AgentUniqueConstraintTest(TransactionTestCase):
    """唯一约束验证（IntegrityError 会回滚事务，需 TransactionTestCase）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='agentowner', password='12345')
        self.project = Project.objects.create(
            name='Agent 项目', owner=self.user, created_by=self.user)

    def test_project_name_unique(self):
        """同项目内 Agent 名称唯一；不同项目同名可共存"""
        Agent.objects.create(project=self.project, user=self.user, name='Agent-1')
        with self.assertRaises(IntegrityError):
            Agent.objects.create(project=self.project, user=self.user, name='Agent-1')

        other_project = Project.objects.create(
            name='另一个项目', owner=self.user, created_by=self.user)
        Agent.objects.create(project=other_project, user=self.user, name='Agent-1')
        self.assertEqual(Agent.objects.filter(name='Agent-1').count(), 2)

    def test_token_hash_unique_when_set(self):
        """非空 token_hash 全表唯一（重复签发被拒）"""
        Agent.objects.create(
            project=self.project, user=self.user, name='Agent-1', token_hash='e' * 64)
        with self.assertRaises(IntegrityError):
            Agent.objects.create(
                project=self.project, user=self.user, name='Agent-2', token_hash='e' * 64)

    def test_bind_code_hash_unique(self):
        """code_hash 唯一（同一码不可重复入库）"""
        AgentBindCode.objects.create(
            project=self.project, code_hash='f' * 64, expires_at=timezone.now())
        with self.assertRaises(IntegrityError):
            AgentBindCode.objects.create(
                project=self.project, code_hash='f' * 64, expires_at=timezone.now())


class AgentStartupRecoverySkipTest(SimpleTestCase):
    """UI_AUTO_SKIP_STARTUP_RECOVERY=1 时 ready() 不跑启动恢复（迁移命令安全护栏）。"""

    @patch('apps.ui_auto.services.execution_queue.executor.recover_on_startup')
    def test_skip_env_var_skips_startup_recovery(self, recover_on_startup):
        with patch.dict(os.environ, {'UI_AUTO_SKIP_STARTUP_RECOVERY': '1'}), \
                patch.object(sys, 'argv', ['manage.py', 'makemigrations']):
            apps.get_app_config('ui_auto').ready()

        recover_on_startup.assert_not_called()

    @patch('apps.ui_auto.services.execution_queue.executor.recover_on_startup')
    def test_other_env_value_still_runs_startup_recovery(self, recover_on_startup):
        with patch.dict(os.environ, {'UI_AUTO_SKIP_STARTUP_RECOVERY': '0'}), \
                patch.object(sys, 'argv', ['manage.py', 'runserver']):
            apps.get_app_config('ui_auto').ready()

        recover_on_startup.assert_called_once_with()
