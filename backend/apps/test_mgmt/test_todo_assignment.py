import secrets
from django.core import mail
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.core.models import PlatformAccount, Project
from apps.test_mgmt.models import ActivityLog, TodoItem, WorkLog


@override_settings(CACHES={'default': {
    'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
    'LOCATION': 'account-handoff-test',
}})
class AccountHandoff(TestCase):
    def call(self, client, method, path, body=None, expected=200, **headers):
        if method == 'get':
            response = client.get(path)
        else:
            csrf = client.get('/api/v1/auth/csrf/').json()['data']['csrfToken']
            response = getattr(client, method)(path, body, content_type='application/json',
                                               headers={'X-CSRFToken': csrf, **headers})
        self.assertEqual(response.status_code, expected, f'{method} {path}: {response.status_code}')
        if expected < 400:
            return response.json()['data']

    def login(self, client, name, password):
        self.call(client, 'post', '/api/v1/auth/login/', {'username': name, 'password': password})
        self.assertEqual(self.call(client, 'get', '/api/v1/auth/me/')['username'], name)

    def test_disabled_member_task_handoff_preserves_authorship(self):
        from apps.core.models import AccountAudit
        from apps.core.tests.test_account_management import provision

        admin_password, lead_password, member_password = (secrets.token_urlsafe(24) for _ in range(3))
        provision(admin_password)
        lead = User.objects.create_user('handoff-lead', password=lead_password)
        author = User.objects.create_user('handoff-member', password=member_password)
        PlatformAccount.objects.create(user=lead, role='supervisor')
        PlatformAccount.objects.create(user=author, role='tester')
        project = Project.objects.create(owner=lead, name='离岗交接验收')
        project.members.add(author)
        member, supervisor, admin = (Client(enforce_csrf_checks=True) for _ in range(3))
        self.login(member, author.username, member_password)
        self.login(supervisor, lead.username, lead_password)
        self.login(admin, 'admin', admin_password)
        base = f'/api/v1/mgmt/{project.pk}/'
        todo = TodoItem.objects.create(project=project, owner=author, created_by=author, title='离岗交接验收')
        task_id = todo.pk
        task_path = f'{base}todos/{task_id}/'
        self.assertEqual(todo.owner_id, author.pk)
        entry = self.call(member, 'post', base + 'work-logs/', {
            'task_id': task_id, 'stage': 'project', 'work_date': timezone.localdate().isoformat(),
            'content': '已完成交接前检查', 'outcome': '保留成员署名',
        }, expected=201, **{'Idempotency-Key': str(uuid4())})
        entry_path = f"{base}work-logs/{entry['id']}/"
        fields = ('id', 'person_id', 'person', 'task_id', 'content', 'outcome', 'created_at', 'updated_at')
        signed = {key: entry[key] for key in fields}
        self.assertEqual((signed['person_id'], signed['task_id']), (author.pk, task_id))
        creation = ActivityLog.objects.filter(project=project, module='work-logs', action='create', target=str(entry['id']))
        audit_before = creation.values().get()
        self.assertEqual(audit_before['actor_id'], author.pk)

        toggle = f'/api/v1/auth/users/{author.pk}/toggle-active/'
        self.assertIs(self.call(admin, 'post', toggle, {'is_active': False})['is_active'], False)
        self.call(member, 'get', '/api/v1/auth/me/', expected=403)
        self.assertEqual(self.call(supervisor, 'get', task_path)['owner_id'], author.pk)
        with self.captureOnCommitCallbacks(execute=True):
            moved = self.call(supervisor, 'patch', task_path, {'owner_id': lead.pk})
        self.assertEqual((moved['id'], moved['owner_id']), (task_id, lead.pk))
        self.assertEqual(self.call(supervisor, 'post', base + 'actions/complete/', {'id': task_id})['status'], 'done')

        def check_handoff():
            current = self.call(supervisor, 'get', task_path)
            self.assertEqual((current['id'], current['owner_id'], current['status']), (task_id, lead.pk, 'done'))
            self.assertEqual(TodoItem.objects.get(pk=task_id).created_by_id, author.pk)
            history = self.call(supervisor, 'get', entry_path)
            self.assertEqual({key: history[key] for key in fields}, signed)
            self.assertEqual(creation.values().get(), audit_before)

        check_handoff()
        self.assertIs(self.call(admin, 'post', toggle, {'is_active': True})['is_active'], True)
        self.call(member, 'get', '/api/v1/auth/me/', expected=403)
        self.login(member, author.username, member_password)
        check_handoff()
        self.assertEqual(list(AccountAudit.objects.filter(target=author, actor__username='admin').order_by('pk')
                              .values_list('action', flat=True)), ['disable', 'enable'])


