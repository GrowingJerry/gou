import io
import secrets
from unittest.mock import patch

from django.contrib.auth import authenticate
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import Client, TestCase, override_settings

from apps.core.models import AccountAudit, PlatformAccount, Project

USERS = '/api/v1/auth/users/'
ME = '/api/v1/auth/me/'
LOGIN = '/api/v1/auth/login/'


def provision(password, *args):
    output = io.StringIO()
    with patch('sys.stdin', io.StringIO(password + '\n')):
        call_command('provision_platform_admin', '--password-stdin', *args, stdout=output)
    return output.getvalue()


class ProvisionAdminTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_no_implicit_privilege_for_username_or_staff(self):
        user = User.objects.create_user('admin', is_staff=True, is_superuser=True)
        self.client.force_login(user)
        self.assertIs(self.client.get(ME).json()['data']['can_manage_users'], False)
        self.assertEqual(self.client.get(USERS).status_code, 403)

    def test_existing_account_requires_explicit_matching_identity_and_password(self):
        password = secrets.token_urlsafe(24)
        user = User.objects.create_user('admin', password=password)
        project = Project.objects.create(name='验收样本', owner=user)
        for args, supplied in [((), password), (('--adopt-user-id', str(user.pk + 10)), password),
                               (('--adopt-user-id', str(user.pk)), 'wrong')]:
            with self.assertRaises(CommandError):
                provision(supplied, *args)
        self.client.force_login(user)
        self.assertIs(self.client.get(ME).json()['data']['can_manage_users'], False)
        provision(password, '--adopt-user-id', str(user.pk))
        self.assertEqual(project.owner_id, User.objects.get(username='admin').pk)
        self.assertEqual(self.client.get(ME).status_code, 403)  # 旧会话不能继承新增权限
        self.assertTrue(self.client.login(username='admin', password=password))
        self.assertIs(self.client.get(ME).json()['data']['can_manage_users'], True)
        self.assertFalse(User.objects.get(pk=user.pk).is_staff)

    def test_repeat_cannot_change_fixed_password(self):
        password, other = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        self.assertNotIn(password, provision(password))
        provision(other)
        self.assertTrue(self.client.login(username='admin', password=password))
        self.assertIsNone(authenticate(username='admin', password=other))
        self.assertEqual(User.objects.filter(username='admin').count(), 1)

    def test_weak_password_is_opt_in_and_only_accepted_for_loopback_configuration(self):
        with self.assertRaises(CommandError):
            provision('weak')
        with self.settings(ALLOWED_HOSTS=['localhost', 'qa.example.test']), self.assertRaises(CommandError):
            provision('weak', '--local-demo')
        with self.settings(ALLOWED_HOSTS=['localhost', '127.0.0.1']):
            provision('weak', '--local-demo')
            c = Client(HTTP_HOST='localhost')
            self.assertEqual(c.post(LOGIN, {'username': 'admin', 'password': 'weak'}, content_type='application/json').status_code, 200)
            self.assertEqual(c.get(USERS).status_code, 200)
        with self.settings(ALLOWED_HOSTS=['localhost', 'qa.example.test']):
            self.assertNotEqual(c.get(USERS).status_code, 200)
            self.assertNotEqual(c.post(LOGIN, {'username': 'admin', 'password': 'weak'}, content_type='application/json').status_code, 200)


