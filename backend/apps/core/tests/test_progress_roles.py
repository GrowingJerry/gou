from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.accounts import is_supervisor
from apps.core.models import PlatformAccount, Project
from apps.test_mgmt.models import ActivityLog, ReportArtifact, TestPlan, TodoItem


class ProgressRoleBoundaries(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner, cls.tester, cls.peer, cls.visitor = [User.objects.create_user(name) for name in ('lead', 'tester', 'peer', 'other-lead')]
        for person, role in ((cls.owner, 'supervisor'), (cls.tester, 'tester'), (cls.peer, 'tester'), (cls.visitor, 'supervisor')):
            PlatformAccount.objects.create(user=person, role=role)
        cls.project = Project.objects.create(name='shared', owner=cls.owner)
        cls.project.members.add(cls.tester, cls.peer)
        cls.mine = TodoItem.objects.create(project=cls.project, owner=cls.tester, title='mine')
        cls.other = TodoItem.objects.create(project=cls.project, owner=cls.peer, title='peer task')
        for u in (cls.peer, cls.tester):
            ActivityLog.objects.create(project=cls.project, actor=u, module='work-logs', action='create', target='1')

    def test_tester_can_create_project_without_gaining_supervisor_or_token_access(self):
        path = '/api/v1/ui/projects/'
        legacy = User.objects.create_user('legacy-unassigned')
        for person, name in ((self.tester, 'tester-created'), (legacy, 'legacy-created')):
            self.client.force_login(person)
            response = self.client.post(path, {'name': name}, content_type='application/json')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(Project.objects.get(name=name).owner_id, person.pk)
            self.assertFalse(is_supervisor(person))
        self.client.force_login(self.visitor)
        self.assertEqual(self.client.post(path, {'name': 'assigned'}, content_type='application/json').status_code, 200)
        self.assertEqual(Project.objects.get(name='assigned').owner_id, self.visitor.id)
        self.assertFalse(User.objects.get(pk=self.visitor.pk).is_staff)
        self.assertEqual(self.client.get('/api/v1/auth/users/').status_code, 403)

    def test_client_cannot_assign_or_reassign_the_project_owner(self):
        self.client.force_login(self.owner)
        base = '/api/v1/ui/projects/'
        for field in ('owner', 'owner_id', 'owner_username'):
            payload = {'name': '改派', field: self.tester.pk}
            self.assertEqual(self.client.post(base, payload, content_type='application/json').status_code, 400)
            self.assertEqual(self.client.put(f'{base}{self.project.pk}/', payload, content_type='application/json').status_code, 400)
        self.assertFalse(Project.objects.filter(name='改派').exists())

    def test_legacy_owner_not_treated_as_supervisor_or_manager(self):
        p = Project.objects.create(name='legacy', owner=self.tester)
        self.client.force_login(self.tester)
        meta = self.client.get(f'/api/v1/ui/projects/{p.pk}/meta/').json()['data']
        self.assertTrue(meta['can_manage'])
        self.assertFalse(meta['can_download'])
        self.assertEqual(self.client.put(f'/api/v1/ui/projects/{p.pk}/', {'name': 'changed'}, content_type='application/json').status_code, 200)
        self.assertEqual(self.client.post(f'/api/v1/mgmt/{p.pk}/collections/', {'name': 'member-created'}, content_type='application/json').status_code, 201)

    def test_project_environment_configuration_requires_supervisor(self):
        self.project.environments = ['https://qa.example.test']
        self.project.env_vars = {'https://qa.example.test': {'token': 'kept-secret'}}
        self.project.save(update_fields=['environments', 'env_vars'])
        self.client.force_login(self.tester)
        detail = f'/api/v1/ui/projects/{self.project.pk}/'
        changed = self.client.put(detail, {
            'name': 'renamed', 'environments': ['https://other.example.test'],
            'env_vars': {'https://other.example.test': {'token': 'changed'}},
        }, content_type='application/json')
        self.assertEqual(changed.status_code, 403)
        self.project.refresh_from_db()
        self.assertEqual(self.project.name, 'shared')
        self.assertEqual(self.project.environments, ['https://qa.example.test'])
        self.assertEqual(self.project.env_vars, {'https://qa.example.test': {'token': 'kept-secret'}})
        created = self.client.post('/api/v1/ui/projects/', {
            'name': 'blocked-config', 'environments': ['https://qa.example.test'],
        }, content_type='application/json')
        self.assertEqual(created.status_code, 403)
        self.assertFalse(Project.objects.filter(name='blocked-config').exists())

    def test_supervisor_progress_does_not_open_execution_or_other_accounts(self):
        base = f'/api/v1/mgmt/{self.project.pk}/'
        self.client.force_login(self.visitor)
        self.assertEqual(self.client.get(base + f'todos/{self.other.pk}/').status_code, 200)
        self.assertFalse(self.client.get(base + 'todos/', {'scope': 'progress'}).json()['data']['editable'])
        for path in ('actions/api/', 'actions/perf/', 'todos/'):
            self.assertNotIn(self.client.post(base + path, {'id': 1}, content_type='application/json').status_code, [200, 201])
        self.assertEqual(self.client.get(base + 'datasets/').status_code, 200)
        self.assertEqual(self.client.get('/api/v1/auth/users/').status_code, 403)

    def test_shared_project_plan_progress_is_personal_in_lists_details_and_snapshot(self):
        base = f'/api/v1/mgmt/{self.project.pk}/'
        mine = TestPlan.objects.create(project=self.project, name='我的计划', created_by=self.tester)
        peer = TestPlan.objects.create(project=self.project, name='同事的计划', created_by=self.peer)
        foreign_project = Project.objects.create(name='另一项目', owner=self.owner)
        foreign = TestPlan.objects.create(project=foreign_project, name='不同项目的计划', created_by=self.tester)
        def report(source, plan, author):
            return ReportArtifact.objects.create(project=self.project, source=source, name=source,
                                                 summary={'run_id': plan.pk, 'cases': []}, created_by=author)
        own_report = report('plan', mine, self.owner)  # 负责人执行汇总，不是计划归属人
        peer_report = report('plan', peer, self.tester)
        wrong_project = report('plan', foreign, self.tester)
        orphan = ReportArtifact.objects.create(project=self.project, source='plan', name='未知来源', created_by=self.tester)
        shared_asset = report('api', peer, self.owner)  # 非个人进度的项目测试报告仍按原授权读取
        def ids(path):
            result = self.client.get(base + path + '/').json()['data']
            self.assertEqual(result['total'], len(result['results']))
            return {r['id'] for r in result['results']}
        self.client.force_login(self.tester)
        self.assertEqual(ids('plans'), {mine.pk, peer.pk})
        for path in (base + 'plans/', base + f'reports/{own_report.pk}/', '/api/v1/mgmt/workspace/'):
            self.assertIn('no-store', self.client.get(path).get('Cache-Control', ''))
        self.assertEqual(ids('reports'), {own_report.pk, peer_report.pk, wrong_project.pk, orphan.pk, shared_asset.pk})
        snap = self.client.get(base + 'snapshot/').json()['data']
        self.assertEqual((snap['plans'], snap['reports']), (2, 5))
        for kind, obj in [('plans', peer), ('reports', peer_report), ('reports', wrong_project), ('reports', orphan)]:
            self.assertEqual(self.client.get(f'{base}{kind}/{obj.pk}/').status_code, 200)
        self.client.force_login(self.owner)
        self.assertEqual(ids('plans'), {mine.pk, peer.pk})
        self.assertEqual(ids('reports'), {own_report.pk, peer_report.pk, wrong_project.pk, orphan.pk, shared_asset.pk})
        self.client.force_login(self.visitor)
        # 主管可查看所有项目的报告，不再受项目成员关系限制。
        self.assertEqual(self.client.get(f'{base}reports/{shared_asset.pk}/').status_code, 200)

    def test_activity_and_task_lookup_use_the_same_row_scope(self):
        self.client.force_login(self.tester)
        base = f'/api/v1/mgmt/{self.project.pk}/'
        activities = self.client.get(base + 'activity/').json()['data']
        self.assertCountEqual([r['actor_id'] for r in activities['results']], [self.tester.pk, self.peer.pk])
        self.assertEqual(activities['total'], 2)
        self.assertEqual(self.client.get(base + f'todos/{self.other.pk}/').status_code, 200)
        self.assertEqual(self.client.get(base + f'todos/{self.mine.pk}/').status_code, 200)
        self.assertEqual(self.client.get(base + 'todos/', {'scope': 'progress'}).json()['data']['total'], 2)
