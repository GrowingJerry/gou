import json
from os import environ
from threading import Event
from concurrent.futures import ThreadPoolExecutor
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

import requests
from django.contrib.auth.models import User
from django.db import connection, close_old_connections
from django.test import TestCase, TransactionTestCase

from apps.core.tests.factories import create_supervisor
from apps.core.models import Project
from .models import ActivityLog, TodoItem


SHA = 'a' * 40
OTHER_SHA = 'b' * 40
BASE = 'https://gitlab.example.test/api/v4/projects/42'
QA = 'https://orders.qa.example.test'


class DeliveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = create_supervisor('delivery-owner')
        cls.member = User.objects.create_user('delivery-member')
        cls.outsider = User.objects.create_user('delivery-outsider')
        cls.project = Project.objects.create(owner=cls.owner, name='订单测试')
        cls.project.members.add(cls.member)

    def setUp(self):
        self.root = f'/api/v1/mgmt/{self.project.pk}/delivery/'
        self.client.force_login(self.owner)
        self.pipeline_status = 'success'
        self.failed_stage = ''
        self.reported_version = SHA
        self.webhook_token = 'fixture-webhook-token-distinct'
        self.callback_token = 'fixture-deploy-token-distinct'
        self.vars = {}
        config = {
            str(self.project.pk): {
                'repositories': {'orders': {
                    'base_url': 'https://gitlab.example.test', 'project_id': 42,
                    'api_token_env': 'QA_FIXTURE_API', 'webhook_token_env': 'QA_FIXTURE_HOOK',
                    'callback_token_env': 'QA_FIXTURE_CALLBACK', 'pipeline_refs': ['qa-ci'],
                    'environments': {'qa': 'orders-qa'}, 'artifact_redirect_hosts': ['artifacts.example.test'],
                }},
                'targets': {'orders-qa': {'access_url': QA, 'health_url': QA + '/version',
                                          'headers_env': 'QA_FIXTURE_HEADERS'}},
            },
        }
        self.enterContext(patch.dict(environ, {
            'QUALITY_DELIVERY_APPROVALS': json.dumps(config), 'QA_FIXTURE_API': 'fixture-api-token',
            'QA_FIXTURE_HOOK': self.webhook_token, 'QA_FIXTURE_CALLBACK': self.callback_token,
            'QA_FIXTURE_HEADERS': '{"Authorization":"Bearer fixture-env-token"}',
        }))
        self.transport = self.enterContext(patch('requests.Session.request', side_effect=self.request))

    def request(self, method, url, **kwargs):
        self.assertFalse(kwargs['allow_redirects'])
        if url.startswith(BASE):
            self.assertEqual(kwargs['headers']['PRIVATE-TOKEN'], 'fixture-api-token')
        if method == 'POST' and url == BASE + '/pipeline':
            self.assertEqual(kwargs['json']['ref'], 'qa-ci')
            self.vars = {item['key']: item['value'] for item in kwargs['json']['variables']}
            data = {'id': 59, 'project_id': 42, 'ref': 'qa-ci', 'status': 'pending', 'sha': OTHER_SHA}
        elif url == BASE:
            data = {'id': 42, 'web_url': 'https://gitlab.example.test/team/orders',
                    'permissions': {'project_access': {'access_level': 40}, 'group_access': None}}
        elif url == BASE + '/repository/branches/qa-ci':
            data = {'name': 'qa-ci', 'protected': True, 'commit': {'id': OTHER_SHA}}
        elif url == BASE + '/repository/branches/release%2Fspring':
            data = {'name': 'release/spring', 'commit': {'id': SHA}}
        elif url == BASE + '/repository/tags/v1.2.3':
            data = {'name': 'v1.2.3', 'commit': {'id': SHA}}
        elif url == BASE + '/merge_requests/7':
            data = {'iid': 7, 'source_project_id': 42, 'target_project_id': 42,
                    'source_branch': 'release/spring', 'target_branch': 'main', 'sha': SHA}
        elif url == BASE + '/repository/commits/' + SHA:
            data = {'id': SHA, 'title': '修复取消订单规则'}
        elif url == BASE + '/pipelines/59':
            data = {'id': 59, 'project_id': 42, 'ref': 'qa-ci', 'status': self.pipeline_status, 'sha': OTHER_SHA}
        elif url == BASE + '/pipelines/59/variables':
            data = [{'key': key, 'value': value} for key, value in self.vars.items()]
        elif url == BASE + '/pipelines/59/jobs':
            data = [{'id': 84, 'stage': self.failed_stage or 'deploy', 'name': 'orders',
                     'status': 'failed' if self.failed_stage else 'success'}]
        elif url == BASE + '/jobs/84':
            data = {'id': 84, 'pipeline': {'id': 59}}
        elif url == QA + '/version':
            self.assertEqual(kwargs['headers'], {'Authorization': 'Bearer fixture-env-token'})
            data = {'ready': True, 'version': self.reported_version}
        elif url == BASE + '/repository/files/spec%2Fopenapi.json/raw':
            self.assertEqual(kwargs['params'], {'ref': SHA})
            data = {'openapi': '3.0.0', 'paths': {}}
        elif url == BASE + '/pipelines':
            self.assertEqual(kwargs['params']['sha'], SHA)
            data = [{'id': 73, 'sha': SHA}]
        elif url == BASE + '/pipelines/73/jobs':
            data = [{'id': 99, 'commit': {'id': SHA}, 'status': 'success', 'name': 'openapi'}]
        elif url == BASE + '/jobs/99/artifacts/out/openapi.json':
            response = requests.Response()
            response.status_code = 302
            response.headers['Location'] = 'https://artifacts.example.test/73/spec?signature=fixture'
            response._content_consumed = True
            return response
        elif url == 'https://artifacts.example.test/73/spec?signature=fixture':
            self.assertFalse(kwargs['headers'])
            data = {'openapi': '3.1.0', 'paths': {}}
        else:
            self.fail(f'unexpected {method} {url}')
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(data).encode()
        response._content_consumed = True
        return response

    def post(self, path, body, status=200, **headers):
        response = self.client.post(self.root + path, body, content_type='application/json', **headers)
        self.assertEqual(response.status_code, status, response.content)
        return response.json()['data']

    def setup_ci(self):
        repo = self.post('repositories/', {'key': 'orders', 'branch_rules': ['release/*'], 'tag_rules': ['v*'],
                                        'pipeline_ref': 'qa-ci', 'contract_path': 'spec/openapi.json',
                                        'artifact_job': 'openapi', 'artifact_path': 'out/openapi.json'}, 201)
        env = self.environment('ci', repo['id'], auto_submit=True)
        return repo, env

    def environment(self, mode, repo=None, **fields):
        return self.post('environments/', {'name': '订单测试', 'target': 'orders-qa', 'mode': mode,
                                           'repository_id': repo, 'responsible_id': self.owner.pk,
                                           'gitlab_environment': 'qa' if repo else '', **fields}, 201)

    def submit(self, env, *, ref_type='branch', ref='release/spring', status=201):
        return self.post('submissions/', {'environment_id': env['id'], 'ref_type': ref_type, 'ref': ref,
                                           'title': '取消订单回归'}, status)

    def change(self, sub, action, body=None, status=200):
        return self.post(f'submissions/{sub["id"]}/{action}/', body or {}, status)

    def test_ci_version_gate_contract_and_occupancy(self):
        _, env = self.setup_ci()
        self.client.force_login(self.member)
        sub = self.submit(env)
        self.assertEqual(sub['requested_sha'], SHA)
        self.assertEqual(sub['changes'][0]['title'], '修复取消订单规则')
        self.assertEqual(self.change(sub, 'trigger')['pipeline_id'], 59)
        self.change(sub, 'start-use', {'task': '接口用例'}, status=409)
        self.client.force_login(self.owner)
        self.assertEqual(self.vars['QUALITY_REQUESTED_SHA'], SHA)
        self.reported_version = OTHER_SHA
        self.assertEqual(self.change(sub, 'refresh')['status'], 'version_mismatch')
        self.assertTrue(TodoItem.objects.filter(project=self.project, owner=self.owner, status='pending').exists())
        self.reported_version = SHA
        self.assertEqual(self.change(sub, 'refresh')['status'], 'ready')
        from .delivery import read_contract, use_submission

        with use_submission(self.project, sub['id'], self.member, '自动接口回归') as delivery:
            response, path = read_contract(delivery, 'repository')
            self.assertEqual(json.loads(response)['openapi'], '3.0.0')
            self.assertEqual(path, 'spec/openapi.json')
            another = self.submit(env)
            self.change(another, 'trigger', status=409)
        self.client.force_login(self.member)
        manual = self.change(sub, 'start-use', {'task': '验收清单'})
        self.client.force_login(self.owner)
        self.change(another, 'trigger', status=409)
        self.client.force_login(self.member)
        self.change(sub, 'end-use', {'use_id': manual['id']})
        report = self.client.get(self.root).json()['data']
        self.assertEqual(report['environments'][0]['current_version'], SHA)
        self.assertTrue(report['can_operate'])
        self.assertFalse(report['manage'])
        self.assertNotIn('fixture-env-token', json.dumps(report))

    def test_config_access_gitlab_roles_and_rules(self):
        self.post('repositories/', {'key': 'unknown'}, 400)
        self.client.force_login(self.member)
        self.post('repositories/', {'key': 'orders', 'pipeline_ref': 'qa-ci'}, 403)
        self.client.force_login(self.owner)
        original = self.request

        def guest(method, url, **kwargs):
            response = original(method, url, **kwargs)
            if url == BASE:
                response._content = b'{"id":42,"permissions":{"project_access":{"access_level":10}}}'
            return response

        self.transport.side_effect = guest
        self.post('repositories/', {'key': 'orders', 'pipeline_ref': 'qa-ci'}, 403)
        self.transport.side_effect = original
        _, env = self.setup_ci()
        self.submit(env, ref='feature/unapproved', status=400)
        self.assertEqual(self.submit(env, ref_type='tag', ref='v1.2.3')['requested_sha'], SHA)
        self.assertEqual(self.submit(env, ref_type='merge_request', ref='7')['requested_sha'], SHA)
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(self.root).status_code, 404)

    def test_webhook_checks_token_repository_and_duplicate_event(self):
        repo, _ = self.setup_ci()
        self.client.logout()
        endpoint = f'repositories/{repo["id"]}/webhook/'
        event = {'object_kind': 'push', 'project_id': 42, 'ref': 'refs/heads/release/spring', 'after': SHA}
        headers = {'HTTP_X_GITLAB_EVENT': 'Push Hook', 'HTTP_X_GITLAB_TOKEN': self.webhook_token,
                   'HTTP_X_GITLAB_EVENT_UUID': str(uuid4())}
        self.post(endpoint, event, 403, **(headers | {'HTTP_X_GITLAB_TOKEN': 'wrong'}))
        self.post(endpoint, event | {'project_id': 99}, 400, **headers)
        self.assertEqual(self.post(endpoint, event, 202, **headers)['created'], 1)
        self.assertEqual(self.post(endpoint, event, 202, **headers)['created'], 1)
        self.post(endpoint, event | {'after': OTHER_SHA}, 409, **headers)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.root).json()['data']['total'], 1)
        self.assertEqual(ActivityLog.objects.filter(project=self.project, module='application-delivery', action='webhook-submit').count(), 1)

    def test_deploy_callback_links_the_job_and_routes_migration_failure(self):
        repo, env = self.setup_ci()
        sub = self.submit(env)
        self.change(sub, 'trigger')
        self.client.logout()
        endpoint = f'repositories/{repo["id"]}/callback/'
        body = {'project_id': 42, 'submission_id': sub['id'], 'pipeline_id': 59, 'job_id': 84,
                'requested_sha': SHA, 'phase': 'migration', 'status': 'failed'}
        headers = {'HTTP_X_QUALITY_DEPLOY_TOKEN': self.callback_token}
        self.post(endpoint, body, 403)
        self.post(endpoint, body | {'requested_sha': OTHER_SHA}, 409, **headers)
        self.pipeline_status = 'failed'
        self.failed_stage = 'migration'
        self.assertEqual(self.post(endpoint, body, 200, **headers)['status'], 'migration_failed')
        self.assertEqual(TodoItem.objects.get(project=self.project).owner_id, self.owner.pk)
        self.client.force_login(self.owner)
        todo = TodoItem.objects.get(project=self.project)
        data = self.client.get(f'/api/v1/mgmt/{self.project.pk}/todos/{todo.pk}/').json()['data']
        self.assertEqual(data['subject'], {'kind': 'submission', 'id': sub['id']})

    def test_legacy_collection_cannot_bypass_managed_test_environment(self):
        from apps.api_test.models import ApiCollection, ApiEnvironment, ApiRequest

        self.environment('package')
        collection = ApiCollection.objects.create(project=self.project, name='旧接口集合')
        env = ApiEnvironment.objects.create(project=self.project, name='订单环境', base_url=QA)
        ApiRequest.objects.create(collection=collection, name='查询订单', method='GET', path='/orders')
        with patch.dict(environ, {'QUALITY_HTTP_TARGETS': json.dumps({str(self.project.pk): {QA + '/orders': ['GET']}})}):
            response = self.client.post(f'/api/v1/mgmt/{self.project.pk}/actions/api/',
                                        {'id': collection.pk, 'environment_id': env.pk}, content_type='application/json')
        self.assertEqual(response.status_code, 409, response.content)
        self.assertIn('送测单', response.json()['message'])
        self.transport.assert_not_called()

    def test_shared_delivery_rollback_requires_observed_version_and_acknowledgement(self):
        env = self.environment('package')
        first = self.submit(env, ref_type='delivery', ref='orders-1.2.3')
        self.reported_version = 'orders-1.2.3'
        self.assertEqual(self.change(first, 'register', {'actual_version': self.reported_version})['status'], 'ready')
        second = self.submit(env, ref_type='delivery', ref='orders-1.2.4')
        self.reported_version = 'orders-1.2.4'
        self.assertEqual(self.change(second, 'register', {'actual_version': self.reported_version})['status'], 'ready')
        self.change(second, 'rollback', {'target_submission_id': first['id']}, status=400)
        self.reported_version = 'orders-1.2.3'
        result = self.change(second, 'rollback', {'target_submission_id': first['id'], 'confirm_data_limit': True})
        self.assertEqual(result['status'], 'ready')
        self.assertEqual(result['requested_sha'], 'orders-1.2.3')
        self.assertNotEqual(result['id'], first['id'])

    def test_artifact_matches_commit_and_cdn_does_not_receive_api_token(self):
        from .delivery import get_submission, read_contract

        _, env = self.setup_ci()
        sub = self.submit(env)
        raw, path = read_contract(get_submission(self.project, sub['id']), 'artifact')
        self.assertEqual(path, 'out/openapi.json')
        self.assertEqual(json.loads(raw)['openapi'], '3.1.0')

    def test_submission_keeps_business_module_for_risk_recommendations(self):
        _, env = self.setup_ci()
        fields = {'environment_id': env['id'], 'ref_type': 'tag', 'ref': 'v1.2.3', 'title': '送测'}
        self.post('submissions/', {**fields, 'module': ['非文本']}, 400)
        specific = self.post('submissions/', {**fields, 'module': '订单取消'}, 201)
        self.assertEqual(self.client.get(self.root + f"submissions/{specific['id']}/").json()['data']['module'], '订单取消')
        self.assertEqual(self.post('submissions/', fields, 201)['module'], 'orders')

    def test_native_tag_pipeline_and_deployment_hooks_recheck_the_recorded_project_and_version(self):
        repo, _ = self.setup_ci()
        path = f'repositories/{repo["id"]}/webhook/'
        headers = {'HTTP_X_GITLAB_TOKEN': self.webhook_token, 'HTTP_X_GITLAB_EVENT': 'Tag Push Hook'}
        tag = {'object_kind': 'tag_push', 'project': {'id': 42}, 'ref': 'refs/tags/v1', 'after': SHA}
        self.client.logout()
        self.post(path, tag | {'project_id': 42, 'project': {'id': 99}}, 400, **headers)
        for ignored in (tag | {'ref': 'refs/tags/unapproved'}, tag | {'after': '0' * 40}):
            self.assertEqual(self.post(path, ignored, 202, **headers)['created'], 0)
        self.assertEqual(self.post(path, tag, 202, **headers)['created'], 1)
        self.client.force_login(self.owner)
        sub = self.client.get(self.root).json()['data']['submissions'][0]
        self.assertEqual((sub['ref_type'], sub['requested_sha']), ('tag', SHA))
        self.change(sub, 'trigger')
        self.client.logout()
        hook = {'object_kind': 'pipeline', 'object_attributes': {'id': 59, 'status': 'success'}, 'project': {'id': 42}}
        self.pipeline_status = 'running'
        self.assertEqual(self.post(path, hook, **(headers | {'HTTP_X_GITLAB_EVENT': 'Pipeline Hook'}))['status'], 'running')
        self.pipeline_status = 'success'
        deployment = {'object_kind': 'deployment', 'project': {'id': 42}, 'deployable_id': 84,
                      'environment': 'qa', 'status': 'success'}
        headers['HTTP_X_GITLAB_EVENT'] = 'Deployment Hook'
        self.post(path, deployment | {'environment': 'other'}, 409, **headers)
        self.reported_version = OTHER_SHA
        self.assertEqual(self.post(path, deployment, **headers)['status'], 'version_mismatch')
        self.reported_version = SHA
        self.assertEqual(self.post(path, deployment, **headers)['status'], 'ready')

    def test_artifact_from_bound_orchestration_pipeline_requires_the_exact_attempt(self):
        from .delivery import get_submission, read_contract
        from .gitlab_delivery import DeliveryError

        _, env = self.setup_ci()
        sub = self.submit(env)
        self.change(sub, 'trigger')
        saved = get_submission(self.project, sub['id'])

        def orchestration(method, url, **kwargs):
            response = self.request(method, url, **kwargs)
            if url == BASE + '/pipelines':
                response._content = b'[]'
            if url == BASE + '/pipelines/59/jobs':
                response._content = json.dumps([{'id': 99, 'name': 'openapi', 'status': 'success',
                                                 'commit': {'id': OTHER_SHA}, 'pipeline': {'id': 59}}]).encode()
            return response

        self.transport.side_effect = orchestration
        raw, path = read_contract(saved, 'artifact')
        self.assertEqual((json.loads(raw)['openapi'], path), ('3.1.0', 'out/openapi.json'))
        self.vars['QUALITY_DEPLOYMENT_ATTEMPT'] = str(uuid4())
        self.transport.reset_mock()
        with self.assertRaises(DeliveryError):
            read_contract(saved, 'artifact')
        self.assertFalse(any('/artifacts/' in call.args[1] for call in self.transport.call_args_list))

    def test_only_latest_failed_delivery_may_roll_back_to_an_observed_good_version(self):
        env = self.environment('package')
        good = self.submit(env, ref_type='delivery', ref='good-1')
        self.reported_version = 'good-1'
        self.change(good, 'register', {'actual_version': 'good-1'})
        bad = self.submit(env, ref_type='delivery', ref='candidate-2')
        self.reported_version = 'unexpected'
        self.assertEqual(self.change(bad, 'register', {'actual_version': 'candidate-2'})['status'], 'version_mismatch')
        self.change(bad, 'start-use', {'task': '回归'}, status=409)
        rollback = {'target_submission_id': good['id'], 'confirm_data_limit': True}
        self.change(good, 'rollback', rollback, status=409)
        self.reported_version = 'good-1'
        recovered = self.change(bad, 'rollback', rollback)
        self.assertEqual((recovered['status'], recovered['rollback_of_id'], recovered['actual_sha']), ('ready', bad['id'], 'good-1'))
        self.change(bad, 'rollback', rollback, status=409)

    def test_unverified_environment_name_cannot_be_bound(self):
        repo = self.post('repositories/', {'key': 'orders', 'pipeline_ref': 'qa-ci'}, 201)
        self.post('environments/', {'name': '另一个环境', 'target': 'orders-qa', 'mode': 'ci',
                                    'repository_id': repo['id'], 'gitlab_environment': 'not-approved',
                                    'responsible_id': self.owner.pk}, 400)


