import json
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core import signing
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from apps.core.models import PlatformAccount, Project

from . import pm
from .models import PmCommand, PmEvidence, PmState, WorkLog


class ProgressBoundary(TestCase):
    url = '/api/v1/mgmt/pm/'

    @classmethod
    def setUpTestData(cls):
        def account(login, role, label):
            user = get_user_model().objects.create_user(login, first_name=label)
            PlatformAccount.objects.create(user=user, role=role)
            return user

        cls.lead = account('lead', 'supervisor', '负责人')
        cls.a = account('tester-a', 'tester', '同名')
        cls.b = account('tester-b', 'tester', '同名')
        cls.viewer = account('other-lead', 'supervisor', '另一主管')
        cls.p = Project.objects.create(name='当前项目', owner=cls.lead)
        cls.p.members.add(cls.a, cls.b)
        cls.pid = str(cls.p.pk)
        cls.mine = f'user-{cls.a.pk}'
        doc = pm.initialize([cls.p])[0]
        proto = doc['tasks'][0]
        doc['tasks'] = [dict(proto, id=id_, title=id_, owner=owner, **extras) for id_, owner, extras in (
            ('mine', '旧名', {'ownerId': cls.mine, 'status': 'DONE'}),
            ('legacy-mine', 'tester-a', {}),
            ('private-peer', 'tester-a', {'ownerId': f'user-{cls.b.pk}', 'evidence': 'peer delivery'}),
            ('ambiguous', '同名', {}),
            ('unresolved-id', 'tester-a', {'ownerId': 'user-987654'}),
        )]
        for task in doc['tasks'][1:]:
            if task['id'] in ('legacy-mine', 'ambiguous'):
                task.pop('ownerId', None)
        doc['legacyRecords'] = [{'text': 'unscoped legacy narrative'}]
        doc['lead'] = '冒称的负责人'
        doc['stages'][0]['contract'] = 'contract for participants'
        cls.state = PmState.objects.create(project=cls.p, state={'project': doc}, revision=1, code=doc['code'])
        for person, content in ((cls.a, 'log-a'), (cls.b, 'log-b')):
            WorkLog.objects.create(project=cls.p, created_by=person, work_date='2026-01-01',
                                   request_key=uuid4(), request_fingerprint='a' * 64, stage='system',
                                   content=content, outcome='结果')

    def snapshot(self, who):
        self.client.force_login(who)
        return self.client.get(self.url).json()['data']

    def post(self, who, kind, data, rev=1, key=None, file=None, stage=None):
        self.client.force_login(who)
        command = {'id': key or str(uuid4()), 'type': kind, 'data': data, 'expectedRevision': rev,
                   'projectId': None if kind == 'PROJECT_CREATE' else self.pid, 'stageId': stage}
        if file:
            return self.client.post(self.url + 'commands/', {'command': json.dumps(command), 'attachment': file})
        return self.client.post(self.url + 'commands/', command, content_type='application/json')

    def test_project_participant_snapshot_and_command_retry_include_team_progress(self):
        snapshot = self.snapshot(self.a)
        project, = snapshot['model']['projects']
        self.assertEqual({t['id'] for t in project['tasks']}, {'mine', 'legacy-mine', 'private-peer', 'ambiguous', 'unresolved-id'})
        self.assertEqual(project['taskProgress'], {'total': 5, 'done': 1, 'percent': 20})
        self.assertEqual(project['tasks'][2]['ownerId'], f'user-{self.b.pk}')
        self.assertEqual(project['lead'], self.lead.get_full_name())
        self.assertEqual({log['content'] for log in snapshot['model']['worklogs']}, {'log-a', 'log-b'})
        key = str(uuid4())
        for _ in range(2):
            result = self.post(self.a, 'TASK_ACTION', {'id': 'legacy-mine', 'action': 'start'}, key=key)
            self.assertEqual(result.status_code, 200, result.content[:500])
            payload = result.json()['data']['model']
            for visible in ('private-peer', 'peer delivery', 'ambiguous', 'unscoped legacy narrative', 'log-b'):
                self.assertIn(visible, str(payload))
        self.assertEqual(PmCommand.objects.count(), 1)
        stored = PmState.objects.get(pk=self.p.pk).state['project']['tasks']
        self.assertEqual(stored[1]['ownerId'], self.mine)
        self.assertEqual(len(stored), 5)

    def test_task_commands_do_not_use_display_or_read_access_as_assignment(self):
        for target in ('private-peer', 'ambiguous', 'unresolved-id', 'unknown'):
            with self.subTest(target=target):
                denied = self.post(self.a, 'TASK_ACTION', {'id': target, 'action': 'submit', 'evidence': 'x'})
                self.assertEqual(denied.status_code, 404)
        self.assertFalse(PmCommand.objects.exists())
        self.assertEqual(self.post(self.lead, 'TASK_ACTION', {'id': 'private-peer', 'action': 'start'}).status_code, 403)
        self.assertEqual(self.post(self.a, 'TASK_CREATE', {'title':'项目外', 'ownerId':f'user-{self.viewer.pk}'}).status_code, 403)
        self.assertFalse(self.p.members.filter(pk=self.viewer.pk).exists())
        self.assertEqual(self.post(self.lead, 'TASK_CREATE', {'title':'歧义', 'owner':'同名'}).status_code, 400)
        data = {'title':'跨项目', 'ownerId':f'user-{self.viewer.pk}'}
        self.assertEqual(self.post(self.lead, 'TASK_CREATE', data).status_code, 409)
        self.assertFalse(PmCommand.objects.exists())
        self.assertFalse(self.p.members.filter(pk=self.viewer.pk).exists())
        self.assertEqual(self.post(self.lead, 'TASK_CREATE', {**data, 'confirm_add_member':True}).status_code, 200)
        from .models import ActivityLog
        self.assertTrue(ActivityLog.objects.filter(project=self.p, actor=self.lead, module='project-members', detail__command_id=str(PmCommand.objects.get().request_id)).exists())
        result = self.post(self.b, 'TASK_CREATE', {'title':'明确指派', 'ownerId':self.mine}, rev=2)
        self.assertEqual(result.status_code, 403)
        self.assertNotIn('明确指派', str(self.snapshot(self.a)['model']['projects'][0]['tasks']))

    def test_participant_can_manage_project_and_create_one_but_cannot_assign_or_edit_stage_owner(self):
        self.client.force_login(self.a)
        changed = self.client.put(f'/api/v1/ui/projects/{self.p.pk}/', {'name': '成员可维护'}, content_type='application/json')
        self.assertEqual(changed.status_code, 200, changed.content[:500])
        created = self.client.post('/api/v1/ui/projects/', {'name': '普通用户项目'}, content_type='application/json')
        self.assertEqual(created.status_code, 200, created.content[:500])
        new_project = Project.objects.get(pk=created.json()['data']['id'])
        self.assertEqual(new_project.owner_id, self.a.pk)
        self.assertEqual(self.client.get('/api/v1/ui/projects/', {'scope': 'accessible'}).json()['data']['total'], 2)
        legacy_created = self.client.post('/api/v1/ui/projects/', {'name': '普通用户旧入口项目'},
                                          content_type='application/json')
        self.assertEqual(legacy_created.status_code, 200, legacy_created.content[:500])
        self.assertEqual(Project.objects.get(pk=legacy_created.json()['data']['id']).owner_id, self.a.pk)

        settings = self.post(self.a, 'STAGE_SETTINGS', {'reason': '项目内调整', 'start': '2026-01-02'}, stage=f'{self.pid}-config')
        self.assertEqual(settings.status_code, 200, settings.content[:500])
        assignment = self.post(self.a, 'STAGE_SETTINGS', {'reason': '改派负责人', 'owner': '同事'}, rev=2, stage=f'{self.pid}-config')
        self.assertEqual(assignment.status_code, 403)
        self.assertEqual(self.post(self.a, 'TASK_CREATE', {'title': '新派发', 'ownerId': self.mine}, rev=2).status_code, 403)
        third = next(stage for stage in self.state.state['project']['stages'] if stage['key'] == 'third')
        collaboration = self.post(self.a, 'COLLAB_CREATE', {'title': '新协同', 'kind': '配合事项', 'owner': '同事'},
                                  rev=2, stage=third['id'])
        self.assertEqual(collaboration.status_code, 403)

    def test_supervisor_dispatches_collaboration_to_selected_account(self):
        stage = f'{self.pid}-third'
        data = {'title': '第三方交接', 'kind': '送测交接', 'ownerId': f'user-{self.b.pk}'}
        self.assertEqual(self.post(self.a, 'COLLAB_CREATE', data, stage=stage).status_code, 403)
        accepted = self.post(self.lead, 'COLLAB_CREATE', data, stage=stage)
        self.assertEqual(accepted.status_code, 200, accepted.content[:400])
        self.state.refresh_from_db()
        third = next(s for s in self.state.state['project']['stages'] if s['key'] == 'third')
        row, = third['external']['items']
        self.assertEqual((row['ownerId'], row['owner']), (f'user-{self.b.pk}', self.b.get_full_name()))
        external = dict(data, ownerId=f'user-{self.viewer.pk}')
        self.assertEqual(self.post(self.lead, 'COLLAB_CREATE', external, 2, stage=stage).status_code, 409)
        self.assertFalse(self.p.members.filter(pk=self.viewer.pk).exists())
        external['confirm_add_member'] = True
        self.assertEqual(self.post(self.lead, 'COLLAB_CREATE', external, 2, stage=stage).status_code, 200)
        self.assertTrue(self.p.members.filter(pk=self.viewer.pk).exists())

    def test_members_register_problems_and_defects_under_their_own_account(self):
        samples = (
            ('ISSUE_CREATE', 'config', 'issues', {'title': '缺少依据', 'contract': 'C', 'metric': 'M',
             'kind': 'MISSING', 'missingReason': '待补', 'raisedBy': '同名', 'raisedAt': '2025-01-01'}),
            ('DEFECT_CREATE', 'third', 'defects', {'title': '验收缺陷', 'severity': 'S2',
             'steps': '记录现象', 'evidence': '测试记录'}),
        )
        for revision, (kind, stage, table, fields) in enumerate(samples, 1):
            with self.subTest(kind=kind):
                stage_id = f'{self.pid}-{stage}'
                denied = self.post(self.a, kind, dict(fields, owner=self.b.username), revision, stage=stage_id)
                self.assertEqual(denied.status_code, 403)
                created = self.post(self.a, kind, fields, revision, stage=stage_id)
                self.assertEqual(created.status_code, 200, created.content[:400])
                self.state.refresh_from_db()
                row, = next(s for s in self.state.state['project']['stages'] if s['key'] == stage)[table]
                self.assertEqual((row['ownerId'], row['owner']), (self.mine, self.a.get_full_name()))

    def test_project_member_can_read_peer_attachment_but_not_foreign_project(self):
        fields = {'title': '共享项目证据', 'contract': 'C', 'metric': 'M', 'kind': 'MISSING',
                  'missingReason': 'x', 'owner': '同名', 'raisedBy': '同名', 'raisedAt': '2025-01-01'}
        uploaded = self.post(self.b, 'ISSUE_CREATE', fields, stage=f'{self.pid}-config',
                             file=SimpleUploadedFile('project-proof.txt', b'project proof'))
        self.assertEqual(uploaded.status_code, 200, uploaded.content[:500])
        file = PmEvidence.objects.get()
        path = f'{self.url}{self.pid}/attachments/{file.pk}/'
        self.client.force_login(self.a)
        self.assertEqual(self.client.get(path).status_code, 200)
        self.assertEqual(self.client.get(f'{self.url}{self.viewer.pk}/attachments/{file.pk}/').status_code, 404)

    def test_global_supervisor_has_progress_projection_not_business_data_or_writes(self):
        payload = self.snapshot(self.viewer)
        self.assertEqual(payload['actor']['role'], 'SUPERVISOR')
        self.assertEqual(payload['actor']['projectRoles'], {self.pid: 'SUPERVISOR'})
        project, = payload['model']['projects']
        self.assertEqual(len(project['tasks']), 5)
        self.assertEqual({log['content'] for log in payload['model']['worklogs']}, {'log-a', 'log-b'})
        for visible in ('contract for participants', 'unscoped legacy narrative'):
            self.assertIn(visible, str(payload))
        self.assertEqual(self.post(self.viewer, 'TASK_ACTION', {'action':'start','id':'private-peer'}).status_code, 403)
        self.assertEqual(self.client.get(self.url + 'backup/').status_code, 200)
        self.assertFalse(PmCommand.objects.exists())
        result = self.post(self.viewer, 'TASK_CREATE', {'title':'本人的任务','ownerId':f'user-{self.viewer.pk}','confirm_add_member':True})
        self.assertEqual(result.status_code, 200, result.content[:500])
        self.assertEqual(result.json()['data']['actor']['projectRoles'][self.pid], 'SUPERVISOR')
        tid = result.json()['data']['model']['projects'][0]['tasks'][-1]['id']
        self.assertEqual(self.post(self.viewer, 'TASK_ACTION', {'id':tid,'action':'submit','evidence':'本人交付'}, 2).status_code, 200)
        self.assertEqual(self.post(self.lead, 'TASK_ACTION', {'id':tid,'action':'verify','conclusion':'已复核'}, 3).status_code, 200)
        self.assertEqual(self.post(self.viewer, 'PROJECT_EDIT', {'name':'x'}, 4).status_code, 200)

    def test_pm_create_and_profile_bind_account_not_free_text(self):
        fields = {'name':'新建', 'code':'NEW'}
        tester_create = self.post(self.a, 'PROJECT_CREATE', {'name':'普通用户新建', 'code':'MEMBER-NEW'}, 0)
        self.assertEqual(tester_create.status_code, 200, tester_create.content[:300])
        self.assertEqual(Project.objects.get(name='普通用户新建').owner_id, self.a.pk)
        self.assertEqual(self.post(self.lead, 'PROJECT_CREATE', dict(fields, lead='tester-b'), 0).status_code, 400)
        self.assertFalse(Project.objects.filter(name='新建').exists())
        self.assertEqual(PmCommand.objects.count(), 1)
        result = self.post(self.viewer, 'PROJECT_CREATE', dict(fields, tester='展示姓名'), 0)
        self.assertEqual(result.status_code, 200, result.content[:300])
        created = Project.objects.get(name='新建')
        self.assertEqual(created.owner_id, self.viewer.pk)
        doc = created.pm_state.state['project']
        self.assertEqual((doc['lead'], doc['leadId']), (self.viewer.get_full_name(), f'user-{self.viewer.pk}'))
        self.assertTrue(all(t['ownerId'] == doc['leadId'] for t in doc['tasks']))
        self.assertEqual(self.post(self.lead, 'PROJECT_EDIT', {'name':self.p.name,'lead':'tester-a'}).status_code, 400)

    def test_core_and_pm_create_one_workflow_and_receipt_per_retry(self):
        from .models import ActivityLog

        core = '/api/v1/ui/projects/'
        self.client.force_login(self.viewer)
        fields = {'name': '平台创建', 'basis': '合同', 'tester': '甲'}
        key = str(uuid4())
        headers = {'HTTP_IDEMPOTENCY_KEY': key, 'content_type': 'application/json'}
        for _ in range(2):
            response = self.client.post(core, fields, **headers)
            self.assertEqual(response.status_code, 200, response.content)
        platform = Project.objects.get(pk=response.json()['data']['id'])
        self.assertEqual(self.client.post(core, dict(fields, ignore_https_errors=True), **headers).status_code, 409)
        reserved = dict(fields, name='拒绝创建', code='PRJ-999')
        self.assertEqual(self.client.post(core, reserved, content_type='application/json').status_code, 400)
        self.assertFalse(Project.objects.filter(name='拒绝创建').exists())
        pm_fields = dict(fields, name='PM 创建', code='P04-1')
        pm_key = str(uuid4())
        for _ in range(2):
            response = self.post(self.viewer, 'PROJECT_CREATE', pm_fields, 0, key=pm_key)
            self.assertEqual(response.status_code, 200, response.content)
        managed = Project.objects.get(pk=response.json()['data']['projectId'])
        for project, code in ((platform, f'PRJ-{platform.pk}'), (managed, 'P04-1')):
            state = project.pm_state
            doc = state.state['project']
            self.assertEqual((project.created_by, project.owner), (self.viewer, self.viewer))
            self.assertEqual((state.revision, state.code, doc['code']), (1, code, code))
            self.assertEqual((doc['basis'], doc['tester'], doc['name']), ('合同', '甲', project.name))
            self.assertEqual((len(doc['stages']), len(doc['tasks'])), (6, 16))
            self.assertEqual({t['ownerId'] for t in doc['tasks']}, {f'user-{self.viewer.pk}'})
            self.assertEqual(PmCommand.objects.filter(project=project).count(), 1)
            self.assertEqual(ActivityLog.objects.filter(project=project, action='create').count(), 1)

    def test_transfer_owner_preserves_membership_and_supervisor_boundary(self):
        from .models import ActivityLog

        path = f'/api/v1/ui/projects/{self.pid}/owner/'
        def transfer(actor, target):
            self.client.force_login(actor)
            return self.client.put(path, {'username': target.username}, content_type='application/json')

        self.assertEqual(transfer(self.viewer, self.a).status_code, 200)
        self.assertEqual(self.post(self.a, 'PROJECT_EDIT', {'name': '普通负责人办理'}, 2).status_code, 200)
        self.assertEqual(self.post(self.a, 'PROJECT_PAUSE', {'reason': '越权'}, 3).status_code, 403)
        self.assertEqual(transfer(self.a, self.b).status_code, 403)
        self.assertEqual(transfer(self.viewer, self.b).status_code, 200)
        self.assertEqual(transfer(self.viewer, self.b).status_code, 200)
        self.assertEqual(self.post(self.a, 'PROJECT_EDIT', {'name': '原负责人成员办理'}, 4).status_code, 200)
        self.p.members.remove(self.a)
        self.assertEqual(self.post(self.a, 'PROJECT_EDIT', {'name': '禁止'}, 5).status_code, 404)
        self.assertEqual(self.post(self.b, 'PROJECT_PAUSE', {'reason': '越权'}, 5).status_code, 403)
        audit = ActivityLog.objects.filter(project=self.p, action='transfer-owner').order_by('pk')
        self.assertEqual(audit.count(), 2)
        self.assertEqual(audit.last().actor, self.viewer)
        self.assertEqual(audit.last().detail, {'previous_owner_id': self.a.pk, 'owner_id': self.b.pk})
        state = PmState.objects.get(project=self.p)
        self.assertEqual(state.state['project']['lead'], self.b.get_full_name())
        for flag, value, status in [('archived', True, 409), ('classification', 'CONTROLLED', 403)]:
            state.state['project'][flag] = value
            state.save()
            self.assertEqual(transfer(self.viewer, self.a).status_code, status)
            self.assertEqual(Project.objects.get(pk=self.p.pk).owner_id, self.b.pk)
            self.assertEqual(audit.count(), 2)

    def test_legacy_project_participant_keeps_business_access_but_cannot_restore_after_demotion(self):
        self.assertEqual(self.snapshot(self.lead)['actor']['projectRoles'][self.pid], 'SUPERVISOR')
        PlatformAccount.objects.filter(user=self.lead).update(role='tester')
        payload = self.snapshot(self.lead)
        self.assertEqual(payload['actor']['role'], 'TESTER')
        self.assertEqual(payload['actor']['projectRoles'][self.pid], 'TESTER')
        self.assertEqual(len(payload['model']['projects'][0]['tasks']), 5)
        self.assertEqual({log['content'] for log in payload['model']['worklogs']}, {'log-a', 'log-b'})
        self.assertEqual(self.post(self.lead, 'PROJECT_EDIT', {'name':'x'}).status_code, 200)
        backup = self.client.get(self.url + 'backup/')
        self.assertEqual(backup.status_code, 200)
        package = signing.loads(backup.json()['data']['signed'], salt=pm.BACKUP_SALT)
        self.assertEqual([entry['id'] for entry in package['projects']], [self.pid])
        denied_restore = self.client.post(self.url + 'restore/', {'backup': {}}, content_type='application/json')
        self.assertEqual(denied_restore.status_code, 403)
        restored = self.client.post(self.url + 'restore/',
                                    {'backup': backup.json()['data'],
                                     'expectedRevisions': {self.pid: 2}},
                                    content_type='application/json')
        self.assertEqual(restored.status_code, 403)
        state = PmState.objects.get(project=self.p)
        self.assertEqual((state.revision, state.state['project']['name']), (2, 'x'))

    def test_participants_read_team_audit_and_attachments_within_project_scope(self):
        fields = {'title':'private issue', 'contract':'C', 'metric':'M', 'kind':'MISSING', 'missingReason':'x',
                  'owner':'同名', 'raisedBy':'同名', 'raisedAt':'2025-01-01'}
        uploaded = self.post(self.b, 'ISSUE_CREATE', fields, stage=f'{self.pid}-config',
                             file=SimpleUploadedFile('peer-only.txt', b'peer only'))
        self.assertEqual(uploaded.status_code, 200, uploaded.content[:500])
        file = PmEvidence.objects.get()
        path = f'{self.url}{self.pid}/attachments/{file.pk}/'
        self.assertEqual(self.client.get(path).status_code, 200)
        # Even one's own command may have captured unrelated state in a historical audit image.
        PmCommand.objects.create(request_id=uuid4(), project=self.p, actor=self.a, fingerprint='a'*64,
                                 audit={'type':'STAGE_INPUT', 'projectId':self.pid, 'before':{'tasks':['foreign audit secret']}})
        foreign = Project.objects.create(owner=self.viewer, name='外部项目')
        foreign_file = PmEvidence.objects.create(id=uuid4(), project=foreign, name='foreign.txt', content=b'foreign project secret')
        PmCommand.objects.create(request_id=uuid4(), project=foreign, actor=self.viewer, fingerprint='b'*64,
                                 audit={'type':'STAGE_INPUT', 'projectId':str(foreign.pk),
                                        'before':{'tasks':['foreign project secret']}})
        payload = self.snapshot(self.a)
        for visible in ('private issue', 'peer-only.txt', str(file.pk), 'foreign audit secret'):
            self.assertIn(visible, str(payload))
        self.assertNotIn('foreign project secret', str(payload))
        self.assertEqual(self.client.get(path).status_code, 200)
        foreign_path = f'{self.url}{foreign.pk}/attachments/{foreign_file.pk}/'
        self.assertEqual(self.client.get(foreign_path).status_code, 404)
        self.assertIn('private issue', str(self.snapshot(self.viewer)))
        self.assertEqual(self.client.get(path).status_code, 200)
        self.snapshot(self.lead)
        self.assertEqual(self.client.get(path).status_code, 200)

    def test_controlled_directory_and_backup_exclude_every_business_source(self):
        doc = self.state.state['project']
        doc['classification'] = 'CONTROLLED'
        self.state.save()
        other = Project.objects.create(owner=self.viewer, name='可备份')
        snapshot = self.snapshot(self.viewer)
        project = next(p for p in snapshot['model']['projects'] if p['id'] == self.pid)
        self.assertEqual(project['tasks'], [])
        self.assertNotIn('contract for participants', str(project))
        self.assertNotIn('负责人', str(project))
        self.assertEqual(snapshot['model']['worklogs'], [])
        data = signing.loads(self.client.get(self.url + 'backup/').json()['data']['signed'], salt=pm.BACKUP_SALT)
        self.assertEqual([p['id'] for p in data['projects']], [str(other.pk)])

    def test_gate_failure_does_not_report_hidden_counts(self):
        stage = self.state.state['project']['stages'][0]
        stage['issues'] = [{'id':'peer-issue', 'status':'OPEN', 'createdBy':f'user-{self.b.pk}'}]
        self.state.save()
        refused = self.post(self.a, 'STAGE_START', {}, stage=stage['id'])
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(refused.json()['data']['reason'], 'FORBIDDEN')
        self.assertNotIn('1 项未闭环', refused.json()['message'])
        self.assertFalse(PmCommand.objects.exists())

    def test_management_receipt_replay_is_reauthorized_after_demotion(self):
        key = str(uuid4())
        self.assertEqual(self.post(self.lead, 'PROJECT_PAUSE', {'reason':'核对'}, key=key).status_code, 200)
        PlatformAccount.objects.filter(user=self.lead).update(role='tester')
        self.assertEqual(self.post(self.lead, 'PROJECT_PAUSE', {'reason':'核对'}, key=key).status_code, 403)
        self.assertEqual(PmCommand.objects.count(), 1)

    def test_submitter_withdraws_once_and_conflicting_review_loses(self):
        tid = 'legacy-mine'
        submit = {'id': tid, 'action': 'submit', 'evidence': '交付记录'}
        withdraw = {'id': tid, 'action': 'withdraw'}
        review = {'id': tid, 'action': 'verify', 'conclusion': '核验'}
        submitted = self.post(self.a, 'TASK_ACTION', submit)
        self.assertEqual(submitted.status_code, 200)
        task = next(t for t in submitted.json()['data']['model']['projects'][0]['tasks'] if t['id'] == tid)
        self.assertEqual(task['submittedBy'], self.mine)
        self.assertTrue(task['canWithdraw'])
        self.assertEqual(self.post(self.lead, 'TASK_ACTION', withdraw, 2).status_code, 403)
        key = str(uuid4())
        for _ in range(2):
            self.assertEqual(self.post(self.a, 'TASK_ACTION', withdraw, 2, key=key).status_code, 200)
        receipt = PmCommand.objects.get(request_id=key)
        self.assertEqual(receipt.actor_id, self.a.pk)
        self.assertEqual(receipt.audit['before']['status'], 'IN_REVIEW')
        self.assertEqual(receipt.audit['after']['status'], 'IN_PROGRESS')
        self.assertEqual(receipt.audit['details']['action'], 'withdraw')
        self.assertFalse(receipt.audit['after'].get('verifiedBy'))
        self.assertEqual(self.post(self.lead, 'TASK_ACTION', review, 2).status_code, 409)
        self.assertEqual(self.post(self.a, 'TASK_ACTION', withdraw, 3).status_code, 400)
        self.assertEqual(self.post(self.a, 'TASK_ACTION', submit, 3).status_code, 200)
        self.assertEqual(self.post(self.lead, 'TASK_ACTION', review, 4).status_code, 200)
        self.assertEqual(self.post(self.a, 'TASK_ACTION', withdraw, 4).status_code, 409)
        self.assertEqual(PmCommand.objects.count(), 4)

    def test_current_revision_withdraw_after_review_preserves_state_and_receipts(self):
        tid = 'legacy-mine'
        for action, status in [('reject', 'IN_PROGRESS'), ('verify', 'DONE')]:
            with self.subTest(action=action):
                self.state.refresh_from_db()
                submit = {'id': tid, 'action': 'submit', 'evidence': '交付记录'}
                self.assertEqual(self.post(self.a, 'TASK_ACTION', submit, self.state.revision).status_code, 200)
                review = {'id': tid, 'action': action, 'conclusion': '核验结论'}
                self.assertEqual(self.post(self.lead, 'TASK_ACTION', review, self.state.revision + 1).status_code, 200)
                self.state.refresh_from_db()
                revision, state = self.state.revision, self.state.state
                task = next(t for t in state['project']['tasks'] if t['id'] == tid)
                self.assertEqual(task['status'], status)
                receipts = PmCommand.objects.filter(project=self.p)
                count = receipts.count()
                denied = self.post(self.a, 'TASK_ACTION', {'id': tid, 'action': 'withdraw'}, revision)
                self.assertEqual(denied.status_code, 400)
                self.state.refresh_from_db()
                self.assertEqual((self.state.revision, self.state.state, receipts.count()), (revision, state, count))

    def test_supervisor_snapshot_traces_first_evidence_after_resubmission(self):
        tid = 'legacy-mine'
        submit = {'id': tid, 'action': 'submit', 'evidence': '第一版交付证据'}
        self.assertEqual(self.post(self.a, 'TASK_ACTION', submit).status_code, 200)
        self.assertEqual(self.post(self.a, 'TASK_ACTION', {'id': tid, 'action': 'withdraw'}, 2).status_code, 200)
        revised = dict(submit, evidence='第二版交付证据')
        self.assertEqual(self.post(self.a, 'TASK_ACTION', revised, 3).status_code, 200)
        model = self.snapshot(self.viewer)['model']
        task = next(t for t in model['projects'][0]['tasks'] if t['id'] == tid)
        self.assertEqual(task['evidence'], revised['evidence'])
        submissions = [a for a in model['audit'] if a['objectId'] == tid and a['details']['action'] == 'submit']
        self.assertEqual([a['after']['evidence'] for a in submissions], [revised['evidence'], submit['evidence']])

    def test_legacy_withdraw_uses_unique_contributor_even_after_owner_change(self):
        task = self.state.state['project']['tasks'][0]
        task.update(ownerId=f'user-{self.b.pk}', status='IN_REVIEW', contributors=[self.mine])
        self.state.save()
        withdraw = {'id': task['id'], 'action': 'withdraw'}
        self.assertEqual(self.post(self.b, 'TASK_ACTION', withdraw).status_code, 403)
        self.assertEqual(self.post(self.a, 'TASK_ACTION', withdraw).status_code, 200)
        self.assertEqual(PmCommand.objects.get().audit['after']['submittedBy'], self.mine)

    def test_legacy_submission_without_contributors_cannot_be_self_reviewed(self):
        task = self.state.state['project']['tasks'][0]
        task.update(ownerId=f'user-{self.lead.pk}', status='IN_REVIEW', contributors=[])
        self.state.save()
        self.assertEqual(self.post(self.lead, 'TASK_ACTION', {'id': task['id'], 'action': 'withdraw'}).status_code, 403)
        response = self.post(self.lead, 'TASK_ACTION', {'id':task['id'], 'action':'verify', 'conclusion':'核验'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['data']['reason'], 'SELF_REVIEW')

    def test_project_stage_shows_team_progress_and_preserves_identity_bound_actions(self):
        stage = self.state.state['project']['stages'][0]
        stage['issues'] = [{'id':'assigned', 'title':'我需整改', 'owner':'tester-a', 'createdBy':f'user-{self.b.pk}',
                            'kind':'MISSING','status':'OPEN','history':[{'detail':'other activity'}],
                            'attachmentName':'private-owner-file'}]
        stage['batches'] = [{'id':'batch', 'cases':[], 'results':{
            'A':{'actorId':self.mine,'actual':'我的实测'}, 'B':{'actorId':f'user-{self.b.pk}','actual':'他人实测'}},
            'resultHistory':[{'actual':'旧实测'}]}]
        self.state.save()
        payload = self.snapshot(self.a)['model']['projects'][0]
        self.assertIn('我需整改', str(payload))
        self.assertIn('我的实测', str(payload))
        for visible in ('other activity','private-owner-file','他人实测','旧实测'):
            self.assertIn(visible,str(payload))

    def test_project_member_can_register_peer_defect_fix(self):
        stage = self.state.state['project']['stages'][0]
        stage['defects'] = [{'id': 'private-fix', 'title': '同事缺陷', 'status': 'OPEN', 'ownerId': f'user-{self.b.pk}',
                                 'owner': self.b.username, 'createdBy': f'user-{self.b.pk}', 'history': []}]
        self.state.save()
        data = {'id':'private-fix', 'action':'fix', 'fixBuild':'v2', 'evidence':'办理记录'}
        self.p.members.remove(self.a)
        self.assertEqual(self.post(self.a, 'DEFECT_ACTION', data, stage=stage['id']).status_code, 404)
        self.p.members.add(self.a)
        self.assertEqual(self.post(self.a, 'DEFECT_ACTION', data, stage=stage['id']).status_code, 200)

    def test_closed_issue_requires_supervisor_to_reopen(self):
        stage = self.state.state['project']['stages'][0]
        stage['issues'] = [{'id': 'reviewed', 'title': '已关闭的问题', 'status': 'CLOSED', 'owner': '旧名', 'ownerId': self.mine,
                                'createdBy': f'user-{self.lead.pk}', 'history': [], 'contributors': []}]
        self.state.save()
        data = {'id':'reviewed','action':'reopen','reason':'新一版再次出现'}
        self.assertEqual(self.post(self.a, 'ISSUE_ACTION', data, stage=stage['id']).status_code, 403)
        self.assertEqual(self.post(self.lead, 'ISSUE_ACTION', data, stage=stage['id']).status_code, 200)

    def test_task_linked_work_log_reuses_pm_identity_and_not_global_progress_access(self):
        base = f'/api/v1/mgmt/{self.pid}/work-logs/'
        def record(who, tid):
            self.client.force_login(who)
            return self.client.post(base, {'work_date':'2025-01-01','stage':'configuration','task_id':None,
                'pm_task_id':tid, 'content':'本人进展','outcome':'核对完成'}, content_type='application/json',
                HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        for target in ('private-peer','ambiguous','unresolved-id'):
            result = record(self.a, target)
            self.assertIn(result.status_code, (400,403,404), target)
        self.assertIn(record(self.viewer,'mine').status_code, (400,403,404))
        self.assertFalse(WorkLog.objects.filter(content='本人进展').exists())
        self.assertEqual(record(self.a, 'legacy-mine').status_code, 201)
        self.assertEqual(WorkLog.objects.filter(content='本人进展').count(), 1)

    def test_ordinary_project_owner_is_resolved_as_formal_lead_without_review_access(self):
        PlatformAccount.objects.filter(user=self.lead).update(role='tester')
        detail = self.state.state['project']
        detail.update({k: '已登记' for k in ('basis','knownAt','knownEvidence','start','end','chief','lead','product','technical','tester')})
        self.state.save()
        operator = get_user_model().objects.create_user('operations',is_staff=True)
        PlatformAccount.objects.create(user=operator, role='supervisor')
        check = self.post(operator, 'STAGE_START', {}, stage=detail['stages'][0]['id'])
        self.assertEqual(check.status_code, 400, check.content[:500])
        self.assertEqual(check.json()['data']['reason'], 'GATE_BLOCKED')
        self.assertNotIn('项目依据与五类责任齐全', check.json()['message'])
        row, = self.snapshot(self.lead)['model']['projects']
        self.assertEqual(row['lead'], self.lead.get_full_name())
        self.assertEqual(row['leadId'], f'user-{self.lead.pk}')
        self.assertEqual(Project.objects.get(pk=self.p.pk).owner_id, self.lead.pk)

    def test_ambiguous_legacy_name_is_visible_but_not_assignable_after_namesake_deactivated(self):
        get_user_model().objects.filter(pk=self.b.pk).update(is_active=False)
        model = self.snapshot(self.a)['model']
        ambiguous = next(t for t in model['projects'][0]['tasks'] if t['id'] == 'ambiguous')
        self.assertIsNone(ambiguous['ownerId'])
        self.assertFalse(ambiguous['canRecord'])
        self.assertEqual(self.post(self.a, 'TASK_ACTION', {'id':'ambiguous', 'action':'start'}).status_code, 404)

    def test_project_actor_and_cached_receipts_never_upgrade_a_read_only_supervisor(self):
        self.assertEqual(pm.actor(self.viewer)['role'], 'SUPERVISOR')
        self.assertEqual(pm.actor(self.viewer, self.p)['role'], 'SUPERVISOR')
        self.p.members.add(self.viewer)
        self.assertEqual(pm.actor(self.viewer, self.p)['role'], 'SUPERVISOR')
        key = str(uuid4())
        data = {'title':'自己的任务','ownerId':f'user-{self.viewer.pk}'}
        self.assertEqual(self.post(self.viewer, 'TASK_CREATE', data, key=key).status_code, 200)
        self.p.members.remove(self.viewer)
        self.assertEqual(self.post(self.viewer, 'TASK_CREATE', data, key=key).status_code, 200)
        self.assertEqual(PmCommand.objects.count(), 1)

    def test_task_audit_is_visible_to_project_participants(self):
        stage_id = self.state.state['project']['stages'][0]['id']
        response = self.post(self.lead, 'TASK_CREATE', {'title':'待测任务','ownerId':self.mine,'stageId':stage_id})
        self.assertEqual(response.status_code, 200)
        task_id = response.json()['data']['model']['projects'][0]['tasks'][-1]['id']
        audit = PmCommand.objects.get().audit
        self.assertEqual((audit['objectId'], audit['stageId']), (task_id, stage_id))
        self.assertEqual(audit['before'], {})
        self.assertEqual(audit['after']['id'], task_id)
        self.assertNotIn('unscoped legacy narrative', str(audit))
        result = self.post(self.a, 'TASK_ACTION', {'id':task_id, 'action':'start'}, rev=2)
        self.assertEqual(result.status_code, 200)
        visible = result.json()['data']['model']['audit']
        self.assertEqual([(a['type'],a['stageId']) for a in visible], [('TASK_ACTION',stage_id),('TASK_CREATE',stage_id)])
        peer_audit = self.snapshot(self.b)['model']['audit']
        self.assertEqual([(a['type'], a['stageId']) for a in peer_audit],
                         [('TASK_ACTION', stage_id), ('TASK_CREATE', stage_id)])

    def test_private_progress_payloads_are_not_cacheable_between_sessions(self):
        self.client.force_login(self.a)
        response = self.client.get(self.url)
        self.assertIn('no-store', response.headers.get('Cache-Control',''))
        result = self.post(self.a,'TASK_ACTION',{'id':'legacy-mine','action':'start'})
        self.assertEqual(result.status_code, 200)
        self.assertIn('no-store', result.headers.get('Cache-Control',''))