class TodoAssignment(TestCase):
    """待办以工作记录为来源，主管负责转派。"""

    def setUp(self):
        self.supervisor = User.objects.create_user('todo-supervisor', password='x' * 20)
        PlatformAccount.objects.create(user=self.supervisor, role='supervisor')
        self.a = User.objects.create_user('todo-a', password='x' * 20, email='a@example.test')
        self.b = User.objects.create_user('todo-b', password='x' * 20, email='b@example.test')
        self.outsider = User.objects.create_user('todo-c', password='x' * 20, email='c@example.test')
        for person in (self.a, self.b, self.outsider):
            PlatformAccount.objects.create(user=person, role='tester')
        self.project = Project.objects.create(owner=self.supervisor, name='待办分派')
        self.project.members.add(self.a, self.b)

    def url(self, tail=''):
        return f'/api/v1/mgmt/{self.project.pk}/todos/{tail}'

    def test_supervisor_transfers_existing_task_without_email(self):
        self.client.force_login(self.supervisor)
        todo = TodoItem.objects.create(project=self.project, owner=self.a, title='回归复测')
        WorkLog.objects.create(project=self.project, task=todo, created_by=self.a, request_key=uuid4(),
                               stage='project', work_date=timezone.localdate(), content='复测记录')
        with self.captureOnCommitCallbacks(execute=True):
            moved = self.client.patch(
                self.url(f'{todo.pk}/'), {'owner_id': self.b.pk},
                content_type='application/json',
            )
        self.assertEqual(moved.status_code, 200, moved.content[:400])
        todo.refresh_from_db()
        self.assertEqual(todo.owner_id, self.b.pk)
        self.assertFalse(mail.outbox)

    def test_peer_records_review_boundary_and_other_project(self):
        from apps.api_test.models import ApiEnvironment
        from apps.test_mgmt.models import WorkLog
        from django.utils import timezone
        from uuid import uuid4

        self.client.force_login(self.a)
        base = f'/api/v1/mgmt/{self.project.pk}/'
        sample = uuid4().hex
        env = ApiEnvironment.objects.create(project=self.project, name='QA', base_url='https://qa.example.test',
                                             variables={'region': 'test', 'api_key': sample})
        path = f'{base}environments/{env.pk}/'
        for response in (self.client.get(path), self.client.patch(path, {'variables': {'region': 'new'}},
                                                                   content_type='application/json')):
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(sample, response.content.decode())
        env.refresh_from_db()
        self.assertEqual(env.variables['api_key'], sample)
        log = WorkLog.objects.create(project=self.project, created_by=self.b, content='peer', stage='system',
                                     work_date=timezone.localdate(), request_key=uuid4())
        self.assertEqual(self.client.get(f'{base}work-logs/{log.pk}/').status_code, 200)
        todo = TodoItem.objects.create(project=self.project, owner=self.a, title='review', payload={'requires_review': True})
        self.assertEqual(self.client.post(f'{base}actions/complete/', {'id': todo.pk, 'review_note': 'ok'},
                                          content_type='application/json').status_code, 403)
        other = Project.objects.create(owner=self.outsider, name='其他项目')
        self.assertEqual(self.client.post(f'/api/v1/mgmt/{other.pk}/todos/', {'title': '越界', 'owner_id': self.a.pk},
                                          content_type='application/json').status_code, 404)
        self.assertFalse(other.members.filter(pk=self.a.pk).exists())

    def test_direct_creation_cannot_create_todo_or_add_project_member(self):
        self.client.force_login(self.supervisor)
        for confirmed in (False, True):
            data = {'title': '临时支援', 'owner_id': self.outsider.pk, 'confirm_add_member': confirmed}
            with self.captureOnCommitCallbacks() as callbacks:
                self.assertEqual(self.client.post(self.url(), data, content_type='application/json').status_code, 409)
            self.assertFalse(callbacks)
        self.assertFalse(self.project.members.filter(pk=self.outsider.pk).exists())
        self.assertFalse(TodoItem.objects.exists())
        self.assertFalse(ActivityLog.objects.filter(module__in=['todos', 'project-members']).exists())

    def test_member_sees_only_worklog_backed_personal_todos(self):
        own = TodoItem.objects.create(project=self.project, owner=self.a, title='A 的待办')
        peer = TodoItem.objects.create(project=self.project, owner=self.b, title='B 的待办')
        TodoItem.objects.create(project=self.project, owner=self.a, title='没有来源')
        for task in (own, peer):
            WorkLog.objects.create(project=self.project, task=task, created_by=task.owner, request_key=uuid4(),
                                   stage='project', work_date=timezone.localdate(), content='办理记录')
        self.client.force_login(self.a)
        rows = self.client.get(self.url()).json()['data']
        self.assertEqual(rows['total'], 1)
        self.assertEqual(rows['results'][0]['id'], own.pk)
        self.assertEqual(rows['results'][0]['source_type'], 'worklog')
        self.assertFalse(rows['can_assign'])
        for data in ({'title': '无来源'}, {'title': '禁止自行派发', 'owner_id': self.a.pk}):
            self.assertEqual(self.client.post(self.url(), data, content_type='application/json').status_code, 409)
        self.assertEqual(self.client.patch(self.url(f'{own.pk}/'), {'owner_id': self.b.pk},
                                           content_type='application/json').status_code, 403)
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.get(self.url()).json()['data']['total'], 0)
        peer.status = 'review'
        peer.save()
        self.assertEqual([row['id'] for row in self.client.get(self.url()).json()['data']['results']], [peer.pk])
