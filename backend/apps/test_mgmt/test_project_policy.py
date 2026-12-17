from unittest.mock import patch
from uuid import uuid4

from django.test import TestCase
from django.utils import timezone

from apps.core.tests.factories import create_supervisor
from apps.core.models import Project
from .models import ManagedTestCase, PmState, TodoItem, WorkLog


class ProjectPolicyTests(TestCase):
    def setUp(self):
        self.user = create_supervisor('policy-manager')
        self.project = Project.objects.create(name='策略验收', owner=self.user)
        self.state = PmState.objects.create(project=self.project, code='QA-POLICY', revision=1, state={})
        self.case = ManagedTestCase.objects.create(project=self.project, case_id='QA-POLICY', name='受保护记录')
        self.todo = TodoItem.objects.create(project=self.project, owner=self.user, title='受保护待办')
        self.url = f'/api/v1/mgmt/{self.project.pk}/'
        self.client.force_login(self.user)

    def configure(self, **values):
        self.state.state = {'project': values}
        self.state.save(update_fields=['state'])

    def test_controlled_directory_never_returns_business_records_or_reads_upstream(self):
        self.configure(classification='CONTROLLED')
        reads = ['cases/', f'cases/{self.case.pk}/', 'snapshot/', 'integrations/tdsp/',
                 'documents/1/revision/', f'todos/{self.todo.pk}/work-logs/']
        with patch('apps.test_mgmt.integrations.services.fetch') as upstream:
            for path in reads:
                with self.subTest(path=path):
                    self.assertEqual(self.client.get(self.url + path).status_code, 403)
            upstream.assert_not_called()
        overview = self.client.get('/api/v1/mgmt/workspace/', {'project': self.project.pk})
        self.assertEqual(overview.status_code, 404)
        self.assertEqual(self.client.post(self.url + 'actions/complete/', {'id': self.todo.pk},
                                          content_type='application/json').status_code, 403)
        self.todo.refresh_from_db()
        self.assertEqual(self.todo.status, 'pending')

    def test_archived_project_keeps_existing_records_readable_but_refuses_writes(self):
        log = WorkLog.objects.create(project=self.project, created_by=self.user, task=self.todo,
                                     work_date=timezone.localdate(), stage='project', content='历史进展',
                                     request_key=uuid4())
        self.configure(archived={'evidence': '已核验'})
        listing = self.client.get(self.url + 'cases/')
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.json()['data']['results'][0]['name'], self.case.name)
        self.assertFalse(listing.json()['data']['editable'])
        overview = self.client.get('/api/v1/mgmt/workspace/', {'project': self.project.pk}).json()['data']
        self.assertEqual(overview['writable_project_ids'], [])
        self.assertFalse(overview['rows'][0]['can_edit'])
        self.assertFalse(self.client.get(self.url + f'work-logs/{log.pk}/').json()['data']['can_edit'])
        changes = [('patch', f'cases/{self.case.pk}/', {'name': '禁止修改'}),
                   ('post', 'actions/complete/', {'id': self.todo.pk}), ('post', 'work-logs/', {})]
        for method, path, body in changes:
            with self.subTest(path=path):
                self.assertEqual(getattr(self.client, method)(self.url + path, body,
                                                             content_type='application/json').status_code, 409)
        self.case.refresh_from_db()
        self.assertEqual(self.case.name, '受保护记录')
