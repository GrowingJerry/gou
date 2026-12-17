import json
from os import environ
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import requests
from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.tests.factories import create_supervisor
from apps.core.models import Project
from . import delivery, factory
from .delivery_models import DeliveryEnvironment, TestSubmission
from .factory_models import FactoryObject, FactoryRun
from .models import DataSet, PmState, TodoItem


class FactoryTests(TestCase):
    def setUp(self):
        self.user = create_supervisor('factory-owner')
        self.project = Project.objects.create(name='Factory QA', owner=self.user)
        self.submission = SimpleNamespace(
            pk=12, project=self.project, requested_sha='a' * 40, actual_sha='a' * 40,
            access_url='https://qa.example.test/service', environment_id=4,
            environment=SimpleNamespace(name='QA', auth_ref='qa-alias'),
        )
        self.rules = [
            {'name': 'amount', 'kind': 'decimal', 'min': '0.01', 'max': '10.00', 'scale': 2},
            {'name': 'date', 'kind': 'date', 'min': '2026-10-01', 'max': '2026-10-31'},
            {'name': 'copied_amount', 'kind': 'reference', 'source': 'amount'},
            {'name': 'state', 'kind': 'enum', 'options': ['pending', 'paid']},
            {'name': 'number', 'kind': 'sequence', 'prefix': 'ORDER-', 'unique': True},
        ]
        self.url = f'/api/v1/mgmt/{self.project.pk}/factory/'

    def version(self):
        return factory.create_template(self.project, self.user, {
            'name': '订单金额', 'rules': self.rules,
            'rows': factory.generate_samples(self.rules, 1, 8),
        })

    def recipe(self, variant='paid'):
        return factory.create_recipe(self.project, self.user, factory.cancellation_preset(variant))

    def selection(self, recipe, **overrides):
        return {'recipe_id': recipe.pk, 'run_key': str(uuid4()), **overrides}

    def test_versions_keep_identity_order_and_explicit_invalid_or_missing_fields(self):
        rows = factory.generate_samples(self.rules, 3, 12)
        self.assertEqual(rows, factory.generate_samples(self.rules, 3, 12))
        self.assertEqual(rows[0]['values']['amount'], rows[0]['values']['copied_amount'])
        self.assertRegex(rows[0]['values']['amount'], r'^\d+\.\d{2}$')
        rows[0]['values']['amount'] = '0.001'
        rows[0]['missing_fields'] = ['date']
        del rows[0]['values']['date']
        rows[0]['expected'] = '拒绝超出金额精度的订单'
        payload = {'name': '订单样本', 'rules': self.rules, 'rows': rows}
        with self.assertRaises(ValueError):
            factory.create_template(self.project, self.user, payload)
        rows[0]['invalid_fields'] = ['amount', 'copied_amount']
        rows[0]['intent'] = '验证小数精度'
        first = factory.create_template(self.project, self.user, payload)
        first_ids = [row['row_id'] for row in first.rows]
        second = factory.create_template(self.project, self.user, {
            **payload, 'rows': list(reversed(first.rows)), 'base_version_id': first.pk,
        }, first.template_id)
        self.assertEqual(second.version, 2)
        self.assertEqual([row['row_id'] for row in second.rows], list(reversed(first_ids)))
        plan = factory.preview_inputs(self.project, {'template_version_id': first.pk, 'row_ids': [first_ids[2], first_ids[0]]})
        self.assertEqual([row['row_id'] for row in plan['rows']], [first_ids[2], first_ids[0]])
        self.assertNotIn('date', plan['rows'][1]['values'])
        self.assertEqual(plan['rows'][1]['expected'], '拒绝超出金额精度的订单')
        with self.assertRaises(factory.FactoryConflict):
            factory.create_template(self.project, self.user, {**payload, 'base_version_id': first.pk}, first.template_id)

    def test_legacy_row_ids_survive_reordering_and_detect_edited_values(self):
        dataset = DataSet.objects.create(project=self.project, name='旧样本', schema=['name'], rows=[{'name': 'a'}, {'name': 'b'}])
        preview = factory.preview_inputs(self.project, {'dataset_id': dataset.pk, 'request_count': 1})
        dataset.rows.reverse()
        dataset.save(update_fields=['rows'])
        self.assertEqual(factory.preview_inputs(self.project, preview['selection'])['rows'], preview['rows'])
        dataset.rows[0]['name'] = 'edited'
        dataset.save(update_fields=['rows'])
        with self.assertRaises(ValueError):
            factory.preview_inputs(self.project, preview['selection'])

    def test_preview_includes_prepare_and_api_budget_and_rejects_cross_project(self):
        recipe = self.recipe()
        version = self.version()
        opts = self.selection(recipe, template_version_id=version.pk, request_count=3)
        plan = factory.preview_inputs(self.project, opts)
        self.assertEqual((plan['prepare_calls'], plan['case_calls'], plan['total_calls']), (3, 3, 6))
        with self.assertRaises(factory.FactoryBudgetError) as error:
            factory.preview_inputs(self.project, {**opts, 'request_count': 18})
        self.assertEqual(error.exception.preview['total_calls'], 21)
        other = Project.objects.create(name='Other QA', owner=self.user)
        with self.assertRaises(ValueError):
            factory.preview_inputs(other, opts)

    def ack(self, status, state, values, **extra):
        return status, {'state': state, 'factory_owner': values['factory_owner'],
                        'factory_operation': values['factory_operation'], **extra}

    @patch('apps.test_mgmt.factory_runs.approved_endpoint')
    @patch('apps.test_mgmt.factory_runs.exchange')
    def test_resumes_with_owned_objects_and_cleans_in_reverse_order(self, exchange, approved):
        recipe = self.recipe()
        calls = []

        def qa(submission, method, path, data):
            calls.append((method, path, data))
            if path.endswith('/users'):
                return self.ack(201, 'applied', data, created=True, id='user-14')
            if path.endswith('/orders'):
                self.assertEqual(data['user_id'], 'user-14')
                return self.ack(201, 'applied', data, created=True, id='order-53')
            if path.endswith('/paid'):
                self.assertEqual(data['id'], 'order-53')
                if sum(p.endswith('/paid') for _, p, _ in calls) == 1:
                    return self.ack(422, 'not_applied', data)
                return self.ack(200, 'applied', data)
            return self.ack(200, 'deleted', data, id=data['id'])

        exchange.side_effect = qa
        selection = self.selection(recipe)
        failed = factory.prepare_inputs(self.project, self.user, self.submission, selection)
        self.assertEqual(failed['status'], 'failed')
        self.assertTrue(FactoryRun.objects.get(pk=failed['recipe_run_id']).hold)
        ready = factory.prepare_inputs(self.project, self.user, self.submission, selection)
        self.assertEqual(ready['status'], 'ready')
        self.assertEqual(ready['rows'][0]['outputs'], {'user_id': 'user-14', 'order_id': 'order-53'})
        self.assertEqual(len(calls), 4)
        self.assertEqual(factory.prepare_inputs(self.project, self.user, self.submission, selection), ready)
        self.assertEqual(len(calls), 4)
        factory.set_run_hold(self.project, self.user, ready['recipe_run_id'], False)
        self.assertEqual(factory.cleanup_run(self.project, self.user, self.submission, ready['recipe_run_id']).status, 'cleaned')
        self.assertEqual([data['id'] for _, _, data in calls[-2:]], ['order-53', 'user-14'])
        self.assertEqual(calls[-2][2]['factory_owner'], calls[1][2]['factory_owner'])
        self.assertEqual(FactoryObject.objects.filter(run_id=ready['recipe_run_id'], cleanup_state='cleaned').count(), 2)

    @patch('apps.test_mgmt.factory_runs.approved_endpoint')
    @patch('apps.test_mgmt.factory_runs.exchange')
    def test_unknown_write_requires_matching_verified_ownership_before_resume(self, exchange, approved):
        recipe = self.recipe('pending')
        writes = []
        in_flight = []
        selection = self.selection(recipe)

        def qa(submission, method, path, data):
            if method == 'GET':
                return self.ack(200, 'applied', data, created=True, id='user-verified')
            writes.append(path)
            if path.endswith('/users'):
                in_flight.append(factory.prepare_inputs(self.project, self.user, self.submission, selection)['status'])
                return None, {}
            return self.ack(201, 'applied', data, created=True, id='order-25')

        exchange.side_effect = qa
        result = factory.prepare_inputs(self.project, self.user, self.submission, selection)
        self.assertEqual(result['status'], 'unconfirmed')
        self.assertEqual(in_flight, ['busy'])
        self.assertFalse(FactoryObject.objects.filter(run_id=result['recipe_run_id']).exists())
        with self.assertRaises(factory.FactoryConflict):
            factory.cleanup_run(self.project, self.user, self.submission, result['recipe_run_id'])
        result = factory.prepare_inputs(self.project, self.user, self.submission, selection)
        self.assertEqual(result['status'], 'ready')
        self.assertEqual(result['rows'][0]['outputs']['user_id'], 'user-verified')
        self.assertEqual(len(writes), 2)

    @patch('apps.test_mgmt.factory_runs.approved_endpoint', side_effect=ValueError('unapproved'))
    @patch('apps.test_mgmt.factory_runs.exchange')
    def test_unapproved_targets_have_no_side_effects(self, exchange, approved):
        with self.assertRaises(ValueError):
            factory.prepare_inputs(self.project, self.user, self.submission, self.selection(self.recipe()))
        self.assertFalse(FactoryRun.objects.exists())
        exchange.assert_not_called()

    def test_transport_enforces_exact_qa_approval_and_configured_headers(self):
        from .factory_runs import approved_endpoint, exchange

        self.submission.environment.target = 'orders-qa'
        address = self.submission.access_url + '/qa/factory/users'
        approval = {str(self.project.pk): {'targets': {'orders-qa': {
            'access_url': self.submission.access_url, 'health_url': self.submission.access_url + '/health',
            'headers_env': 'FACTORY_TEST_HEADERS',
        }}}}
        response = requests.Response()
        response.status_code = 302
        response.headers['Location'] = 'https://unapproved.example.test/'
        response._content, response._content_consumed = b'', True
        with patch.dict(environ, {
            'QUALITY_DELIVERY_APPROVALS': json.dumps(approval), 'FACTORY_TEST_HEADERS': '{"Authorization":"Bearer fake-qa"}',
            'QUALITY_HTTP_TARGETS': json.dumps({str(self.project.pk): {address: ['POST']}}),
        }), patch('requests.Session.request', return_value=response) as transport:
            self.assertEqual(exchange(self.submission, 'POST', '/qa/factory/users', {}), (302, {}))
            self.assertEqual(transport.call_args.args, ('POST', address))
            self.assertEqual(transport.call_args.kwargs['headers']['Authorization'], 'Bearer fake-qa')
            self.assertFalse(transport.call_args.kwargs['allow_redirects'])
            with self.assertRaises(ValueError):
                approved_endpoint(self.submission, 'GET', '/qa/factory/users')
            with self.assertRaises(ValueError):
                approved_endpoint(self.submission, 'POST', '//unapproved.example.test/')
            approval[str(self.project.pk)]['targets']['orders-qa']['production'] = True
            with patch.dict(environ, {'QUALITY_DELIVERY_APPROVALS': json.dumps(approval)}):
                with self.assertRaises(ValueError):
                    exchange(self.submission, 'POST', '/qa/factory/users', {})
            self.assertEqual(transport.call_count, 1)

    @patch('apps.test_mgmt.factory_runs.approved_endpoint')
    @patch('apps.test_mgmt.factory_runs.exchange')
    def test_rejects_ambiguous_cleanup_and_stores_full_package_version(self, exchange, approved):
        recipe = self.recipe('pending')
        self.submission.requested_sha = self.submission.actual_sha = 'v' * 120
        cleanup_calls = []

        def qa(submission, method, path, data):
            if path.endswith('/users'):
                return self.ack(201, 'applied', data, created=True, id='u-14')
            if path.endswith('/orders'):
                return self.ack(201, 'applied', data, created=True, id='o-21')
            cleanup_calls.append((method, path, data))
            if len(cleanup_calls) == 1:
                return self.ack(200, 'deleted', data, id='other-run-id')
            return self.ack(200, 'absent' if method == 'GET' else 'deleted', data, id=data['id'])

        exchange.side_effect = qa
        result = factory.prepare_inputs(self.project, self.user, self.submission, self.selection(recipe))
        run_id = result['recipe_run_id']
        self.assertEqual(FactoryRun.objects.get(pk=run_id).actual_sha, 'v' * 120)
        first = factory.cleanup_run(self.project, self.user, self.submission, run_id)
        self.assertEqual(first.status, 'cleanup_unconfirmed')
        self.assertTrue(first.hold)
        with self.assertRaises(factory.FactoryConflict):
            factory.cleanup_run(self.project, self.user, self.submission, run_id)
        factory.set_run_hold(self.project, self.user, run_id, False)
        self.assertEqual(factory.cleanup_run(self.project, self.user, self.submission, run_id).status, 'cleaned')
        self.assertEqual([call[0] for call in cleanup_calls], ['POST', 'GET', 'POST'])
        self.assertEqual(cleanup_calls[0][2], cleanup_calls[1][2])
        self.assertEqual([call[2]['id'] for call in cleanup_calls], ['o-21', 'o-21', 'u-14'])

    @patch('apps.test_mgmt.delivery.health')
    @patch('apps.test_mgmt.factory_runs.approved_endpoint')
    @patch('apps.test_mgmt.factory_runs.exchange')
    def test_standalone_failure_links_the_exact_row_and_step_without_duplicate_reviews(self, exchange, approved, health):
        base = self.submission.access_url
        env = DeliveryEnvironment.objects.create(project=self.project, name='版本验收', target='qa', access_url=base,
                                                 mode='package', responsible=self.user)
        sub = TestSubmission.objects.create(project=self.project, environment=env, requested_sha='v1', actual_sha='v1',
                                            status='ready', access_url=base)
        env.current_submission = sub
        env.save(update_fields=['current_submission'])
        health.return_value = 'ready', 'v1'
        version = self.version()
        request = {'submission_id': sub.pk, 'selection': self.selection(self.recipe('pending'), template_version_id=version.pk)}
        approval = {str(self.project.pk): {'targets': {'qa': {'access_url': base, 'health_url': base + '/ready'}}}}

        def qa(submission, method, path, data):
            if path.endswith('/users'):
                return self.ack(201, 'applied', data, created=True, id='qa-user')
            return None, {}

        exchange.side_effect = qa
        self.client.force_login(self.user)
        with patch.dict(environ, {'QUALITY_DELIVERY_APPROVALS': json.dumps(approval)}):
            response = self.client.post(self.url + 'runs/', request, content_type='application/json')
            self.assertEqual(response.status_code, 201, response.content)
            run = response.json()['data']
            self.assertEqual(run['status'], 'unconfirmed')
            resume = self.client.post(f"{self.url}runs/{run['id']}/resume/", {}, content_type='application/json')
            self.assertEqual(resume.status_code, 200, resume.content)
        todo = TodoItem.objects.get(project=self.project, owner=self.user)
        detail = self.client.get(f'/api/v1/mgmt/{self.project.pk}/todos/{todo.pk}/').json()['data']
        self.assertEqual(detail['subject'], {'kind': 'factory-run', 'id': run['id'], 'step': 1, 'row': version.rows[0]['row_id']})
        self.assertTrue(detail['requires_review'])
        self.assertNotIn('qa-user', json.dumps(todo.payload))

    @patch('apps.test_mgmt.delivery.health')
    @patch('apps.test_mgmt.factory_runs.approved_endpoint')
    @patch('apps.test_mgmt.factory_runs.exchange')
    def test_cleanup_waits_for_existing_submission_users(self, exchange, approved, health):
        base = self.submission.access_url
        env = DeliveryEnvironment.objects.create(project=self.project, name='订单 QA', target='orders-qa',
                                                 access_url=base, mode='package', responsible=self.user)
        sub = TestSubmission.objects.create(project=self.project, environment=env, title='测试版本',
                                            requested_sha='orders-1', actual_sha='orders-1', access_url=base,
                                            status='ready')
        env.current_submission = sub
        env.save(update_fields=['current_submission'])
        health.return_value = 'ready', sub.actual_sha
        approval = {str(self.project.pk): {'targets': {env.target: {'access_url': base, 'health_url': base + '/ready'}}}}
        selection = self.selection(self.recipe('pending'))

        def qa(submission, method, path, data):
            if path.endswith('/cleanup'):
                with self.assertRaises(factory.FactoryConflict):
                    factory.prepare_inputs(self.project, self.user, submission, selection)
                return self.ack(200, 'deleted', data, id=data['id'])
            return self.ack(201, 'applied', data, created=True, id=path.rsplit('/', 1)[-1])

        exchange.side_effect = qa
        self.client.force_login(self.user)
        with patch.dict(environ, {'QUALITY_DELIVERY_APPROVALS': json.dumps(approval)}):
            with delivery.use_submission(self.project, sub.pk, self.user, '正在执行 API 用例') as submitted:
                run_id = factory.prepare_inputs(self.project, self.user, submitted, selection)['recipe_run_id']
                url = f'{self.url}runs/{run_id}/cleanup/'
                response = self.client.post(url, {}, content_type='application/json')
                self.assertEqual(response.status_code, 409, response.json())
                self.assertEqual(exchange.call_count, 2)
                self.assertEqual(FactoryRun.objects.get(pk=run_id).status, 'ready')
            response = self.client.post(url, {}, content_type='application/json')
            self.assertEqual(response.status_code, 200, response.json())
            self.assertEqual(response.json()['data']['status'], 'cleaned')

    @patch('apps.test_mgmt.factory_runs.approved_endpoint')
    @patch('apps.test_mgmt.factory_runs.exchange')
    def test_resume_refuses_mismatched_ownership_and_uses_same_operation_only_for_verification(self, exchange, approved):
        selection = self.selection(self.recipe('pending'))
        prompts = []

        def qa(submission, method, path, data):
            prompts.append((method, data))
            if method == 'POST':
                self.assertIn('operation', FactoryRun.objects.get().progress['default']['0'])
                return None, {}
            return 200, {'state': 'applied', 'created': True, 'id': 'wrong-user',
                         'factory_owner': str(uuid4()), 'factory_operation': data['factory_operation']}

        exchange.side_effect = qa
        for _ in range(2):
            result = factory.prepare_inputs(self.project, self.user, self.submission, selection)
            self.assertEqual(result['status'], 'unconfirmed')
        self.assertEqual([prompt[0] for prompt in prompts], ['POST', 'GET'])
        self.assertEqual(prompts[0][1]['factory_operation'], prompts[1][1]['factory_operation'])
        self.assertFalse(FactoryObject.objects.exists())
        self.assertEqual(FactoryRun.objects.get().progress['default']['0']['first_failure']['state'], 'unconfirmed')

    def test_routes_use_project_policy_and_support_recipe_presets(self):
        self.assertEqual(self.client.get(self.url + 'recipes/').status_code, 403)
        member = User.objects.create_user('factory-member')
        self.project.members.add(member)
        self.client.force_login(member)
        self.assertEqual(self.client.get(self.url + 'recipes/').status_code, 200)
        self.assertEqual(self.client.post(self.url + 'recipes/', {}, content_type='application/json').status_code, 400)
        self.client.force_login(self.user)
        preset = self.client.get(self.url + 'presets/').json()['data']
        self.assertEqual([item['variant'] for item in preset], ['pending', 'repeat', 'paid'])
        response = self.client.post(self.url + 'recipes/', preset[0], content_type='application/json')
        self.assertEqual(response.status_code, 201)
        PmState.objects.create(project=self.project, code='FACT-QA', revision=1, state={'project': {'archived': True}})
        self.assertEqual(self.client.post(self.url + 'recipes/', preset[0], content_type='application/json').status_code, 409)
        self.assertEqual(self.client.get(self.url + 'recipes/').status_code, 200)
