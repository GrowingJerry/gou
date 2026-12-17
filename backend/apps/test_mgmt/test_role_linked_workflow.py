import json
import os
import secrets
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.utils import timezone
from requests import Response

from apps.api_test.models import ContractRevision, ContractRun, ContractScenario
from apps.core.models import PlatformAccount, Project
from apps.test_mgmt.models import ReportArtifact


class RoleLinkedWorkflow(TestCase):
    """从真实会话和项目入口验收到报告；只有获准 QA 订单服务的传输被替代。"""

    def write(self, client, url, payload, status=200):
        token = client.get('/api/v1/auth/csrf/').json()['data']['csrfToken']
        result = client.post(url, payload, content_type='application/json', HTTP_X_CSRFTOKEN=token,
                             HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        self.assertEqual(result.status_code, status, result.json().get('message'))
        return result.json()['data']

    def login(self, name, password):
        client = Client(enforce_csrf_checks=True)
        self.write(client, '/api/v1/auth/login/', {'username': name, 'password': password})
        return client

    def test_from_provisioned_accounts_and_saved_data_to_permission_scoped_report(self):
        password = secrets.token_urlsafe(24)
        fixed = User.objects.create_user('admin', password=password)
        PlatformAccount.objects.create(user=fixed, role='supervisor', is_fixed_admin=True)
        admin = self.login('admin', password)
        people = {}
        for name, role in [('order-lead', 'supervisor'), ('qa-a', 'tester'), ('qa-b', 'tester'), ('review-lead', 'supervisor')]:
            secret = secrets.token_urlsafe(24)
            identity = self.write(admin, '/api/v1/auth/users/', {'username': name, 'password': secret, 'role': role}, 201)
            people[name] = self.login(name, secret), identity['id']
        lead, _ = people['order-lead']
        project = self.write(lead, '/api/v1/ui/projects/', {'name': '订单只读验收'})['id']
        Project.objects.get(pk=project).members.add(people['qa-a'][1], people['qa-b'][1])
        base = f'/api/v1/mgmt/{project}/'
        for name in ['qa-a', 'qa-b']:
            client, _ = people[name]
            self.write(client, base + 'work-logs/', {'work_date': timezone.localdate().isoformat(), 'stage': 'project',
                       'task_id': None, 'content': name + ' 订单核对', 'outcome': '已登记'}, 201)
        for name, expected in [('qa-a', {'qa-a', 'qa-b'}), ('qa-b', {'qa-a', 'qa-b'}),
                               ('review-lead', {'qa-a', 'qa-b'})]:
            client, _ = people[name]
            state = client.get('/api/v1/mgmt/pm/').json()['data']['model']
            self.assertEqual({r['recorderName'] for r in state['worklogs']}, expected)
            self.assertEqual(client.get('/api/v1/auth/users/').status_code, 403)

        service = 'https://orders.example.test'
        path = '/order/status'
        target = service + path
        def create(key, **fields):
            return self.write(lead, base + key + '/', fields, 201)['id']
        ds = create('datasets', name='订单金额', schema=['amount'], rows=[{'amount': '0.00'}, {'amount': '15.00'}])
        self.write(lead, base + 'datasets/', {'name': '缺金额', 'schema': ['amount'], 'rows': [{}]}, 400)
        group = create('collections', name='订单查询')
        env = create('environments', name='本地替身', base_url=service)
        create('requests', name='按金额筛选', collection_id=group, path=path, query={'amount': '{{amount}}'})
        scene = create('scenarios', name='有界只读', endpoint=target, users=1, duration_seconds=1, ramp_up_seconds=0)
        observed = []
        def orders(_session, method, url, **options):
            self.assertEqual((method, url), ('GET', target))
            self.assertFalse(options['allow_redirects'])
            observed.append(options['params']['amount'])
            response = Response(); response.status_code = 200; response._content = b'{}'; response._content_consumed = True
            return response
        with patch.dict(os.environ, {'QUALITY_HTTP_TARGETS': json.dumps({str(project): {target: ['GET']}})}), \
                patch('requests.sessions.Session.request', autospec=True, side_effect=orders):
            source = self.write(lead, base + 'actions/api/', {'id': group, 'environment_id': env, 'dataset_id': ds})
            self.assertEqual(source['status'], 'passed')
            self.assertEqual(observed, ['0.00', '15.00'])
            run = lead.get(base + 'api-runs/').json()['data']['results'][0]
            self.assertIs(run['perf_eligible'], True)
            payload = {'id': scene, 'upstream': {'kind': 'manual', 'id': run['id']}}
            self.write(people['review-lead'][0], base + 'actions/perf/', payload, 200)
            result = self.write(lead, base + 'actions/perf/', payload)
            self.assertEqual(result['status'], 'passed')
            self.assertEqual(set(observed[2:]), {'0.00', '15.00'})
            count = len(observed)
            self.assertEqual(self.write(lead, base + 'actions/perf/', payload)['report_id'], result['report_id'])
            self.assertEqual(len(observed), count)
            report = lead.get(base + f'reports/{result["report_id"]}/').json()['data']
            self.assertEqual((report['provenance']['upstream_kind'], report['provenance']['upstream_id']), ('manual', run['id']))


class HistoricalReportPrivacy(TestCase):
    def test_contract_run_and_both_report_views_mask_legacy_inputs_without_rewriting_history(self):
        viewer = User.objects.create_user('sample-reader')
        project = Project.objects.create(owner=User.objects.create_user('sample-owner'), name='历史报告兼容')
        PlatformAccount.objects.create(user=project.owner, role='supervisor')
        project.members.add(viewer)
        self.client.force_login(viewer)
        sample_id = 810020031  # synthetic value, not an actual customer
        original = {'workflow': 'contract', 'data': {'rows': [{'row_id': 'row-a', 'inputs': {'customer': sample_id},
                                                               'input_fingerprint': 'f' * 64, 'outputs': {}}]}}
        report = ReportArtifact.objects.create(project=project, source='api', name='旧版契约报告', summary=original)
        scenario = ContractScenario.objects.create(project=project, name='旧版场景', case_id=1)
        rev = ContractRevision.objects.create(project=project, submission_id=1, commit_sha='a' * 40,
                                              source='manual', digest='b' * 64, version=1)
        run = ContractRun.objects.create(scenario=scenario, revision=rev, report=report, submission_id=1, environment_id=1,
                                         request_key=uuid4(), scenario_version=1, fingerprint='c' * 64, status='passed')
        root = f'/api/v1/mgmt/{project.pk}/'
        for path in (f'contracts/runs/{run.pk}/', f'reports/{report.pk}/', 'reports/'):
            with self.subTest(endpoint=path):
                res = self.client.get(root + path)
                self.assertEqual(res.status_code, 200)
                self.assertNotIn(str(sample_id), res.content.decode())
                self.assertIn('row-a', res.content.decode())
        report.refresh_from_db()
        self.assertEqual(report.summary, original)
