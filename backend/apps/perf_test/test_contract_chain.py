import json
import os
from unittest.mock import patch

from django.test import TestCase

from apps.api_test.contracts import apply_preview, create_preview, save_scenario
from apps.api_test.test_contract_schema import contract, response
from apps.test_mgmt import factory
from apps.test_mgmt.delivery_models import (
    DeliveryEnvironment,
    DeliveryUse,
    TestSubmission,
)
from apps.test_mgmt.models import ManagedTestCase

from .test_chain import ChainFixture


class ContractChainTests(ChainFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.delivery_base = 'https://submission-qa.example.test/shop'
        self.concrete = self.delivery_base + '/items/7'
        self.scenario.endpoint = self.concrete
        self.scenario.save()
        self.delivery = DeliveryEnvironment.objects.create(project=self.project, name='QA', target='qa',
                                                           access_url=self.delivery_base, mode='shared')
        self.sub = TestSubmission.objects.create(project=self.project, environment=self.delivery, requested_sha='a' * 40,
                                                 actual_sha='a' * 40, access_url=self.delivery_base, status='ready')
        self.delivery.current_submission = self.sub
        self.delivery.save()
        self.health = self.enterContext(patch('apps.test_mgmt.delivery.health', return_value=('ready', self.sub.actual_sha)))
        self.approvals = {str(self.project.pk): {'targets': {'qa': {'access_url': self.delivery_base,
                        'health_url': self.delivery_base + '/version', 'headers_env': 'CHAIN_FIXTURE_HEADERS'}}}}
        self.enterContext(patch.dict(os.environ, {'QUALITY_DELIVERY_APPROVALS': json.dumps(self.approvals),
                                                 'CHAIN_FIXTURE_HEADERS': '{"Authorization":"Bearer fixture-auth"}'}))
        self.allowed = {self.delivery_base + '/items/{id}': ['GET'], self.delivery_base + '/setup': ['POST']}
        self.allow({**self.allowed, self.concrete: ['GET']})
        case = ManagedTestCase.objects.create(project=self.project, case_id='QA-CHAIN', name='read back', case_type='api')
        spec = contract({'/setup': {'post': {'responses': {'200': response()}}}, '/items/{id}': {'get': {
            'parameters': [{'in': 'query', 'name': 'q', 'schema': {'type': 'string'}}], 'responses': {'204': response()}}}})
        self.revision = apply_preview(self.project, self.user, create_preview(self.project, self.user, self.sub, 'manual', spec, '').pk, [])
        self.api = save_scenario(self.project, self.user, None, {'name': 'read after write', 'case_id': case.id, 'steps': [
            {'key': 'setup', 'operation_id': self.revision.operation_ids['POST /setup']},
            {'key': 'read', 'operation_id': self.revision.operation_ids['GET /items/{id}'],
             'path': {'id': '7'}, 'query': {'q': '{{data.value}}'}, 'depends_on': ['setup']}]})
        self.version = factory.create_template(self.project, self.user, {'name': 'versioned rows', 'dataset_id': self.dataset.pk})
        self.row = self.version.rows[1]['row_id']

    def source(self):
        return self.post(f'contracts/scenarios/{self.api.pk}/runs', {'submission_id': self.sub.pk,
                         'selection': {'template_version_id': self.version.pk, 'row_ids': [self.row]}}, 201)['id']

    def test_malformed_contract_grants_are_4xx_without_a_health_request(self):
        path = f'contracts/scenarios/{self.api.pk}/runs'
        body = {'submission_id': self.sub.pk, 'selection': {'dataset_id': self.dataset.pk}}
        for methods in ('GET', {'GET': True}, ['GET', None]):
            with self.subTest(methods=methods):
                self.allow({**self.allowed, self.delivery_base + '/items/{id}': methods})
                self.post(path + '/preview', body, 400)
                self.post(path, body, 400)
        self.health.assert_not_called()
        self.assertEqual(self.hits, [])
        self.assertFalse(DeliveryUse.objects.exists())

    def test_recipe_and_case_plan_over_limit_is_denied_before_acquiring_a_lease(self):
        preset = factory.cancellation_preset('pending')
        recipe = factory.create_recipe(self.project, self.user, preset)
        path = f'contracts/scenarios/{self.api.pk}/runs'
        body = {'submission_id': self.sub.pk, 'selection': {'dataset_id': self.dataset.pk, 'recipe_id': recipe.pk}}
        with patch('apps.test_mgmt.factory_runs.exchange') as prepare:
            for rows in (5, 6):
                self.dataset.rows = [{'value': str(i)} for i in range(rows)]
                self.dataset.save()
                for suffix in ('/preview', ''):
                    with self.subTest(rows=rows, suffix=suffix):
                        cost = self.post(path + suffix, body, 400)
                        self.assertEqual(cost, {'prepare_calls': 2 * rows, 'case_calls': 2 * rows, 'health_calls': 1,
                                                'total_calls': 4 * rows + 1, 'call_limit': 20, 'within_budget': False})
            prepare.assert_not_called()
        self.health.assert_not_called()
        self.assertFalse(DeliveryUse.objects.exists())
        self.assertEqual(self.hits, [])

    def test_contract_boundary_counts_upstream_and_downstream_lease_checks(self):
        self.api.steps = [{**self.api.steps[1], 'depends_on': []}]
        self.api.save()
        path = f'contracts/scenarios/{self.api.pk}/runs'
        body = {'submission_id': self.sub.pk, 'selection': {'dataset_id': self.dataset.pk}}
        for count in (17, 18, 19):
            with self.subTest(upstream_gets=count):
                self.hits.clear()
                self.health.reset_mock()
                self.dataset.rows = [{'value': str(i)} for i in range(count)]
                self.dataset.save()
                preview = self.post(path + '/preview', body)
                self.assertEqual((preview['prepare_calls'], preview['case_calls'], preview['health_calls'],
                                  preview['total_calls'], preview['within_budget']), (0, count, 1, count + 1, True))
                self.health.assert_not_called()
                source = self.post(path, body, 201)
                self.assertIs(source['perf_eligible'], count == 17)
                self.assertEqual((len(self.hits), self.health.call_count), (count, 1))
                self.linked(source['id'], 200 if count == 17 else 409, kind='contract')
                self.assertEqual((len(self.hits), self.health.call_count), (18, 2) if count == 17 else (count, 1))

    def test_contract_replays_only_resolved_get_under_fresh_same_version_lease(self):
        pk = self.source()
        self.assertEqual(len(self.hits), 2)
        self.assertIs(self.get(f'contracts/runs/{pk}')['perf_eligible'], True)
        self.assertEqual(self.health.call_count, 1)
        def leased(session, method, url, **kwargs):
            self.assertTrue(DeliveryUse.objects.filter(submission=self.sub, ended_at=None).exists())
            return self.exchange(session, method, url, **kwargs)
        self.wire.side_effect = leased
        with patch.dict(os.environ, {'CHAIN_FIXTURE_HEADERS': '{"Authorization":"Bearer fresh-auth"}'}):
            result = self.linked(pk, kind='contract')
        self.assertFalse(DeliveryUse.objects.filter(ended_at=None).exists())
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(self.health.call_count, 2)
        self.assertTrue(self.hits[2:])
        for method, url, query, headers in self.hits[2:]:
            self.assertEqual((method, url, query, headers['Authorization']), ('GET', self.concrete, {'q': 'private-two'}, 'Bearer fresh-auth'))
        report = self.get(f'reports/{result["report_id"]}')
        src = report['provenance']
        self.assertEqual((src['upstream_kind'], src['upstream_id'], src['submission_id'], src['actual_sha']),
                         ('contract', pk, self.sub.pk, 'a' * 40))
        self.assertEqual((src['contract_revision_id'], src['contract_version'], src['scenario_version']),
                         (self.revision.pk, self.revision.version, self.api.version))
        self.assertEqual((src['sample']['template_version_id'], src['sample']['row_ids']), (self.version.pk, [self.row]))
        self.assertEqual(src['lease']['state'], 'released')
        self.assertEqual(src['budget']['upstream_calls'], 3)  # two API calls and the upstream lease health check
        self.assertLessEqual(len(self.hits) + self.health.call_count, 20)
        self.assertEqual(self.linked(pk, kind='contract'), result)
        self.assertEqual(self.health.call_count, 2)
        self.assertNotIn('private-two', json.dumps(report))
        self.assertNotIn('fresh-auth', json.dumps(report))

    def test_template_only_approval_changing_version_and_production_are_not_targets(self):
        pk = self.source()
        self.hits.clear()
        with patch.dict(os.environ, {'QUALITY_HTTP_TARGETS': json.dumps({str(self.project.pk): self.allowed})}):
            self.assertIs(self.get(f'contracts/runs/{pk}')['perf_eligible'], False)
            self.linked(pk, 409, kind='contract')
        self.delivery.changing_submission = TestSubmission.objects.create(
            project=self.project, environment=self.delivery, access_url=self.delivery_base, status='running')
        self.delivery.save()
        self.linked(pk, 409, kind='contract')
        self.delivery.changing_submission = None
        self.delivery.save()
        for change in [{'actual_sha': 'b' * 40}, {'status': 'version_mismatch'}, {'requested_sha': 'c' * 40, 'actual_sha': 'c' * 40}]:
            TestSubmission.objects.filter(pk=self.sub.pk).update(**change)
            self.linked(pk, 409, kind='contract')
            TestSubmission.objects.filter(pk=self.sub.pk).update(status='ready', actual_sha='a' * 40, requested_sha='a' * 40)
        self.approvals[str(self.project.pk)]['targets']['qa']['production'] = True
        with patch.dict(os.environ, {'QUALITY_DELIVERY_APPROVALS': json.dumps(self.approvals)}):
            self.linked(pk, 409, kind='contract')
        self.assertEqual(self.hits, [])
        self.assertEqual(self.health.call_count, 1)

    def test_recipe_outputs_are_used_without_repreparing_or_reporting_them(self):
        preset = factory.cancellation_preset('pending')
        recipe = factory.create_recipe(self.project, self.user, preset)
        targets = {**self.allowed, self.concrete: ['GET']}
        for step in preset['steps']:
            for key in ('path', 'verify_path', 'cleanup_path', 'cleanup_verify_path'):
                targets[self.delivery_base + step[key]] = ['GET' if 'verify' in key else 'POST']
        self.allow(targets)
        self.api.steps[-1]['query']['q'] = '{{data.recipe.order_id}}'
        self.api.save()
        def ack(sub, method, path, body):
            self.assertEqual(method, 'POST')
            return 201, {'state': 'applied', 'created': True, 'id': 'private-' + path.rsplit('/', 1)[1],
                         **{k: body[k] for k in ('factory_owner', 'factory_operation')}}
        with patch('apps.test_mgmt.factory_runs.exchange', side_effect=ack) as writes:
            data = self.post(f'contracts/scenarios/{self.api.pk}/runs', {'submission_id': self.sub.pk, 'selection': {
                'template_version_id': self.version.pk, 'row_ids': [self.row], 'recipe_id': recipe.pk}}, 201)
            result = self.linked(data['id'], kind='contract')
            self.assertEqual(writes.call_count, 2)
        report = self.get(f'reports/{result["report_id"]}')
        self.assertEqual(report['provenance']['recipe']['id'], recipe.pk)
        self.assertEqual(report['provenance']['budget']['upstream_calls'], 5)
        self.assertTrue(all(hit[0] == 'GET' and hit[2] == {'q': 'private-orders'} for hit in self.hits[2:]))
        self.assertNotIn('private-orders', json.dumps(report))

    def test_unhealthy_new_lease_is_terminal_even_with_new_click_key(self):
        pk = self.source()
        self.health.return_value = 'version_mismatch', 'b' * 40
        result = self.linked(pk, 409, kind='contract')
        self.assertEqual(self.linked(pk, 409, kind='contract'), result)
        run = self.get(f'perf-runs/{result["run_id"]}')
        self.assertEqual(run['provenance']['lease']['state'], 'not_acquired')
        self.assertFalse(DeliveryUse.objects.filter(ended_at=None).exists())
        self.assertEqual(self.health.call_count, 2)
        self.assertEqual(len(self.hits), 2)

    def test_capacity_changing_during_health_check_cannot_dispatch(self):
        pk = self.source()
        def change_config(_):
            self.scenario.users = 5
            self.scenario.save()
            return 'ready', self.sub.actual_sha
        self.health.side_effect = change_config
        result = self.linked(pk, 409, kind='contract')
        self.assertEqual(self.linked(pk, 409, kind='contract'), result)
        self.assertEqual(self.health.call_count, 2)
        self.assertFalse(DeliveryUse.objects.filter(ended_at=None).exists())
        self.assertEqual(len(self.hits), 2)

    def test_lease_ended_before_first_sample_never_authorizes_a_get(self):
        from django.utils import timezone

        pk = self.source()
        def ended(_):
            DeliveryUse.objects.filter(submission=self.sub, ended_at=None).update(ended_at=timezone.now())
            return 'ready', self.sub.actual_sha
        self.health.side_effect = ended
        result = self.linked(pk, 409, kind='contract')
        self.assertEqual(self.linked(pk, 409, kind='contract'), result)
        self.assertEqual(len(self.hits), 2)
        self.assertEqual(self.health.call_count, 2)

    def test_contract_with_only_historical_summary_or_foreign_source_cannot_start(self):
        from apps.api_test.models import ContractRun
        from apps.core.models import Project

        from .models import PerfScenario

        pk = self.source()
        other = Project.objects.create(name='another QA', owner=self.user)
        other_scenario = PerfScenario.objects.create(project=other, name='copy', endpoint=self.concrete,
                                                    users=1, duration_seconds=1, ramp_up_seconds=0)
        self.root = f'/api/v1/mgmt/{other.pk}/'
        self.linked(pk, 404, kind='contract', scenario=other_scenario)
        self.root = f'/api/v1/mgmt/{self.project.pk}/'
        ContractRun.objects.filter(pk=pk).update(perf_snapshot=None)
        self.assertIs(self.get(f'contracts/runs/{pk}')['perf_eligible'], False)
        self.linked(pk, 409, kind='contract')
        self.assertEqual(self.health.call_count, 1)
        self.assertEqual(len(self.hits), 2)