class ProvisionTestAccountsTests(TestCase):
    def provision(self, passwords=''):
        output = io.StringIO()
        with patch('sys.stdin', io.StringIO(passwords)):
            call_command('provision_test_accounts', supervisor='audit-lead', tester='audit-tester',
                         password_stdin=True, stdout=output)
        return output.getvalue()

    def test_roles_login_and_repeat_preserve_passwords(self):
        from apps.core.accounts import manages_project
        from apps.test_mgmt.pm import actor
        passwords = [secrets.token_urlsafe(24), secrets.token_urlsafe(24)]
        output = self.provision('\n'.join(passwords))
        hashes = list(User.objects.order_by('username').values_list('password', flat=True))
        self.provision()
        self.assertEqual(hashes, list(User.objects.order_by('username').values_list('password', flat=True)))
        lead, tester = [User.objects.get(username=n) for n in ('audit-lead', 'audit-tester')]
        project = Project.objects.create(name='隔离角色验证', owner=lead)
        project.members.add(tester)
        for user, password, role in zip((lead, tester), passwords, ('supervisor', 'tester')):
            self.assertNotIn(password, output)
            self.assertEqual(user.platform_account.role, role)
            self.assertFalse(user.is_staff or user.is_superuser or user.platform_account.is_fixed_admin)
            self.assertIsNotNone(authenticate(username=user.username, password=password))
        self.assertTrue(manages_project(lead, project))
        self.assertFalse(manages_project(tester, project))
        self.assertEqual(actor(lead, project)['role'], 'SUPERVISOR')
        self.assertEqual(actor(tester, project)['role'], 'TESTER')

    def test_provisioned_roles_complete_review_reject_and_resubmit(self):
        from uuid import uuid4
        from apps.test_mgmt.pm import Invalid, state_of, write
        self.provision('\n'.join(secrets.token_urlsafe(24) for _ in range(2)))
        lead, tester = [User.objects.get(username=n) for n in ('audit-lead', 'audit-tester')]
        project = Project.objects.create(name='隔离审核闭环', owner=lead)
        project.members.add(tester)

        def command(user, kind, data):
            current = Project.objects.get(pk=project.pk)
            return write(user, {'id': str(uuid4()), 'type': kind, 'data': data,
                               'projectId': str(project.pk), 'expectedRevision': state_of(current)[1]}, None)

        command(lead, 'TASK_CREATE', {'title': '测试交付', 'ownerId': f'user-{tester.pk}'})
        task = state_of(Project.objects.get(pk=project.pk))[0]['tasks'][-1]
        command(tester, 'TASK_ACTION', {'id': task['id'], 'action': 'submit', 'evidence': '隔离成果'})
        with self.assertRaises(Invalid):
            command(tester, 'TASK_ACTION', {'id': task['id'], 'action': 'verify', 'conclusion': '自行审核'})
        command(lead, 'TASK_ACTION', {'id': task['id'], 'action': 'reject', 'conclusion': '补齐成果'})
        self.assertEqual(state_of(Project.objects.get(pk=project.pk))[0]['tasks'][-1]['status'], 'IN_PROGRESS')
        command(tester, 'TASK_ACTION', {'id': task['id'], 'action': 'submit', 'evidence': '补齐后的隔离成果'})
        command(lead, 'TASK_ACTION', {'id': task['id'], 'action': 'verify', 'conclusion': '独立审核通过'})
        self.assertEqual(state_of(Project.objects.get(pk=project.pk))[0]['tasks'][-1]['status'], 'DONE')

    def test_conflict_rolls_back_and_does_not_adopt_existing_user(self):
        existing = User.objects.create_user('audit-tester', password=secrets.token_urlsafe(24))
        original = existing.password
        with self.assertRaises(CommandError):
            self.provision(secrets.token_urlsafe(24))
        self.assertFalse(User.objects.filter(username='audit-lead').exists())
        existing.refresh_from_db()
        self.assertEqual(original, existing.password)
        self.assertFalse(hasattr(existing, 'platform_account'))

    def test_invalid_password_rolls_back_both_accounts(self):
        with self.assertRaises(CommandError):
            self.provision(secrets.token_urlsafe(24) + '\nweak')
        self.assertEqual(User.objects.count(), 0)

    def test_command_skips_startup_recovery(self):
        from apps.ui_auto.apps import _MAINTENANCE_COMMANDS
        self.assertIn('provision_test_accounts', _MAINTENANCE_COMMANDS)


class AccountManagementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.password = secrets.token_urlsafe(24)
        provision(cls.password)
        cls.admin = User.objects.get(username='admin')

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.admin)

    def create(self, name='测试用户', role='tester', **extra):
        return self.client.post(USERS, {'username': name, 'password': self.password, 'role': role} | extra,
                                content_type='application/json')

    def test_malformed_login_or_account_body_returns_validation_error_without_changing_session(self):
        guest = Client()
        for body in (b'[]', b'null', b'\xff', b'{"username":"admin","password":["invalid"]}'):
            with self.subTest(body=body):
                self.assertEqual(guest.post(LOGIN, body, content_type='application/json').status_code, 400)
        self.assertEqual(guest.get(ME).status_code, 403)
        for body in (b'[]', b'null', b'\xff'):
            self.assertEqual(self.client.post(USERS, body, content_type='application/json').status_code, 400)
        self.assertEqual(User.objects.count(), 1)

    def test_two_roles_do_not_grant_management_or_staff_or_disclose_password(self):
        for role in ['supervisor', 'tester']:
            response = self.create(role, role)
            self.assertEqual(response.status_code, 201)
            data = response.json()['data']
            self.assertEqual((data['role'], data['is_fixed_admin']), (role, False))
            person = User.objects.get(pk=data['id'])
            self.assertFalse(person.is_staff or person.is_superuser)
            self.assertNotEqual(person.password, self.password)
            other = Client()
            logged = other.post(LOGIN, {'username': role, 'password': self.password}, content_type='application/json')
            for actual in (logged.json()['data'], other.get(ME).json()['data']):
                self.assertEqual(actual['role'], role)
                self.assertIs(actual['can_manage_users'], False)
            self.assertEqual(other.get(USERS).status_code, 403)
            self.assertEqual(other.post(USERS, {'role': 'supervisor'}, content_type='application/json').status_code, 403)
            self.assertEqual(other.delete(f'{USERS}{self.admin.pk}/').status_code, 403)
        rows = self.client.get(USERS).json()['data']['results']
        self.assertEqual({u['username'] for u in rows}, {'admin', 'supervisor', 'tester'})
        self.assertTrue(next(u['is_fixed_admin'] for u in rows if u['username'] == 'admin'))
        self.assertTrue(all(set(u) == {'id', 'username', 'email', 'role', 'is_fixed_admin',
                                       'is_active', 'last_login'} for u in rows))

    def test_delete_revokes_session_and_login_without_deleting_projects_or_reusing_name(self):
        uid = self.create(role='supervisor').json()['data']['id']
        project = Project.objects.create(name='保留工作记录', owner_id=uid)
        old_session = Client()
        self.assertTrue(old_session.login(username='测试用户', password=self.password))
        self.assertEqual(self.client.delete(f'{USERS}{uid}/').status_code, 200)
        self.assertEqual(old_session.get(ME).status_code, 403)
        self.assertIsNone(authenticate(username='测试用户', password=self.password))
        self.assertEqual(Project.objects.get(pk=project.pk).owner_id, uid)
        self.assertFalse(User.objects.get(pk=uid).has_usable_password())
        self.assertNotIn(uid, [u['id'] for u in self.client.get(USERS).json()['data']['results']])
        self.assertEqual(self.client.delete(f'{USERS}{uid}/').status_code, 404)
        self.assertEqual(self.create().status_code, 409)

    def test_fixed_admin_and_routes_immutable_including_django_admin(self):
        record = f'{USERS}{self.admin.pk}/'
        for method in ['put', 'post']:
            self.assertEqual(getattr(self.client, method)(record, {'role': 'tester'}, content_type='application/json').status_code, 405)
        self.assertEqual(self.client.patch(record, {'role': 'tester'}, content_type='application/json').status_code, 403)
        self.assertEqual(self.client.delete(record).status_code, 403)
        self.assertEqual(self.create('ＡＤＭＩＮ').status_code, 409)
        self.assertEqual(self.create('ADMIN').status_code, 409)
        self.assertEqual(self.client.post(USERS, {'username': 'foo', 'password': self.password, 'role': 'administrator'}, content_type='application/json').status_code, 400)
        self.assertEqual(self.create(is_staff=True).status_code, 400)
        self.assertTrue(self.admin.check_password(self.password))
        legacy_staff = User.objects.create_user('old-staff', is_staff=True, is_superuser=True)
        self.client.force_login(legacy_staff)
        self.assertEqual(self.client.get(USERS).status_code, 403)
        for path in ['/admin/auth/user/add/', f'/admin/auth/user/{self.admin.pk}/change/', f'/admin/auth/user/{self.admin.pk}/password/', '/admin/auth/group/add/']:
            self.assertIn(self.client.get(path).status_code, [403, 404], path)

    @override_settings(ALLOW_REGISTER=True)
    def test_anonymous_denied_even_with_old_registration_flag_and_csrf_required(self):
        other = Client(enforce_csrf_checks=True)
        self.assertEqual(other.get(USERS).status_code, 403)
        self.assertEqual(Client().post('/api/v1/auth/register/', {'username': 'outside', 'password': self.password}, content_type='application/json').status_code, 403)
        other.force_login(self.admin)
        self.assertEqual(other.post(USERS, {'username': 'csrf'}, content_type='application/json').status_code, 403)
        self.assertEqual(other.delete(f'{USERS}{self.admin.pk}/').status_code, 403)
        csrf = other.get('/api/v1/auth/csrf/').json()['data']['csrfToken']
        response = other.post(USERS, {'username': 'csrf-ok', 'password': self.password, 'role': 'tester'},
                              content_type='application/json', HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(response.status_code, 201)

    def test_rejects_invalid_shapes_and_weak_password_without_creating_a_partial_user(self):
        for body in [b'{', b'[]', b'null', b'{}']:
            self.assertEqual(self.client.post(USERS, body, content_type='application/json').status_code, 400)
        for values in [{'password': ''}, {'password': 'abc'}, {'role': []}, {'username': 'a' * 151}, {'username': 'x y'}, {'username': None}]:
            with self.subTest(values=values):
                self.assertEqual(self.create(**values).status_code, 400)
        self.assertEqual(User.objects.count(), 1)

    def test_supervisor_can_reset_tester_but_not_another_supervisor(self):
        tester = User.objects.get(pk=self.create('reset-tester', 'tester').json()['data']['id'])
        lead = User.objects.get(pk=self.create('reset-lead', 'supervisor').json()['data']['id'])
        supervisor_client = Client()
        self.assertTrue(supervisor_client.login(username='reset-lead', password=self.password))
        response = supervisor_client.post(f'{USERS}{tester.pk}/reset-password/', {},
                                          content_type='application/json')
        self.assertEqual(response.status_code, 200)
        temporary = response.json()['data']['temporary_password']
        self.assertTrue(Client().login(username='reset-tester', password=temporary))
        self.assertEqual(supervisor_client.post(f'{USERS}{lead.pk}/reset-password/', {},
                                                content_type='application/json').status_code, 403)
        self.assertEqual(self.client.post(f'{USERS}{lead.pk}/reset-password/', {},
                                          content_type='application/json').status_code, 200)
        self.assertTrue(AccountAudit.objects.filter(action='reset-password').exists())

    def test_fixed_admin_updates_email_role_and_toggle_active(self):
        target = User.objects.get(pk=self.create('editable', 'tester').json()['data']['id'])
        response = self.client.patch(f'{USERS}{target.pk}/',
                                     {'email': 'tester@example.test', 'role': 'supervisor'},
                                     content_type='application/json')
        self.assertEqual(response.status_code, 200)
        target.refresh_from_db()
        self.assertEqual(target.email, 'tester@example.test')
        self.assertEqual(target.platform_account.role, 'supervisor')
        Project.objects.create(name='负责人项目', owner=target)
        self.assertEqual(self.client.patch(f'{USERS}{target.pk}/', {'role': 'tester'},
                                           content_type='application/json').status_code, 400)
        self.assertEqual(self.client.post(f'{USERS}{target.pk}/toggle-active/', {'is_active': False},
                                          content_type='application/json').status_code, 409)
        other = User.objects.get(pk=self.create('disable-me', 'tester').json()['data']['id'])
        self.assertEqual(self.client.post(f'{USERS}{other.pk}/toggle-active/', {'is_active': False},
                                          content_type='application/json').status_code, 200)
        self.assertFalse(Client().login(username='disable-me', password=self.password))
        self.assertEqual(self.client.post(f'{USERS}{other.pk}/toggle-active/', {'is_active': True},
                                          content_type='application/json').status_code, 200)
        self.assertTrue(Client().login(username='disable-me', password=self.password))

    def test_user_can_change_own_password(self):
        User.objects.get(pk=self.create('self-change', 'tester').json()['data']['id'])
        client = Client()
        self.assertTrue(client.login(username='self-change', password=self.password))
        new_password = secrets.token_urlsafe(24)
        self.assertEqual(client.post('/api/v1/auth/change-password/',
                                     {'old_password': 'wrong', 'new_password': new_password},
                                     content_type='application/json').status_code, 400)
        self.assertEqual(client.post('/api/v1/auth/change-password/',
                                     {'old_password': self.password, 'new_password': new_password},
                                     content_type='application/json').status_code, 200)
        self.assertIsNone(authenticate(username='self-change', password=self.password))
        self.assertIsNotNone(authenticate(username='self-change', password=new_password))
        self.assertTrue(AccountAudit.objects.filter(action='change-password').exists())
