import json
import os
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import TestCase
from requests import Response

from apps.api_test.models import ApiCollection, ApiEnvironment, ApiRequest, ApiRun
from apps.core.models import PlatformAccount, Project
from apps.test_mgmt.factory_samples import legacy_rows
from apps.test_mgmt.models import DataSet, ReportArtifact

from .models import PerfRun, PerfScenario


class ChainFixture:
    base = 'https://manual-qa.example.test'
    simulate = True

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user('chain-owner')
        PlatformAccount.objects.create(user=self.user, role=PlatformAccount.Role.SUPERVISOR)
        self.project = Project.objects.create(name='QA chain', owner=self.user)
        self.client.force_login(self.user)
        self.root = f'/api/v1/mgmt/{self.project.pk}/'
        self.env = ApiEnvironment.objects.create(project=self.project, name='QA', base_url=self.base)
        self.collection = ApiCollection.objects.create(project=self.project, name='reads')
        self.endpoint = self.base + '/items'
        self.scenario = self.scenario_for(self.endpoint)
        self.request = ApiRequest.objects.create(collection=self.collection, name='read item', path='/items',
                                                query={'key': '{{value}}'}, expected_status=204)
        self.dataset = DataSet.objects.create(project=self.project, name='rows', schema=['value'],
                                              rows=[{'value': 'private-one'}, {'value': 'private-two'}])
        self.allow({self.endpoint: ['GET'], self.base + '/create': ['POST'], self.base + '/other': ['GET']})
        self.hits = []
        if self.simulate:
            self.wire = self.enterContext(patch('requests.sessions.Session.request', autospec=True, side_effect=self.exchange))

    def scenario_for(self, url):
        return PerfScenario.objects.create(project=self.project, name='read probe', endpoint=url,
                                           users=1, duration_seconds=1, ramp_up_seconds=0)

    def allow(self, targets):
        self.enterContext(patch.dict(os.environ, {'QUALITY_HTTP_TARGETS': json.dumps({str(self.project.pk): targets})}))

    def exchange(self, session, method, url, **kwargs):
        self.hits.append((method, url, kwargs.get('params'), kwargs.get('headers')))
        self.assertFalse(session.trust_env)
        self.assertIs(kwargs['allow_redirects'], False)
        response = Response()
        response.status_code = 204 if method == 'GET' else 200
        response._content, response._content_consumed = b'', True
        return response

    def post(self, path, data, expected=200, **headers):
        response = self.client.post(self.root + path + '/', data, content_type='application/json', **headers)
        self.assertEqual(response.status_code, expected, response.content)
        return response.json()['data']

    def get(self, path):
        response = self.client.get(self.root + path + '/')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['data']

    def manual(self):
        result = self.post('actions/api', {'id': self.collection.pk, 'environment_id': self.env.pk,
                                           'dataset_id': self.dataset.pk})
        return ReportArtifact.objects.get(pk=result['report_id']).summary['run_id']

    def linked(self, pk, expected=200, *, kind='manual', scenario=None, **headers):
        return self.post('actions/perf', {'id': (scenario or self.scenario).pk, 'upstream': {'kind': kind, 'id': pk}},
                         expected, **headers)


