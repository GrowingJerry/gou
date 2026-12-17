from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from apps.core.models import Project
from apps.core.tests.factories import create_supervisor
from . import pm
from .models import PmState, TodoItem, WorkLog


class LinkedWorkLog(TestCase):
    def test_pm_task_progress_is_shared_without_advancing_the_task(self):
        user = get_user_model().objects.create_user('pm-log-author')
        self.client.force_login(user)
        project = Project.objects.create(name='阶段项目', owner=user)
        base = f'/api/v1/mgmt/{project.pk}/work-logs/'
        tid = f'{project.pk}-task-1'
        payload = dict(pm_task_id=tid, task_id=None, work_date=timezone.localdate().isoformat(),
                       stage='configuration', content='检查需求', outcome='定位两处差异')
        for changes in ({'stage':'system'}, {'pm_task_id':'other-task'}, {'task_id':1}):
            result = self.client.post(base, payload | changes, content_type='application/json',
                                      HTTP_IDEMPOTENCY_KEY=str(uuid4()))
            self.assertEqual(result.status_code, 400)
        self.assertFalse(WorkLog.objects.exists())
        result = self.client.post(base, payload, content_type='application/json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        self.assertEqual(result.status_code, 201, result.content)
        entry = result.json()['data']
        self.assertEqual(entry['pm_task_id'], tid)
        snapshot = self.client.get('/api/v1/mgmt/pm/').json()['data']['model']
        row, = snapshot['personalTodos']
        self.assertEqual((row['source_type'], row['source_id'], row['status']), ('worklog', entry['id'], 'pending'))
        self.assertEqual(snapshot['worklogs'][0]['taskId'], tid)
        self.assertEqual(snapshot['projects'][0]['tasks'][0]['status'], 'TODO')
        self.assertEqual(entry['task'], snapshot['projects'][0]['tasks'][0]['title'])
        result = self.client.patch(f"{base}{entry['id']}/", {'action':'void', 'version':1, 'reason':'重复记录'}, content_type='application/json')
        self.assertEqual(result.status_code,200)
        updated = self.client.get('/api/v1/mgmt/pm/').json()['data']['model']
        self.assertNotEqual(updated['worklogs'][0]['status'], 'ACTIVE')
        self.assertEqual(updated['personalTodos'], [])


class WorkspaceDeliveryTasks(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.lead = create_supervisor('pm-progress-lead')
        cls.viewer = create_supervisor('pm-progress-viewer')
        cls.a, cls.b = [get_user_model().objects.create_user(login, first_name='同名')
                        for login in ('pm-progress-a', 'pm-progress-b')]
        cls.project = Project.objects.create(name='正式交付', owner=cls.lead)
        cls.project.members.add(cls.a, cls.b)
        cls.doc = pm.initialize([cls.project])[0]
        config, system, third = cls.doc['stages'][:3]
        third.update(applicable=False, status='CANCELLED')
        today = timezone.localdate().isoformat()
        cls.doc['tasks'] = [
            dict(id='checked', title='已独立验证', owner='旧名', ownerId=f'user-{cls.a.pk}', stageId=config['id'],
                 status='DONE', due=today, completedAt=timezone.now().isoformat()),
            dict(id='waiting', title='提交验收', owner='历史显示名', ownerId=f'user-{cls.b.pk}', stageId=system['id'],
                 status='IN_REVIEW', due=today, contributors=[f'user-{cls.b.pk}']),
            dict(id='closeout', title='收尾', owner=cls.a.username, status='TODO'),
            dict(id='trimmed', title='裁剪历史', ownerId=f'user-{cls.a.pk}', stageId=third['id'], status='IN_REVIEW'),
            dict(id='unknown', title='历史同名', owner='同名', stageId=config['id'], status='TODO'),
        ]
        cls.state = PmState.objects.create(project=cls.project, state={'project': cls.doc}, code=cls.doc['code'], revision=1)
        cls.todo = TodoItem.objects.create(project=cls.project, owner=cls.a, title='普通待办', status='verified')

    def overview(self, user, **params):
        self.client.force_login(user)
        response = self.client.get('/api/v1/mgmt/workspace/', {'project': self.project.pk, **params})
        self.assertEqual(response.status_code, 200, response.content[:500])
        return response.json()['data']

    def test_project_delivery_progress_uses_pm_identity_and_excludes_trimmed_history(self):
        data = self.overview(self.a)
        snapshot = self.client.get('/api/v1/mgmt/pm/').json()['data']['model']['projects'][0]
        self.assertEqual(snapshot['taskProgress'], {'total': 4, 'done': 1, 'percent': 25})
        self.assertEqual(data['projects'][0].get('delivery'), snapshot['taskProgress'])
        self.assertEqual({t['id'] for t in data['pm_tasks']}, {'checked', 'closeout', 'waiting', 'unknown'})
        self.assertEqual({t['id'] for t in data['pm_tasks'] if t['can_record']}, {'checked', 'closeout'})
        self.assertFalse(any(t['can_review'] for t in data['pm_tasks']))
        self.assertEqual([t['id'] for t in data['tasks']], [self.todo.pk])
        self.assertEqual(data['pm_review_count'], 1)
        config = self.overview(self.a, person=self.a.pk, stage='configuration')
        self.assertEqual(config['projects'][0]['delivery'], {'total': 1, 'done': 1, 'percent': 100})
        empty = self.overview(self.a, person=self.a.pk, stage='system')
        self.assertEqual(empty['projects'][0]['delivery'], {'total': 0, 'done': 0, 'percent': None})
        verified = [e for e in data['events'] if e.get('pm_task_id') == 'checked']
        self.assertEqual({e['kind'] for e in verified}, {'task', 'verified'})
        self.assertTrue(all(e['stage'] == 'configuration' for e in verified))
        self.assertEqual(TodoItem.objects.count(), 1)

    def test_review_and_person_filters_respect_current_roles_and_show_the_original_task(self):
        data = self.overview(self.viewer, person='all')
        self.assertEqual(data['projects'][0].get('delivery'), {'total': 4, 'done': 1, 'percent': 25})
        self.assertEqual({item['id'] for item in data['people'] + data['pm_people']},
                         {self.a.pk, self.b.pk, self.viewer.pk})
        self.assertEqual(data['pm_review_count'], 1)
        waiting, = data['pm_reviews']
        self.assertEqual((waiting['pm_task_id'], waiting['stage'], waiting['can_review'], waiting['can_record']),
                         ('waiting', 'system', True, False))
        selected = self.overview(self.lead, person=self.b.pk)
        self.assertEqual(selected['projects'][0]['delivery'], {'total': 1, 'done': 0, 'percent': 0})
        self.assertTrue(selected['pm_reviews'][0]['can_review'])
        self.assertFalse(selected['pm_reviews'][0]['can_record'])
        self.assertFalse(self.overview(self.b)['pm_reviews'][0]['can_review'])
        task = self.doc['tasks'][1]
        task['contributors'].append(f'user-{self.lead.pk}')
        self.state.save()
        self.assertFalse(self.overview(self.lead, person='all')['pm_reviews'][0]['can_review'])

    def test_default_project_tasks_match_snapshot_and_do_not_create_database_rows(self):
        self.state.delete()
        data = self.overview(self.lead)
        snapshot = self.client.get('/api/v1/mgmt/pm/').json()['data']['model']['projects'][0]
        self.assertEqual(data['projects'][0].get('delivery'), {'total': 16, 'done': 0, 'percent': 0})
        self.assertEqual({t['id'] for t in data['pm_tasks']}, {t['id'] for t in snapshot['tasks']})
        self.assertFalse(PmState.objects.exists())
        self.assertEqual(TodoItem.objects.count(), 1)

    def test_archived_project_keeps_task_progress_and_existing_links_without_review_actions(self):
        log = WorkLog.objects.create(project=self.project, created_by=self.b, pm_task_id='waiting',
                                    pm_task_title='提交验收', work_date=timezone.localdate(), stage='system',
                                    content='历史过程', outcome='已提交', request_key=uuid4())
        self.doc['archived'] = {'at': timezone.now().isoformat()}
        self.state.save()
        data = self.overview(self.lead, person='all')
        self.assertEqual(data['projects'][0].get('delivery'), {'total': 4, 'done': 1, 'percent': 25})
        self.assertEqual(data['pm_review_count'], 0)
        self.assertFalse(any(t['can_record'] for t in data['pm_tasks']))
        row = next(r for r in data['rows'] if r['id'] == log.pk)
        self.assertEqual((row['pm_task_id'], row['task_status'], row['can_edit']), ('waiting', 'review', False))

    def test_pause_preserves_delivery_review_according_to_the_workflow_and_keeps_stage_identity(self):
        self.doc['paused'] = True
        self.doc['stages'][1]['status'] = 'PAUSED'
        self.state.save()
        data = self.overview(self.lead, person='all', stage='system')
        project = data['projects'][0]
        self.assertTrue(project['paused'])
        self.assertEqual([(s['key'], s['status']) for s in project['delivery_stages']], [('system', 'PAUSED')])
        self.assertTrue(data['pm_reviews'][0]['can_review'])
        result = self.client.post('/api/v1/mgmt/pm/commands/', {
            'id': str(uuid4()), 'type':'TASK_ACTION', 'projectId':str(self.project.pk),
            'stageId':self.doc['stages'][1]['id'], 'expectedRevision':1,
            'data':{'id':'waiting', 'action':'verify', 'conclusion':'已独立核验交付'},
        }, content_type='application/json')
        self.assertEqual(result.status_code, 200, result.content[:500])
        after = self.overview(self.lead, person='all', stage='system')
        self.assertEqual(after['pm_review_count'], 0)
        self.assertEqual(after['projects'][0]['delivery']['percent'], 100)

    def test_trimmed_history_remains_readable_but_cannot_be_linked_to_a_new_work_record(self):
        log = WorkLog.objects.create(project=self.project, created_by=self.a, pm_task_id='trimmed',
                                    pm_task_title='裁剪历史', work_date=timezone.localdate(), stage='third_party',
                                    content='原阶段记录', outcome='已提交', request_key=uuid4())
        data = self.overview(self.a)
        row = next(r for r in data['rows'] if r['id'] == log.pk)
        self.assertEqual((row['pm_task_id'], row['task_status']), ('trimmed', 'review'))
        url = f'/api/v1/mgmt/{self.project.pk}/work-logs/'
        form = dict(task_id=None, pm_task_id='trimmed', work_date=timezone.localdate().isoformat(),
                    stage='third_party', content='补充', outcome='曾提交')
        rejected = self.client.post(url, form, content_type='application/json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        self.assertEqual(rejected.status_code, 400)
        existing = self.client.patch(f'{url}{log.pk}/', form | {'version':1,'action':'correct','reason':'纠正原文'},
                                     content_type='application/json')
        self.assertEqual(existing.status_code, 200, existing.content[:500])
        self.assertEqual(existing.json()['data']['pm_task_id'], 'trimmed')
