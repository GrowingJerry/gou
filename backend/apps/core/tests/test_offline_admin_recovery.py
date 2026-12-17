import secrets
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command, CommandError
from django.test import TestCase

from apps.core.accounts import ADMIN_USERNAME
from apps.core.models import AccountAudit, PlatformAccount


class OfflineRecoveryTests(TestCase):
    def setUp(self):
        self.original = secrets.token_urlsafe(32) + 'A1!'
        self.replacement = secrets.token_urlsafe(32) + 'A1!'
        self.user = User.objects.create_user(ADMIN_USERNAME, password=self.original)
        self.account = PlatformAccount.objects.create(user=self.user, is_fixed_admin=True,
                                                     role=PlatformAccount.Role.SUPERVISOR)

    def recover(self, confirmation):
        output = StringIO()
        with patch('getpass.getpass', side_effect=[self.replacement, confirmation]):
            call_command('recover_platform_admin', reason='DRILL-01', stdout=output)
        return output.getvalue()

    def test_password_rotation_revokes_session_and_audits(self):
        self.client.force_login(self.user)
        self.assertNotIn(self.replacement, self.recover(self.replacement))
        self.user.refresh_from_db()
        self.account.refresh_from_db()
        self.assertTrue(self.user.check_password(self.replacement))
        self.assertFalse(self.user.check_password(self.original))
        self.assertEqual(self.account.session_version, 1)
        self.client.get('/api/v1/auth/me/')
        self.assertNotIn('_auth_user_id', self.client.session)
        audit = AccountAudit.objects.get(action='recover_fixed_admin', target=self.user)
        self.assertEqual(audit.detail, {'source': 'offline_management_command', 'reason': 'DRILL-01'})

    def test_mismatched_confirmation_preserves_credentials(self):
        with self.assertRaises(CommandError):
            self.recover(self.original)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.original))
        self.assertFalse(AccountAudit.objects.filter(action='recover_fixed_admin').exists())

    def test_audit_failure_rolls_back_rotation(self):
        with patch.object(AccountAudit.objects, 'create', side_effect=RuntimeError('audit unavailable')):
            with self.assertRaises(RuntimeError):
                self.recover(self.replacement)
        self.user.refresh_from_db()
        self.account.refresh_from_db()
        self.assertTrue(self.user.check_password(self.original))
        self.assertEqual(self.account.session_version, 0)