class ManualChainTests(ChainFixture, TestCase):
    def test_actual_read_inputs_frozen_provenance_and_click_replay(self):
        ApiRequest.objects.create(collection=self.collection, name='prepare', method='POST', path='/create')
        row_ids = [row['row_id'] for row in legacy_rows(self.dataset)]
        run = self.manual()
        self.assertEqual(len(self.hits), 4)
        self.assertIs(self.get(f'api-runs/{run}')['perf_eligible'], True)
        self.assertIs(self.get('api-runs')['results'][0]['perf_eligible'], True)
        self.assertEqual(len(self.hits), 4)
        self.dataset.rows = [{'value': 'changed-after-run'}]
        self.dataset.save()
        self.request.query = {'key': 'changed-after-run'}
        self.request.save()
        result = self.linked(run)
        self.assertEqual(result['status'], 'passed')
        samples = self.hits[4:]
        self.assertGreaterEqual(len(samples), 2)
        self.assertLessEqual(len(samples), 16)
        self.assertTrue(all(method == 'GET' and url == self.endpoint for method, url, *_ in samples))
        self.assertEqual([hit[2] for hit in samples[:2]], [{'key': 'private-one'}, {'key': 'private-two'}])
        record = self.get(f'perf-runs/{result["run_id"]}')
        report = self.get(f'reports/{result["report_id"]}')
        source = record['provenance']
        self.assertEqual(source, report['provenance'])
        self.assertEqual((source['upstream_kind'], source['upstream_id'], source['environment_id']),
                         ('manual', run, self.env.pk))
        self.assertEqual((source['sample']['dataset_id'], source['sample']['row_ids']), (self.dataset.pk, row_ids))
        self.assertRegex(source['sample']['digest'], r'^[a-f0-9]{64}$')
        self.assertEqual(source['budget']['upstream_calls'], 4)
        self.assertEqual(record['metrics']['total'], len(samples))
        for public in (self.get(f'api-runs/{run}'), record, report):
            self.assertNotIn('private-', json.dumps(public))
        self.assertEqual(self.linked(run, HTTP_IDEMPOTENCY_KEY=str(uuid4())), result)
        self.assertEqual(len(self.hits), 4 + len(samples))
        self.assertEqual(PerfRun.objects.count(), 1)

    def test_invalid_upstream_never_falls_back_to_standalone(self):
        for bad in (None, [], {}, {'kind': 'manual', 'id': True}, {'kind': 'manual', 'id': 0},
                    {'kind': 'other', 'id': 1}, {'kind': 'contract', 'id': '1'},
                    {'kind': 'manual', 'id': 1, 'url': self.endpoint}):
            with self.subTest(bad=bad):
                self.post('actions/perf', {'id': self.scenario.pk, 'upstream': bad}, 400)
        self.assertEqual(self.hits, [])
        self.assertFalse(PerfRun.objects.exists())

    def test_historical_pass_without_snapshot_is_not_an_execution_plan(self):
        past = ApiRun.objects.create(collection=self.collection, environment=self.env, status='passed',
                                     total=1, passed=1, summary={'checks': [{'outcome': 'passed', 'row': 1}]})
        self.assertIs(self.get(f'api-runs/{past.pk}')['perf_eligible'], False)
        self.linked(past.pk, 409)
        self.assertEqual(self.hits, [])

    def test_18_and_20_share_one_chain_budget_even_across_scenarios(self):
        for count in (18, 20):
            self.dataset.rows = [{'value': f'row-{i}'} for i in range(count)]
            self.dataset.save()
            run = self.manual()
            self.assertIs(self.get(f'api-runs/{run}')['perf_eligible'], count == 18)
            self.hits.clear()
            if count == 18:
                self.linked(run)
                self.assertEqual(len(self.hits), 2)
                self.hits.clear()
                self.linked(run, 409, scenario=self.scenario_for(self.endpoint))
            else:
                self.linked(run, 409)
            self.assertEqual(self.hits, [])

    def test_independent_path_keeps_null_source(self):
        result = self.post('actions/perf', {'id': self.scenario.pk})
        self.assertIsNone(self.get('perf-runs')['results'][0]['provenance'])
        self.assertIsNone(self.get(f'reports/{result["report_id"]}')['provenance'])

    def test_approval_environment_scope_capacity_and_status_fail_closed(self):
        from apps.test_mgmt.delivery_models import DeliveryEnvironment

        pk = self.manual()
        self.hits.clear()
        wrong = self.scenario_for(self.base + '/other')
        self.linked(pk, 409, scenario=wrong)
        foreign = Project.objects.create(name='other', owner=self.user)
        foreign_scenario = PerfScenario.objects.create(project=foreign, name='other', endpoint=self.endpoint)
        self.linked(pk, 404, scenario=foreign_scenario)
        self.root = f'/api/v1/mgmt/{foreign.pk}/'
        self.linked(pk, 404, scenario=foreign_scenario)
        self.root = f'/api/v1/mgmt/{self.project.pk}/'
        for field, value in [('users', 5), ('duration_seconds', 11), ('ramp_up_seconds', 6), ('users', 0)]:
            previous = getattr(self.scenario, field)
            PerfScenario.objects.filter(pk=self.scenario.pk).update(**{field: value})
            self.linked(pk, 409)
            PerfScenario.objects.filter(pk=self.scenario.pk).update(**{field: previous})
        for status in ('failed', 'running', 'unconfirmed', ''):
            ApiRun.objects.filter(pk=pk).update(status=status)
            self.assertIs(self.get(f'api-runs/{pk}')['perf_eligible'], False)
            self.linked(pk, 409)
        ApiRun.objects.filter(pk=pk).update(status='passed')
        with patch.dict(os.environ, {'QUALITY_HTTP_TARGETS': '{}'}):
            self.assertIs(self.get(f'api-runs/{pk}')['perf_eligible'], False)
            self.linked(pk, 409)
        for updates in ({'enabled': False}, {'base_url': self.base + '/elsewhere'}):
            ApiEnvironment.objects.filter(pk=self.env.pk).update(**updates)
            self.linked(pk, 409)
            ApiEnvironment.objects.filter(pk=self.env.pk).update(base_url=self.base, enabled=True)
        DeliveryEnvironment.objects.create(project=self.project, name='now managed', target='qa', access_url=self.base)
        self.linked(pk, 409)
        self.assertEqual(self.hits, [])

    def test_write_only_missing_input_and_first_failed_read_do_not_fan_out(self):
        self.request.method, self.request.path, self.request.expected_status = 'POST', '/create', 200
        self.request.save()
        write = self.manual()
        self.assertIs(self.get(f'api-runs/{write}')['perf_eligible'], False)
        self.hits.clear()
        self.linked(write, 409)
        self.request.method, self.request.path, self.request.expected_status = 'GET', '/items', 204
        self.request.save()
        self.dataset.rows = [{}]
        self.dataset.save()
        self.post('actions/api', {'id': self.collection.pk, 'environment_id': self.env.pk, 'dataset_id': self.dataset.pk}, 400)
        self.assertEqual(len(self.hits), 0)
        self.dataset.rows = [{'value': 0}, {'value': ''}]
        self.dataset.save()
        pk = self.manual()
        def timeout(*args, **kwargs):
            from requests import Timeout
            self.hits.append('timeout')
            raise Timeout('do-not-publish-transport-details')
        self.wire.side_effect = timeout
        failed = self.linked(pk)
        self.assertEqual(failed['status'], 'failed')
        self.assertEqual(self.get(f'perf-runs/{failed["run_id"]}')['metrics']['total'], 1)
        self.assertEqual(self.linked(pk), failed)
        self.assertEqual(self.hits.count('timeout'), 1)
        self.assertNotIn('do-not-publish', json.dumps(self.get(f'reports/{failed["report_id"]}')))

    def test_budget_exhaustion_is_visible_but_completed_result_still_replays(self):
        self.dataset.rows = [{'value': i} for i in range(19)]
        self.dataset.save()
        pk = self.manual()
        first = self.linked(pk)
        self.assertIs(self.get(f'api-runs/{pk}')['perf_eligible'], False)
        self.assertEqual(self.linked(pk), first)
        self.assertEqual(len(self.hits), 20)

    def test_malformed_allowlist_and_partially_unsafe_inputs_are_not_load_test_plans(self):
        pk = self.manual()
        self.allow({self.endpoint: 'GET'})
        self.assertIs(self.get(f'api-runs/{pk}')['perf_eligible'], False)
        self.linked(pk, 409)
        self.allow({self.endpoint: ['GET']})
        self.dataset.rows = [{'value': 'valid'}, {'value': 'Bearer private-token'}]
        self.dataset.save()
        pk = self.manual()
        self.assertIs(self.get(f'api-runs/{pk}')['perf_eligible'], False)
        self.linked(pk, 409)
        source = ApiRun.objects.get(pk=pk)
        self.assertNotIn('private-token', json.dumps([source.perf_snapshot, source.summary]))
        self.assertEqual(len(self.hits), 4)

    def test_unknown_cost_or_missing_report_commit_cannot_be_retried(self):
        pk = self.manual()
        run = ApiRun.objects.get(pk=pk)
        snapshot = run.perf_snapshot.copy()
        run.perf_snapshot = {k: v for k, v in snapshot.items() if k != 'costs'}
        run.save()
        self.assertIs(self.get(f'api-runs/{pk}')['perf_eligible'], False)
        self.linked(pk, 409)
        self.assertEqual(len(self.hits), 2)
        ApiRun.objects.filter(pk=pk).update(perf_snapshot=snapshot)
        key = {'HTTP_IDEMPOTENCY_KEY': str(uuid4())}
        with patch('apps.test_mgmt.actions.publish_report', side_effect=OSError('lost local commit')):
            first = self.linked(pk, 409, **key)
        count = len(self.hits)
        self.assertGreater(count, 2)
        self.assertEqual(first['state'], 'unconfirmed')
        self.assertEqual(self.linked(pk, 409, **key), first)
        self.assertEqual(self.linked(pk, 409), first)
        self.assertEqual(len(self.hits), count)
        self.assertFalse(ReportArtifact.objects.filter(source='perf').exists())

    def test_unrelated_database_fault_is_not_reported_as_claim_contention(self):
        from django.db import OperationalError

        self.dataset.rows = [{'value': i} for i in range(19)]
        self.dataset.save()
        pk = self.manual()
        fault = OperationalError('unrelated database fault')
        with patch('apps.test_mgmt.actions.publish_report', side_effect=fault), self.assertRaises(OperationalError) as error:
            self.linked(pk)
        self.assertIs(error.exception, fault)
        run = PerfRun.objects.get(upstream_id=pk)
        self.assertEqual(run.status, 'unconfirmed')
        self.assertEqual(self.linked(pk, 409), {'run_id': run.pk, 'state': 'unconfirmed'})
        self.assertEqual(len(self.hits), 20)

    def test_legacy_action_receipt_is_not_proof_of_a_linked_result(self):
        from hashlib import sha256

        from apps.test_mgmt.models import ActionReceipt

        pk = self.manual()
        key = uuid4()
        body = {'id': self.scenario.pk, 'upstream': {'kind': 'manual', 'id': pk}}
        fingerprint = sha256(json.dumps(['perf', body], sort_keys=True).encode()).hexdigest()
        ActionReceipt.objects.create(project=self.project, owner=self.user, key=key, fingerprint=fingerprint,
                                     http_status=200, response={'code': 0, 'data': {'report_id': 999, 'status': 'passed'}})
        result = self.linked(pk, 409, HTTP_IDEMPOTENCY_KEY=str(key))
        self.assertEqual(result['state'], 'unconfirmed')
        self.assertEqual(len(self.hits), 2)

    def test_secret_environment_reference_is_not_copied_into_replay_storage(self):
        self.env.variables = {'api_token': 'unmarked-private-credential'}
        self.env.save()
        self.request.query = {'id': '{{api_token}}'}
        self.request.save()
        pk = self.manual()
        self.assertIs(self.get(f'api-runs/{pk}')['perf_eligible'], False)
        self.linked(pk, 409)
        self.assertNotIn('unmarked-private', str(ApiRun.objects.get(pk=pk).perf_snapshot))
        self.assertEqual(len(self.hits), 2)

    def test_manual_and_both_perf_entries_reject_malformed_project_and_method_grants(self):
        pk = self.manual()
        self.hits.clear()
        project = str(self.project.pk)
        manual = {'id': self.collection.pk, 'environment_id': self.env.pk, 'dataset_id': self.dataset.pk}
        grants = ('{', 'null', '[]', json.dumps({project: []}), json.dumps({self.endpoint: ['GET']}),
                  *(json.dumps({project: {self.endpoint: value}}) for value in
                    ('GET', 'GET,POST', {'GET': True}, ['GET', None], ['GET', '*'])))
        for raw in grants:
            with self.subTest(config=raw), patch.dict(os.environ, {'QUALITY_HTTP_TARGETS': raw}):
                self.post('actions/api', manual, 400)
                self.post('actions/perf', {'id': self.scenario.pk}, 400)
                self.linked(pk, 409)
                self.assertIs(self.get(f'api-runs/{pk}')['perf_eligible'], False)
        self.assertEqual(self.hits, [])
        self.assertFalse(PerfRun.objects.exists())

    def test_foreign_managed_environment_rejects_manual_batch_before_any_request(self):
        from apps.test_mgmt.delivery_models import DeliveryEnvironment

        # The snapshot predates registration. Neither repeating the source nor linking it is allowed.
        pk = self.manual()
        other = Project.objects.create(name='separate QA', owner=self.user)
        DeliveryEnvironment.objects.create(project=other, name='their lease', target='qa', access_url=self.endpoint)
        self.hits.clear()
        self.assertIs(self.get(f'api-runs/{pk}')['perf_eligible'], False)
        self.linked(pk, 409)
        self.post('actions/api', {'id': self.collection.pk, 'environment_id': self.env.pk,
                                  'dataset_id': self.dataset.pk}, 409)
        self.request.path = '/items-sibling'
        self.request.save()
        blocked = ApiRequest.objects.create(collection=self.collection, name='leased child', path='/items/child')
        self.allow({self.base + '/items-sibling': ['GET'], self.base + '/items/child': ['GET']})
        self.post('actions/api', {'id': self.collection.pk, 'environment_id': self.env.pk,
                                  'dataset_id': self.dataset.pk}, 409)
        self.assertEqual(self.hits, [])
        blocked.delete()
        self.manual()
        self.assertEqual([hit[1] for hit in self.hits], [self.base + '/items-sibling'] * 2)

    def test_manual_managed_scope_does_not_depend_on_url_spelling(self):
        from apps.test_mgmt.delivery_models import DeliveryEnvironment

        other = Project.objects.create(name='leased QA', owner=self.user)
        DeliveryEnvironment.objects.create(project=other, name='registered', target='qa', access_url=self.endpoint)
        for base, path in ((self.base + '.:443', '/items'), (self.base, '/public/../items'), (self.base, '/%69tems')):
            with self.subTest(base=base, path=path):
                self.env.base_url, self.request.path = base, path
                self.env.save()
                self.request.save()
                self.allow({base + path: ['GET']})
                self.post('actions/api', {'id': self.collection.pk, 'environment_id': self.env.pk,
                                          'dataset_id': self.dataset.pk}, 409)
        self.assertFalse(self.hits)

    def test_tester_owner_or_member_can_dispatch_and_replay_but_outsider_cannot(self):
        pk = self.manual()
        outsider = User.objects.create_user('chain-outsider')
        self.client.force_login(outsider)
        self.linked(pk, 404)
        self.assertEqual(len(self.hits), 2)
        member = User.objects.create_user('member-without-profile')
        self.project.members.add(member)
        self.client.force_login(member)
        result = self.linked(pk)
        hit_count = len(self.hits)
        self.assertGreater(hit_count, 2)
        self.project.owner = member
        self.project.save()
        self.assertEqual(self.linked(pk), result)
        self.assertEqual(len(self.hits), hit_count)
        self.client.force_login(outsider)
        self.linked(pk, 404)
        self.assertEqual(len(self.hits), hit_count)
