from tempfile import TemporaryDirectory
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.core.models import PlatformAccount, Project
from apps.core.tests.factories import create_supervisor
from .models import ActivityLog, PmState, TestPlan, TodoItem, WorkLog


class WorkLogScopeTests(TestCase):
    overview = '/api/v1/mgmt/workspace/'

    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(override_settings(CLIENT_ROOT=cls.enterClassContext(TemporaryDirectory())))
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        cls.lead = create_supervisor('worklog-lead')
        cls.viewer = create_supervisor('worklog-viewer')
        cls.a, cls.b = [User.objects.create_user(f'worklog-{suffix}', first_name='同名') for suffix in ('a', 'b')]
        for user in (cls.a, cls.b):
            PlatformAccount.objects.create(user=user, role=PlatformAccount.Role.TESTER)
        cls.project = Project.objects.create(owner=cls.lead, name='共同项目')
        cls.project.members.add(cls.a, cls.b)
        cls.other = Project.objects.create(owner=cls.viewer, name='另一项目')
        now = timezone.now()
        cls.today = timezone.localdate().isoformat()
        cls.ta, cls.tb = [TodoItem.objects.create(project=cls.project, owner=user, title=title, due_at=now,
                          status=status, payload={'stage': 'system'}) for user, title, status in (
                              (cls.a, '甲的任务', 'verified'), (cls.b, '乙的任务', 'review'))]
        cls.la, cls.lb = [WorkLog.objects.create(project=cls.project, created_by=task.owner, task=task,
                          work_date=cls.today, request_key=uuid4(), stage='system', hours=hours,
                          content=f'{task.title}的日志', outcome='完成检查') for task, hours in ((cls.ta, 2), (cls.tb, 4))]
        cls.pa, cls.pb = [TestPlan.objects.create(project=cls.project, created_by=user, name=name, due_at=now)
                          for user, name in ((cls.a, '甲的计划'), (cls.b, '乙的计划'))]

    def get_data(self, url, **params):
        response = self.client.get(url, params)
        self.assertEqual(response.status_code, 200, response.content[:500])
        return response.json()['data']

    def log_url(self, entry):
        return f'/api/v1/mgmt/{entry.project_id}/work-logs/{entry.pk}/'

    def task_url(self, task):
        return f'/api/v1/mgmt/{task.project_id}/todos/{task.pk}/work-logs/'

    def post_log(self, project, **data):
        fields = {'work_date': self.today, 'task_id': None, 'stage': 'system', 'content': '本人记录', 'outcome': '已复核'}
        return self.client.post(f'/api/v1/mgmt/{project.pk}/work-logs/', fields | data,
                                content_type='application/json', headers={'Idempotency-Key': str(uuid4())})

    def patch_log(self, entry, **data):
        return self.client.patch(self.log_url(entry), {'version': 1, 'action': 'void', 'reason': '重复'} | data,
                                 content_type='application/json')

    def test_export_reads_all_matching_rows_once_and_respects_display_filters(self):
        self.client.force_login(self.a)
        extra = WorkLog.objects.bulk_create([
            WorkLog(project=self.project, created_by=self.a, work_date=self.today, request_key=uuid4(),
                    stage='system', task=self.ta, content=f'第 {i} 条', outcome='完成')
            for i in range(35)
        ])
        WorkLog.objects.filter(pk=extra[-1].pk).update(voided_at=timezone.now())
        WorkLog.objects.create(project=self.project, created_by=self.a, work_date=self.today, request_key=uuid4(),
                               stage='system', content='独立记录', outcome='完成')
        WorkLog.objects.create(project=self.project, created_by=self.a, work_date=self.today, request_key=uuid4(),
                               stage='acceptance', task=self.ta, content='其他阶段历史记录', outcome='完成')
        params = {'project': self.project.pk, 'stage': 'system', 'task': self.ta.pk, 'export': '1'}
        active = self.get_data(self.overview, **params)
        expected = {self.la.pk, *(item.pk for item in extra[:-1])}
        self.assertEqual({row['id'] for row in active['rows']}, expected)
        self.assertEqual(len(active['rows']), active['total'])
        all_rows = self.get_data(self.overview, **params, voided='1')['rows']
        self.assertEqual({row['id'] for row in all_rows}, expected | {extra[-1].pk})
        self.assertEqual([row['id'] for row in all_rows], sorted(expected | {extra[-1].pk}, reverse=True))
        self.assertNotIn(self.lb.pk, {row['id'] for row in all_rows})
        peers = self.get_data(self.overview, **(params | {'person': self.b.pk, 'task': self.tb.pk}))
        self.assertEqual([r['id'] for r in peers['rows']], [self.lb.pk])
        self.assertEqual(self.client.get(self.overview, params | {'project': self.other.pk}).status_code, 404)

    def test_export_rejects_over_limit_without_returning_a_partial_file(self):
        self.client.force_login(self.a)
        extra = WorkLog.objects.bulk_create([
            WorkLog(project=self.project, created_by=self.a, work_date=self.today, request_key=uuid4(),
                    stage='system', content='复核', outcome='完成') for _ in range(3000)
        ])
        response = self.client.get(self.overview, {'project': self.project.pk, 'person': self.a.pk, 'export': '1'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('3000', response.json()['message'])
        self.assertFalse(response.json().get('data'))
        WorkLog.objects.filter(pk=extra[-1].pk).update(voided_at=timezone.now())
        limited = self.get_data(self.overview, project=self.project.pk, person=self.a.pk, export='1')
        self.assertEqual((limited['total'], len(limited['rows'])), (3000, 3000))

    def test_members_default_to_team_progress_within_their_participating_projects(self):
        self.client.force_login(self.a)
        result = self.get_data(self.overview)
        all_people = self.get_data(self.overview, person='all')
        self.assertTrue(result['team'])
        self.assertEqual({p['id'] for p in result['project_options']}, {self.project.pk})
        self.assertEqual(result['total'], 2)
        self.assertEqual(result['metrics'], all_people['metrics'])
        self.assertEqual({row['id'] for row in result['rows']}, {self.la.pk, self.lb.pk})
        self.assertEqual({row['id']: row['can_edit'] for row in result['rows']},
                         {self.la.pk: True, self.lb.pk: True})

    def test_members_can_filter_to_their_own_progress(self):
        Project.objects.filter(pk=self.project.pk).update(owner=self.a)
        User.objects.filter(pk=self.b.pk).update(is_staff=True)
        for who, own, peer, task, other_task, plan, pct in (
            (self.a, self.la, self.lb, self.ta, self.tb, self.pa, 100),
            (self.b, self.lb, self.la, self.tb, self.ta, self.pb, 0),
        ):
            with self.subTest(account=who.username):
                self.client.force_login(who)
                result = self.get_data(self.overview, voided='1', person=who.pk)
                self.assertTrue(result['team'])
                self.assertEqual({p['id'] for p in result['people']}, {self.a.pk, self.b.pk})
                self.assertEqual(result['total'], 1)
                for key in ('rows', 'calendar_rows'):
                    self.assertEqual([(r['id'], r['can_edit']) for r in result[key]], [(own.pk, True)])
                self.assertEqual(result['calendar_total'], 1)
                self.assertEqual(result['metrics'], {'count': 1, 'filled': 1, 'hours': f'{own.hours:.2f}', 'people': 1,
                                                    'tasks': 1, 'verified': int(pct == 100), 'blockers': int(pct == 0)})
                self.assertEqual(result['daily'][0]['count'], 1)
                self.assertEqual(result['trend'], {self.today: 1})
                self.assertEqual(result['people_counts'], [{'id': who.pk, 'name': '同名', 'count': 1}])
                panel, = result['projects']
                self.assertEqual((panel['id'], panel['percent']), (self.project.pk, pct))
                self.assertEqual(next(s['total'] for s in panel['stages'] if s['key'] == 'system'), 1)
                self.assertEqual([t['id'] for t in result['tasks']], [task.pk])
                self.assertEqual([t['id'] for t in result['blockers']], [task.pk] if pct == 0 else [])
                events = {(e['kind'], e['id']) for e in result['events']}
                expected = {('task', task.pk), ('milestone', plan.pk), ('record', own.pk)}
                self.assertEqual(events, expected | ({('verified', task.pk)} if pct else set()))
                self.assertEqual(result['writable_project_ids'], [self.project.pk])
                self.assertEqual(self.get_data(self.log_url(own))['id'], own.pk)
                self.assertEqual(self.get_data(self.log_url(peer))['id'], peer.pk)
                self.assertEqual(self.get_data(self.task_url(other_task))['total'], 1)
                self.assertEqual(self.client.get(self.overview, {'project': self.other.pk}).status_code, 404)
                self.assertEqual(self.get_data(self.overview, person=peer.created_by_id)['total'], 1)
                self.assertEqual(self.get_data(self.overview, person='all')['total'], 2)
                self.assertEqual(self.post_log(self.other).status_code, 404)
        self.assertFalse(ActivityLog.objects.exists())

    def test_nonmember_reads_every_person_but_not_even_former_own_rows_are_writable(self):
        former = WorkLog.objects.create(project=self.project, created_by=self.viewer, task=self.ta, stage='system',
                                        content='历史参与记录', work_date=self.today, request_key=uuid4())
        self.client.force_login(self.viewer)
        all_projects = self.get_data(self.overview, person='all')
        self.assertTrue(all_projects['team'])
        self.assertEqual({p['id'] for p in all_projects['project_options']}, {self.project.pk, self.other.pk})
        self.assertCountEqual(all_projects['writable_project_ids'], [self.project.pk, self.other.pk])
        data = self.get_data(self.overview, project=self.project.pk, person='all')
        self.assertEqual({p['id'] for p in data['people']}, {self.viewer.pk, self.a.pk, self.b.pk})
        self.assertEqual({r['id'] for r in data['rows']}, {self.la.pk, self.lb.pk, former.pk})
        self.assertEqual(data['metrics']['hours'], '6.00')
        self.assertEqual(data['projects'][0]['percent'], 50)
        self.assertTrue(all(r['can_edit'] for r in data['rows'] + data['calendar_rows']))
        self.assertEqual(self.get_data(self.overview, project=self.project.pk, person=self.a.pk)['total'], 1)
        self.assertEqual({e['id'] for e in data['events'] if e['kind'] == 'milestone'}, {self.pa.pk, self.pb.pk})
        self.assertTrue(self.get_data(self.log_url(former))['can_edit'])
        context = self.get_data(self.task_url(self.ta))
        self.assertEqual(context['total'], 2)
        self.assertTrue(context['task']['can_record'])
        self.assertTrue(all(r['can_edit'] for r in context['rows']))
        for entry in (former, self.lb):
            self.assertEqual(self.patch_log(entry).status_code, 200)
        self.assertEqual(self.post_log(self.project).status_code, 201)
        self.assertEqual(self.post_log(self.other, task_id=self.ta.pk).status_code, 400)

    def test_member_supervisor_can_work_as_tester_not_as_someone_else(self):
        self.project.members.add(self.viewer)
        own = TodoItem.objects.create(project=self.project, owner=self.viewer, title='主管本人任务', payload={'stage': 'system'})
        self.client.force_login(self.viewer)
        rows = self.get_data(self.overview, project=self.project.pk, person='all')
        self.assertIn(self.project.pk, rows['writable_project_ids'])
        self.assertEqual({t['id'] for t in rows['tasks'] if t['can_record']}, {own.pk, self.ta.pk, self.tb.pk})
        self.assertTrue(self.get_data(self.task_url(self.tb))['task']['can_record'])
        self.assertTrue(self.get_data(self.log_url(self.lb))['can_edit'])
        peer_task = self.post_log(self.project, task_id=self.tb.pk)
        self.assertEqual(peer_task.status_code, 201)
        self.assertEqual(peer_task.json()['data']['person_id'], self.viewer.pk)
        record = self.post_log(self.project, task_id=own.pk)
        self.assertEqual(record.status_code, 201, record.content[:500])
        entry = WorkLog.objects.get(pk=record.json()['data']['id'])
        self.assertTrue(record.json()['data']['can_edit'])
        fields = dict(action='correct', work_date=self.today, stage='system', content='更正', outcome='复核')
        self.assertEqual(self.patch_log(entry, task_id=TodoItem.objects.create(project=self.other, owner=self.viewer, title='外部任务').pk, **fields).status_code, 400)
        self.assertEqual(self.patch_log(entry, task_id=own.pk, **fields).status_code, 200)
        self.assertEqual(self.patch_log(entry, version=2).status_code, 200)
        self.lb.refresh_from_db()
        self.assertEqual((self.lb.version, self.lb.voided_at), (1, None))

    def test_lead_can_manage_and_unassigned_staff_cannot_access_foreign_project(self):
        self.client.force_login(self.lead)
        self.assertTrue(self.get_data(self.overview, person='all')['team'])
        self.assertTrue(self.get_data(self.log_url(self.lb))['can_edit'])
        self.assertTrue(self.get_data(self.task_url(self.tb))['task']['can_record'])
        self.assertEqual(self.post_log(self.project, task_id=self.tb.pk).status_code, 201)
        self.assertEqual(self.patch_log(self.lb).status_code, 200)
        self.assertEqual(self.post_log(self.other).status_code, 201)
        operator = User.objects.create_user('worklog-legacy-operator', is_staff=True)
        self.client.force_login(operator)
        self.assertEqual(self.post_log(self.other).status_code, 404)

    def test_controlled_excluded_and_archived_readonly_for_every_progress_surface(self):
        self.client.force_login(self.viewer)
        self.project.members.add(self.viewer)
        PmState.objects.create(project=self.other, state={'project': {'classification': 'CONTROLLED'}}, code='C', revision=1)
        PmState.objects.create(project=self.project, state={'project': {'archived': {'reason': '结项'}}}, code='A', revision=1)
        hidden = TodoItem.objects.create(project=self.other, owner=self.viewer, title='受控任务', due_at=timezone.now())
        protected = WorkLog.objects.create(project=self.other, created_by=self.viewer, task=hidden, stage='system',
                                          work_date=self.today, request_key=uuid4(), content='受控记录')
        data = self.get_data(self.overview, person='all')
        self.assertEqual([p['id'] for p in data['project_options']], [self.project.pk])
        self.assertEqual(data['writable_project_ids'], [])
        self.assertNotIn('受控', str(data))
        self.assertFalse(any(t['can_record'] for t in data['tasks']))
        self.assertFalse(any(r['can_edit'] for r in data['rows'] + data['calendar_rows']))
        self.assertFalse(self.get_data(self.log_url(self.la))['can_edit'])
        self.assertFalse(self.get_data(self.task_url(self.ta))['task']['can_record'])
        self.assertEqual(self.client.get(self.overview, {'project': self.other.pk}).status_code, 404)
        self.assertEqual(self.client.get(self.task_url(hidden)).status_code, 403)
        self.assertEqual(self.client.get(self.log_url(protected)).status_code, 403)
        self.assertEqual(self.post_log(self.other).status_code, 403)
        self.assertEqual(self.post_log(self.project).status_code, 409)
        self.assertEqual(self.patch_log(self.la).status_code, 409)
        self.assertFalse(ActivityLog.objects.exists())

    def test_plan_only_author_is_filterable_by_supervisor_without_opening_tester_scope(self):
        plan = TestPlan.objects.create(project=self.project, created_by=self.lead, name='负责人计划', due_at=timezone.now())
        self.client.force_login(self.viewer)
        result = self.get_data(self.overview, project=self.project.pk, person=self.lead.pk)
        self.assertEqual([(e['kind'], e['id']) for e in result['events']], [('milestone', plan.pk)])
        self.client.force_login(self.a)
        self.assertEqual(self.get_data(self.overview, person=self.lead.pk)['events'][0]['id'], plan.pk)
        self.assertIn(plan.name, str(self.get_data(self.overview)))

    def test_own_task_log_list_still_filters_authors_and_reassigned_links_do_not_expose_peer_tasks(self):
        foreign = TodoItem.objects.create(project=self.other, owner=self.viewer, title='另一项目的标题')
        self.la.task = foreign
        self.la.corrections = [{'version': 1, 'before': {'task_id': foreign.pk, 'content': '自己的旧记录'}}]
        self.la.save(update_fields=['task', 'corrections'])
        self.client.force_login(self.a)
        listing = self.get_data(self.overview, person=self.a.pk)
        detail = self.get_data(self.log_url(self.la))
        for link in [detail, *listing['rows'], *listing['calendar_rows']]:
            self.assertEqual((link['id'], link['task_id'], link['task'], link['task_status']), (self.la.pk, None, '', ''))
        self.assertEqual(detail['corrections'][0]['before'], {'task_id': None, 'content': '自己的旧记录'})
        self.client.force_login(self.b)
        context = self.get_data(self.task_url(self.tb))
        self.assertEqual((context['total'], [r['id'] for r in context['rows']]), (1, [self.lb.pk]))
        self.client.force_login(self.lead)
        self.assertIsNone(self.get_data(self.log_url(self.la))['corrections'][0]['before']['task_id'])

    def set_pm_tasks(self):
        tasks = [{'id': f'delivery-{user.pk}', 'ownerId': f'user-{user.pk}', 'owner': '同名', 'title': title}
                 for user, title in ((self.a, '甲的交付'), (self.b, '乙的交付'), (self.viewer, '主管的交付'))]
        tasks.append({'id': 'ambiguous', 'owner': '同名', 'title': '未绑定的同名任务'})
        PmState.objects.create(project=self.project, state={'project': {'tasks': tasks, 'stages': []}}, revision=1, code='P')
        return tasks

    def test_pm_links_require_assignment_and_project_authorization_even_with_a_matching_display_name(self):
        a, b, v, ambiguous = self.set_pm_tasks()
        self.project.members.add(self.viewer)
        for who, own in ((self.a, a), (self.viewer, v)):
            with self.subTest(account=who.username):
                self.client.force_login(who)
                for other in (b, ambiguous):
                    self.assertEqual(self.post_log(self.project, stage='project', pm_task_id=other['id']).status_code, 400)
                saved = self.post_log(self.project, stage='project', pm_task_id=own['id'])
                self.assertEqual(saved.status_code, 201, saved.content[:500])
                self.assertEqual(saved.json()['data']['task'], own['title'])
        self.project.members.remove(self.viewer)
        self.assertEqual(self.post_log(self.project, stage='project', pm_task_id=v['id']).status_code, 201)
        self.project.members.remove(self.a)
        self.client.force_login(self.a)
        self.assertEqual(self.post_log(self.project, stage='project', pm_task_id=a['id']).status_code, 404)
        self.assertEqual(ActivityLog.objects.count(), 3)

    def test_historical_pm_links_and_corrections_are_redacted_without_losing_the_log(self):
        a, b, *_ = self.set_pm_tasks()
        self.la.task = None
        foreign_id = 'delivery-foreign'
        PmState.objects.create(project=self.other, state={'project': {'tasks': [{'id': foreign_id, 'title': '外部交付'}]}}, revision=1, code='Q')
        self.la.pm_task_id, self.la.pm_task_title = foreign_id, '外部交付'
        self.la.corrections = [{'version': 1, 'before': {'pm_task_id': foreign_id, 'pm_task_title': '外部交付'}},
                               {'version': 2, 'before': {'pm_task_id': a['id'], 'pm_task_title': a['title']}}]
        self.la.save()
        self.client.force_login(self.a)
        data = self.get_data(self.overview, person=self.a.pk)
        detail = self.get_data(self.log_url(self.la))
        for record in [detail, *data['rows'], *data['calendar_rows']]:
            self.assertEqual((record['id'], record['task'], record['pm_task_id'], record['pm_task_title']),
                             (self.la.pk, '', '', ''))
        self.assertEqual(detail['corrections'][0]['before'], {'pm_task_id': '', 'pm_task_title': ''})
        self.assertEqual(detail['corrections'][1]['before']['pm_task_id'], a['id'])
        self.client.force_login(self.viewer)
        self.assertEqual(self.get_data(self.log_url(self.la))['task'], '')
        WorkLog.objects.filter(pk=self.la.pk).update(pm_task_id=b['id'], pm_task_title='外部交付')
        self.client.force_login(self.a)
        self.assertEqual(self.get_data(self.log_url(self.la))['task'], b['title'])
