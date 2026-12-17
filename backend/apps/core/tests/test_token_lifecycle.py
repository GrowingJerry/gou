"""#53 Token 生命周期：执行临时 Token 短有效期（任务超时+缓冲）、run 绑定、
按 run 即时吊销、过期拒访；长期 Token（客户端下载/项目初始化）口径不变。"""
from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.core.models import ApiToken, Project
from apps.core.token_service import (
    generate_token, revoke_tokens_by_run, verify_token,
)


def _latest_token():
    return ApiToken.objects.order_by('-id').first()


class RunTokenTTLTest(TestCase):
    """deactivate_existing=False 的执行临时 Token：有效期 = 任务超时 + 30 分钟缓冲。"""

    def setUp(self):
        self.user = User.objects.create_user(username='u', password='p')
        self.project = Project.objects.create(name='P', owner=self.user)

    def test_run_token_ttl_is_timeout_plus_buffer(self):
        with override_settings(EXECUTION_TIMEOUT_MINUTES=30):
            generate_token(self.project.id, subsystem='ui',
                           deactivate_existing=False, run_id=7)
        token = _latest_token()
        now = timezone.now()
        self.assertEqual(token.run_id, 7)
        self.assertGreaterEqual(token.expired_at, now + timedelta(minutes=59))
        self.assertLessEqual(token.expired_at, now + timedelta(minutes=61))

    def test_run_token_ttl_follows_timeout_setting(self):
        """任务超时配置加大时，临时 Token 有效期同步跟随（防长任务中途过期）"""
        with override_settings(EXECUTION_TIMEOUT_MINUTES=120):
            generate_token(self.project.id, subsystem='ui', deactivate_existing=False)
        token = _latest_token()
        now = timezone.now()
        self.assertGreaterEqual(token.expired_at, now + timedelta(minutes=149))
        self.assertLessEqual(token.expired_at, now + timedelta(minutes=151))

    def test_run_token_does_not_deactivate_long_lived(self):
        """临时 Token 签发不滚动吊销已下发的长期 Token（既有口径保持）"""
        raw_long = generate_token(self.project.id, subsystem='ui')
        generate_token(self.project.id, subsystem='ui',
                       deactivate_existing=False, run_id=7)
        self.assertIsNotNone(verify_token(raw_long))

    def test_long_lived_token_keeps_90_days_and_unbound(self):
        """长期 Token（deactivate_existing=True 默认）：90 天、不绑定 run"""
        generate_token(self.project.id, subsystem='ui')
        token = _latest_token()
        now = timezone.now()
        self.assertIsNone(token.run_id)
        self.assertGreaterEqual(token.expired_at, now + timedelta(days=89))
        self.assertLessEqual(token.expired_at, now + timedelta(days=91))


class RevokeTokensByRunTest(TestCase):
    """revoke_tokens_by_run：只吊销绑定该 run 的活跃 Token。"""

    def setUp(self):
        self.user = User.objects.create_user(username='u', password='p')
        self.project = Project.objects.create(name='P', owner=self.user)

    def test_revokes_only_bound_run_tokens(self):
        raw_long = generate_token(self.project.id, subsystem='ui')
        raw_a = generate_token(self.project.id, subsystem='ui',
                               deactivate_existing=False, run_id=100)
        raw_b = generate_token(self.project.id, subsystem='ui',
                               deactivate_existing=False, run_id=200)
        count = revoke_tokens_by_run(100)
        self.assertEqual(count, 1)
        self.assertIsNone(verify_token(raw_a))
        self.assertIsNotNone(verify_token(raw_b))    # 其他 run 不受影响
        self.assertIsNotNone(verify_token(raw_long))  # 长期 Token 不受影响

    def test_revoke_unknown_run_returns_zero(self):
        self.assertEqual(revoke_tokens_by_run(99999), 0)

    def test_revoke_idempotent(self):
        generate_token(self.project.id, subsystem='ui',
                       deactivate_existing=False, run_id=100)
        self.assertEqual(revoke_tokens_by_run(100), 1)
        self.assertEqual(revoke_tokens_by_run(100), 0)  # 已吊销不重复计数


class VerifyTokenExpiryTest(TestCase):
    """过期 Token 拒访（verify_token 既有口径 + 短有效期生效后的自然收口）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='u', password='p')
        self.project = Project.objects.create(name='P', owner=self.user)

    def test_expired_token_rejected(self):
        raw = generate_token(self.project.id, subsystem='ui',
                             deactivate_existing=False, run_id=100)
        ApiToken.objects.filter(run_id=100).update(
            expired_at=timezone.now() - timedelta(minutes=1))
        self.assertIsNone(verify_token(raw))

    def test_inactive_token_rejected(self):
        raw = generate_token(self.project.id, subsystem='ui',
                             deactivate_existing=False, run_id=100)
        ApiToken.objects.filter(run_id=100).update(is_active=False)
        self.assertIsNone(verify_token(raw))
