import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from os import environ
from threading import Thread
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.tests.factories import create_supervisor
from apps.core.models import Project
from .delivery_models import DeliveryUse
from .factory_models import FactoryRun
from .models import ManagedTestCase


class SubmissionWorkflowTests(TestCase):
    def test_duplicate_cancellation_preserves_redacted_versioned_report(self):
        owner = create_supervisor('workflow-owner')
        reviewer = User.objects.create_user('workflow-expert')
        self.project = Project.objects.create(owner=owner, name='订单送测贯通')
        self.project.members.add(reviewer)
        case = ManagedTestCase.objects.create(project=self.project, case_type='api', case_id='FLOW-1', name='重复取消订单')
        version = 'orders-' + 'v' * 113
        order_id = 'fixture-order-12345678'
        secret = 'Bearer qa-workflow-fixture'
        requests_seen = []
        order = {'state': 'PENDING', 'refund_count': 0}

        class OrderQA(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send_json(self, status, value):
                payload = json.dumps(value).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def check_access(self):
                if self.headers.get('Authorization') != secret:
                    self.send_json(403, {})
                    return False
                requests_seen.append((self.command, self.path))
                return True

            def do_GET(self):
                if not self.check_access():
                    return
                if self.path == '/ready':
                    self.send_json(200, {'ready': True, 'version': version})
                elif self.path == '/orders/' + order_id:
                    self.send_json(200, {**order, 'internal': 'never-copy-raw-response'})
                else:
                    self.send_json(404, {})

            def do_POST(self):
                if not self.check_access():
                    return
                if self.path in ('/qa/factory/users', '/qa/factory/orders'):
                    body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    if self.path.endswith('orders') and body.get('user_id') != 'fixture-user-1200':
                        self.send_json(422, {})
                        return
                    self.send_json(201, {'state': 'applied', 'created': True,
                                         'id': order_id if self.path.endswith('orders') else 'fixture-user-1200',
                                         **{key: body[key] for key in ('factory_owner', 'factory_operation')}})
                elif self.path == f'/orders/{order_id}/cancel':
                    if order['state'] != 'CANCELLED':
                        order.update(state='CANCELLED', refund_count=1)
                    self.send_json(200, order)
                else:
                    self.send_json(404, {})

        with ThreadingHTTPServer(('127.0.0.1', 0), OrderQA) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f'http://127.0.0.1:{server.server_port}'
            settings = {str(self.project.pk): {'targets': {'package': {'access_url': base, 'health_url': base + '/ready',
                                                                       'headers_env': 'WORKFLOW_TEST_HEADERS'}}}}
            targets = {base + path: [method] for path, method in (
                ('/qa/factory/users', 'POST'), ('/qa/factory/orders', 'POST'), ('/orders/{id}/cancel', 'POST'),
                ('/orders/{id}', 'GET'), ('/orders/' + order_id + '/cancel', 'POST'), ('/orders/' + order_id, 'GET'),
                ('/qa/factory/users/operation', 'GET'), ('/qa/factory/orders/operation', 'GET'),
                ('/qa/factory/users/cleanup', 'POST'), ('/qa/factory/orders/cleanup', 'POST'),
                ('/qa/factory/users/cleanup-operation', 'GET'), ('/qa/factory/orders/cleanup-operation', 'GET'),
            )}
            try:
                with patch.dict(environ, {'QUALITY_DELIVERY_APPROVALS': json.dumps(settings),
                                          'QUALITY_HTTP_TARGETS': json.dumps({str(self.project.pk): targets}),
                                          'WORKFLOW_TEST_HEADERS': json.dumps({'Authorization': secret})}):
                    self.client.force_login(owner)
                    result, sample, opinion = self.run_workflow(owner, reviewer, case, version)
            finally:
                server.shutdown()
                thread.join(2)

        summary = result['summary']
        self.assertEqual(result['status'], 'passed', summary['first_failure'])
        self.assertEqual(summary['environment']['actual_sha'], version)
        self.assertEqual(summary['sample']['version_id'], sample['id'])
        self.assertEqual(summary['knowledge'], [opinion['version_ref']])
        self.assertEqual(summary['data']['rows'][0]['intent'], '重复请求不得重复退款')
        self.assertEqual(FactoryRun.objects.get(pk=summary['recipe']['run_id']).actual_sha, version)
        self.assertEqual(order, {'state': 'CANCELLED', 'refund_count': 1})
        self.assertEqual(requests_seen.count(('POST', f'/orders/{order_id}/cancel')), 2)
        report = self.client.get(self.endpoint(f'reports/{result["report_id"]}/')).json()['data']
        self.assertEqual(report['summary'], summary)
        for value in (order_id, secret, 'never-copy-raw-response', '原始会议措辞'):
            self.assertNotIn(value, json.dumps(summary, ensure_ascii=False))
        self.assertFalse(DeliveryUse.objects.filter(ended_at__isnull=True).exists())

    def endpoint(self, suffix):
        return f'/api/v1/mgmt/{self.project.pk}/{suffix}'

    def post(self, suffix, payload, status=201):
        response = self.client.post(self.endpoint(suffix), payload, content_type='application/json')
        self.assertEqual(response.status_code, status, response.content)
        return response.json()['data']

    def run_workflow(self, owner, expert, case, version):
        env = self.post('delivery/environments/', {'mode': 'package', 'target': 'package', 'name': 'QA',
                                                    'responsible_id': owner.pk, 'auto_submit': False})
        sub = self.post('delivery/submissions/', {'environment_id': env['id'], 'ref_type': 'delivery',
                                                  'ref': version, 'title': '取消订单送测'})
        submission = sub['id']
        self.post(f'delivery/submissions/{submission}/start-use/', {'task': '未就绪时不能执行'}, 409)
        self.assertEqual(self.post(f'delivery/submissions/{submission}/register/', {'actual_version': version}, 200)['status'], 'ready')

        self.client.force_login(expert)
        opinion = self.post('expert/opinions/', {'title': '重复取消的退款规则', 'original_text': '原始会议措辞',
                    'expert_role': '支付评审专家', 'requirement': 'REQ-1', 'product': '商城', 'version_scope': '测试包',
                    'source': {'kind': 'meeting', 'id': '取消订单评审', 'section': '退款规则'}})
        self.client.force_login(owner)
        op_path = f'expert/opinions/{opinion["id"]}/'
        self.post(op_path + 'reviews/', {'revision': 1, 'decision': 'adopted', 'reason': '支付规则', 'conclusion': '校验退款次数'})
        cases = self.client.get(self.endpoint('expert/targets/'), {'kind': 'case'}).json()['data']['results']
        target = next(row for row in cases if row['id'] == case.pk)
        self.post(op_path + 'links/', {'revision': 1, 'target': {key: target[key] for key in ('kind', 'id', 'version')}})

        rows = self.post('factory/generate/', {'rules': [{'name': 'amount', 'kind': 'decimal', 'min': '1.00', 'max': '3.00', 'scale': 2}],
                                               'count': 2, 'seed': 2026}, 200)['rows']
        rows[1].update(intent='重复请求不得重复退款', expected='退款一次')
        sample = self.post('factory/templates/', {'name': '订单金额', 'rules': [{'name': 'amount', 'kind': 'decimal', 'min': '1.00', 'max': '3.00', 'scale': 2}], 'rows': rows})
        presets = self.client.get(self.endpoint('factory/presets/')).json()['data']
        recipe = self.post('factory/recipes/', next(item for item in presets if item['variant'] == 'repeat'))

        operation = {'parameters': [{'name': 'id', 'in': 'path', 'required': True, 'schema': {'type': 'string'}}],
                     'responses': {'200': {'description': 'OK', 'content': {'application/json': {'schema': {
                         'type': 'object', 'required': ['state', 'refund_count'],
                         'properties': {'state': {'type': 'string'}, 'refund_count': {'type': 'integer'}}}}}}}}
        content = {'openapi': '3.0.3', 'info': {'title': 'Order API', 'version': '1'},
                   'paths': {'/orders/{id}/cancel': {'post': operation}, '/orders/{id}': {'get': operation}}}
        draft = self.post('contracts/imports/', {'submission_id': submission, 'source': 'manual', 'content': json.dumps(content)})
        self.post(f'contracts/imports/{draft["id"]}/apply/', {'renames': []}, 200)
        catalog = self.client.get(self.endpoint('contracts/'), {'submission': submission}).json()['data']
        ids = {item['path']: item['id'] for item in catalog['operations']}
        params = {'id': '{{data.recipe.order_id}}'}
        scenario = self.post('contracts/scenarios/', {'name': '验证重复取消', 'case_id': case.pk, 'revision_id': draft['id'],
                             'steps': [{'key': 'cancel', 'operation_id': ids['/orders/{id}/cancel'], 'path': params},
                                       {'key': 'repeat', 'operation_id': ids['/orders/{id}/cancel'], 'path': params, 'depends_on': ['cancel']},
                                       {'key': 'verify', 'operation_id': ids['/orders/{id}'], 'path': params, 'depends_on': ['repeat'],
                                        'assertions': [{'op': 'equals', 'pointer': '/state', 'value': 'CANCELLED'},
                                                       {'op': 'equals', 'pointer': '/refund_count', 'value': 1}]}]})
        route = f'contracts/scenarios/{scenario["id"]}/runs/'
        payload = {'submission_id': submission, 'selection': {'template_version_id': sample['id'],
                   'recipe_id': recipe['id'], 'row_ids': [sample['rows'][1]['row_id']]}}
        preview = self.post(route + 'preview/', payload, 200)
        self.assertEqual((preview['prepare_calls'], preview['case_calls'], preview['health_calls'], preview['total_calls']),
                         (2, 3, 1, 6))
        return self.post(route, payload), sample, opinion