@skipUnless(connection.vendor == 'postgresql', 'requires PostgreSQL transaction locking')
class ConcurrentDeliveryTests(TransactionTestCase):
    def test_in_progress_package_probe_blocks_second_deployment(self):
        from .delivery import DeliveryError, change
        from .delivery_models import DeliveryEnvironment, TestSubmission

        user = create_supervisor('shared-qa-owner')
        project = Project.objects.create(owner=user, name='shared QA')
        env = DeliveryEnvironment.objects.create(project=project, name='QA', mode='package', target='qa', access_url=QA)
        first, second = [TestSubmission.objects.create(project=project, environment=env, title=version, ref=version,
                         ref_type='delivery', requested_sha=version, access_url=QA) for version in ('v1', 'v2')]
        entered, finish = Event(), Event()

        def health(row):
            if row.pk == first.pk:
                entered.set()
                if not finish.wait(8):
                    raise TimeoutError('package probe did not finish')
            return 'ready', row.requested_sha

        def run_first():
            try:
                return change(first, user, actual_version='v1').status
            finally:
                close_old_connections()

        with patch('apps.test_mgmt.delivery.target', return_value={'access_url': QA}), patch('apps.test_mgmt.delivery.health', side_effect=health):
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(run_first)
                try:
                    self.assertTrue(entered.wait(8))
                    with self.assertRaises(DeliveryError) as caught:
                        change(second, user, actual_version='v2')
                    self.assertEqual(caught.exception.status, 409)
                finally:
                    finish.set()
                self.assertEqual(pending.result(timeout=8), 'ready')
        env.refresh_from_db()
        self.assertEqual(env.current_submission_id, first.pk)
