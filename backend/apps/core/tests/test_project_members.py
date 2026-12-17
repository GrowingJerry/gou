from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import PlatformAccount, Project
from apps.core.tests.factories import create_supervisor
from apps.test_mgmt.models import ActivityLog, PmState


class ProjectMembersApiTests(TestCase):
    def setUp(self):
        self.owner = create_supervisor('members-owner')
        self.other_supervisor = create_supervisor('members-supervisor')
        self.tester = User.objects.create_user('members-tester', password='pw-members-1')
        PlatformAccount.objects.create(user=self.tester, role=PlatformAccount.Role.TESTER)
        self.outsider = User.objects.create_user('members-outsider', password='pw-members-2')
        PlatformAccount.objects.create(user=self.outsider, role=PlatformAccount.Role.TESTER)
        self.project = Project.objects.create(name='成员项目', owner=self.owner)
        self.project.members.add(self.tester)
        self.client = APIClient()

    def url(self, suffix=''):
        return f'/api/v1/ui/projects/{self.project.pk}/members/{suffix}'

    def get(self, user):
        self.client.force_login(user)
        return self.client.get(self.url())

    def test_owner_and_member_can_read_member_list(self):
        response = self.get(self.owner)
        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertEqual(data['total'], 2)
        self.assertEqual([row['username'] for row in data['results']], ['members-owner', 'members-tester'])
        self.assertTrue(data['results'][0]['is_owner'])
        self.assertFalse(data['results'][0]['removable'])
        self.assertTrue(data['results'][1]['removable'])
        self.assertEqual(self.get(self.tester).status_code, 200)

    def test_non_member_cannot_read_or_manage(self):
        self.assertEqual(self.get(self.outsider).status_code, 403)
        self.client.force_login(self.tester)
        response = self.client.post(self.url(), {'user_id': self.outsider.pk}, content_type='application/json')
        self.assertEqual(response.status_code, 403)
        self.client.force_login(self.outsider)
        response = self.client.post(self.url(), {'user_id': self.outsider.pk}, content_type='application/json')
        self.assertEqual(response.status_code, 403)

    def test_supervisor_can_add_and_remove_member_with_audit(self):
        self.client.force_login(self.other_supervisor)
        response = self.client.post(self.url(), {'user_id': self.outsider.pk}, content_type='application/json')
        self.assertEqual(response.status_code, 201)
        self.assertIn(self.outsider, self.project.members.all())
        self.client.force_login(self.outsider)
        self.assertEqual(
            self.client.get(f'/api/v1/ui/projects/{self.project.pk}/meta/').status_code, 200)
        self.client.force_login(self.other_supervisor)
        response = self.client.delete(self.url(f'{self.outsider.pk}/'))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(self.outsider, self.project.members.all())
        self.client.force_login(self.outsider)
        self.assertEqual(
            self.client.get(f'/api/v1/ui/projects/{self.project.pk}/meta/').status_code, 403)
        actions = list(ActivityLog.objects.filter(project=self.project, module='project-members')
                       .order_by('id').values_list('action', 'target'))
        self.assertEqual(actions, [('add', 'members-outsider'), ('remove', 'members-outsider')])

    def test_owner_cannot_be_removed_and_invalid_ids_are_rejected(self):
        self.client.force_login(self.other_supervisor)
        self.assertEqual(self.client.delete(self.url(f'{self.owner.pk}/')).status_code, 409)
        for body in ({}, {'user_ids': []}, {'user_ids': ['x']}, {'user_id': 999999}):
            response = self.client.post(self.url(), body, content_type='application/json')
            self.assertEqual(response.status_code, 400, body)
        self.assertNotIn(self.owner, self.project.members.all())

    def test_candidate_paging_search_and_explicit_active_tester_role(self):
        users = User.objects.bulk_create([User(username=f'candidate-{i:03}') for i in range(105)])
        PlatformAccount.objects.bulk_create([PlatformAccount(user=u, role='tester') for u in users])
        legacy = User.objects.create(username='candidate-legacy')
        disabled = User.objects.create(username='candidate-disabled', is_active=False)
        PlatformAccount.objects.create(user=disabled, role='tester')
        self.client.force_login(self.owner)
        first = self.client.get(self.url(), {'page_size': 100}).json()['data']
        second = self.client.get(self.url(), {'page_size': 100, 'page': 2}).json()['data']
        self.assertEqual(first['candidate_total'], 106)
        self.assertEqual([u['id'] for u in first['candidates'] + second['candidates']],
                         [u.pk for u in users] + [self.outsider.pk])
        searched = self.client.get(self.url(), {'q': 'DATE-104'}).json()['data']
        self.assertEqual(searched['candidates'], [{'id': users[-1].pk, 'username': 'candidate-104'}])
        self.assertEqual(searched['results'], first['results'])
        for user in [legacy, disabled, self.other_supervisor]:
            response = self.client.post(self.url(), {'user_ids': [self.outsider.pk, user.pk]}, format='json')
            self.assertEqual(response.status_code, 400)
            self.assertFalse(self.project.members.filter(pk=self.outsider.pk).exists())
        self.assertNotIn('candidates', self.get(self.tester).json()['data'])

    def test_controlled_denies_member_data_even_for_supervisor(self):
        PmState.objects.create(project=self.project, code='control', revision=1,
                               state={'project': {'classification': 'CONTROLLED'}})
        for user in (self.tester, self.owner):
            response = self.get(user)
            self.assertEqual(response.status_code, 403)
            self.assertNotIn(self.tester.username, response.content.decode())
            self.assertNotIn('candidates', response.json().get('data') or {})

    def test_archive_lists_members_without_candidates_and_denies_writes(self):
        PmState.objects.create(project=self.project, code='archive', revision=1,
                               state={'project': {'archived': True}})
        data = self.get(self.owner).json()['data']
        self.assertEqual(len(data['results']), 2)
        self.assertFalse(data['can_manage'])
        self.assertNotIn('candidates', data)
        self.assertEqual(self.client.post(self.url(), {'user_id': self.outsider.pk}, format='json').status_code, 409)
        self.assertEqual(self.client.delete(self.url(f'{self.tester.pk}/')).status_code, 409)
        self.assertEqual(list(self.project.members.all()), [self.tester])

    def test_non_supervisor_cannot_add_self(self):
        self.client.force_login(self.tester)
        response = self.client.post(self.url(), {'user_ids': [self.outsider.pk]}, content_type='application/json')
        self.assertEqual(response.status_code, 403)
