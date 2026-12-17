from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.core.accounts import business_role, can_manage_business, is_supervisor, manages_project
from apps.core.models import AccountAudit, PlatformAccount, Project
from apps.core.permissions import user_can_access_project
from apps.core.serializers_nav import project_role
from apps.core.utils.platform import accessible_projects
from apps.test_mgmt.expert_sources import reads_restricted
from apps.test_mgmt.pm import Invalid, require_command_role
from apps.test_mgmt.pm_progress import TaskOwners, user_ref


class LegacyStaffBoundaries(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user('legacy-staff', is_staff=True, is_superuser=True)
        cls.other = User.objects.create_user('other-owner')
        cls.foreign = Project.objects.create(name='foreign', owner=cls.other)
        cls.owned = Project.objects.create(name='owned', owner=cls.staff)
        cls.member = Project.objects.create(name='member', owner=cls.other)
        cls.member.members.add(cls.staff)

    def test_unassigned_staff_has_only_owner_member_access(self):
        self.assertEqual(business_role(self.staff), PlatformAccount.Role.TESTER)
        self.assertFalse(is_supervisor(self.staff))
        self.assertEqual(set(accessible_projects(self.staff)), {self.owned, self.member})
        for project in (self.owned, self.member):
            self.assertTrue(user_can_access_project(self.staff, project))
            self.assertEqual(project_role(self.staff, project), 'member')
            self.assertFalse(can_manage_business(self.staff, project))
            self.assertFalse(manages_project(self.staff, project))
            self.assertFalse(reads_restricted(self.staff, project))
        self.assertFalse(user_can_access_project(self.staff, self.foreign))
        self.assertEqual(project_role(self.staff, self.foreign), '')
        self.assertNotIn(user_ref(self.staff.pk), TaskOwners(self.foreign, operator=self.staff).people)
        for kind, data in [('PROJECT_EDIT', {}), ('TASK_ACTION', {'action': 'verify'})]:
            with self.assertRaises(Invalid):
                require_command_role(self.staff, self.foreign, {'type': kind, 'data': data})

    def test_http_denies_global_access_and_management(self):
        self.client.force_login(self.staff)
        rows = self.client.get('/api/v1/ui/projects/', {'scope': 'accessible'}).json()['data']['results']
        self.assertEqual({row['id'] for row in rows}, {self.owned.pk, self.member.pk})
        self.assertTrue(all(row['can_manage'] and not row['can_download'] for row in rows))
        self.assertEqual(self.client.get(f'/api/v1/ui/projects/{self.foreign.pk}/meta/').status_code, 403)
        self.assertEqual(self.client.post('/api/v1/ui/projects/', {'name': 'staff-created'}, content_type='application/json').status_code, 200)
        self.assertEqual(self.client.put(f'/api/v1/ui/projects/{self.owned.pk}/', {'name': 'updated'}, content_type='application/json').status_code, 200)
        self.assertEqual(self.client.get('/api/v1/auth/me/').json()['data']['role'], 'tester')
        self.assertTrue(Project.objects.filter(name='staff-created').exists())
        self.assertEqual(Project.objects.get(pk=self.owned.pk).name, 'updated')

    def test_dry_run_lists_each_account_without_changes(self):
        second = User.objects.create_user('second-staff', is_staff=True)
        output = StringIO()
        call_command('migrate_legacy_staff', stdout=output)
        self.assertIn('DRY-RUN: 2 account(s)', output.getvalue())
        for user in (self.staff, second):
            self.assertIn(f'username={user.username}', output.getvalue())
        call_command('migrate_legacy_staff', username=self.staff.username, role='supervisor', stdout=StringIO())
        self.assertFalse(PlatformAccount.objects.exists())
        self.assertFalse(AccountAudit.objects.exists())

    def test_apply_requires_exact_account_and_role(self):
        for options in ({'apply': True}, {'apply': True, 'username': self.staff.username},
                        {'apply': True, 'role': 'supervisor'},
                        {'apply': True, 'username': 'missing', 'role': 'tester'}):
            with self.assertRaises(CommandError):
                call_command('migrate_legacy_staff', stdout=StringIO(), **options)
        self.assertFalse(PlatformAccount.objects.exists())
        self.assertFalse(AccountAudit.objects.exists())

    def test_explicit_supervisor_migration_authorizes_only_selected_account(self):
        second = User.objects.create_user('second-staff', is_staff=True)
        call_command('migrate_legacy_staff', username=self.staff.username, role='supervisor', apply=True, stdout=StringIO())
        migrated = User.objects.get(pk=self.staff.pk)
        self.assertTrue(is_supervisor(migrated))
        self.assertTrue(can_manage_business(migrated, self.foreign))
        self.assertTrue(user_can_access_project(migrated, self.foreign))
        self.assertFalse(is_supervisor(second))
        self.assertFalse(user_can_access_project(second, self.foreign))
        self.assertEqual(PlatformAccount.objects.count(), 1)
        audit = AccountAudit.objects.get()
        self.assertEqual((audit.target_id, audit.action, audit.detail['role']),
                         (migrated.pk, 'migrate_legacy_staff', 'supervisor'))
        self.assertIsNone(audit.detail['previous_role'])
        self.client.force_login(migrated)
        self.assertEqual(self.client.get(f'/api/v1/ui/projects/{self.foreign.pk}/meta/').status_code, 200)
        with self.assertRaises(CommandError):
            call_command('migrate_legacy_staff', username=migrated.username, role='tester', apply=True, stdout=StringIO())
        self.assertEqual(AccountAudit.objects.count(), 1)

    def test_explicit_tester_migration_does_not_grant_management(self):
        call_command('migrate_legacy_staff', username=self.staff.username, role='tester', apply=True, stdout=StringIO())
        migrated = User.objects.get(pk=self.staff.pk)
        self.assertFalse(is_supervisor(migrated))
        self.assertFalse(user_can_access_project(migrated, self.foreign))
        self.assertTrue(user_can_access_project(migrated, self.owned))
        self.assertFalse(can_manage_business(migrated, self.owned))
        self.assertTrue(migrated.is_staff)
        self.assertTrue(migrated.is_superuser)
        self.assertEqual(AccountAudit.objects.get().detail['role'], 'tester')

    def test_audit_failure_rolls_back_role_assignment(self):
        with patch('apps.core.management.commands.migrate_legacy_staff.AccountAudit.objects.create',
                   side_effect=RuntimeError('audit unavailable')):
            with self.assertRaises(RuntimeError):
                call_command('migrate_legacy_staff', username=self.staff.username,
                             role='supervisor', apply=True, stdout=StringIO())
        self.assertFalse(PlatformAccount.objects.exists())
        self.assertFalse(AccountAudit.objects.exists())
