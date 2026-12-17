"""Exercise the GitLab wire contract and Vue UI against an isolated loopback upstream."""

import json
import os
import re
import secrets
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest import skipUnless
from unittest.mock import patch

from django.test import LiveServerTestCase
from playwright.sync_api import expect, sync_playwright

from apps.core.models import Project
from apps.core.tests.factories import create_supervisor


@contextmanager
def upstream():
    state = {'sha': 'a' * 40, 'ci_sha': 'b' * 40, 'triggers': 0, 'variables': {}}
    api_token = secrets.token_urlsafe(20)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, value, status=200):
            body = json.dumps(value).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == '/ready':
                if self.headers.get('PRIVATE-TOKEN'):
                    return self.send({}, 403)
                return self.send({'ready': True, 'version': state['sha']})
            if self.headers.get('PRIVATE-TOKEN') != api_token:
                return self.send({}, 403)
            resources = {
                '/api/v4/projects/42': {'id': 42, 'web_url': base + '/qa/orders',
                                        'permissions': {'project_access': {'access_level': 40}}},
                '/api/v4/projects/42/repository/branches/qa-ci': {'name': 'qa-ci', 'protected': True},
                '/api/v4/projects/42/pipelines/59': {'id': 59, 'project_id': 42, 'ref': 'qa-ci', 'sha': state['ci_sha'],
                                                     'status': 'success'},
                '/api/v4/projects/42/pipelines/59/variables': [{'key': k, 'value': v} for k, v in state['variables'].items()],
                '/api/v4/projects/42/jobs/84': {'id': 84, 'pipeline': {'id': 59}},
            }
            return self.send(resources[self.path]) if self.path in resources else self.send({}, 404)

        def do_POST(self):
            if self.path != '/api/v4/projects/42/pipeline' or self.headers.get('PRIVATE-TOKEN') != api_token:
                return self.send({}, 403)
            data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            state['variables'] = {row['key']: row['value'] for row in data['variables']}
            if data.get('ref') != 'qa-ci' or state['variables'].get('QUALITY_REQUESTED_SHA') != state['sha']:
                return self.send({}, 422)
            state['triggers'] += 1
            self.send({'id': 59, 'project_id': 42, 'ref': 'qa-ci', 'sha': state['ci_sha'], 'status': 'pending'}, 201)

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        base = f'http://127.0.0.1:{server.server_port}'
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield base, api_token, state
        finally:
            server.shutdown()
            thread.join()


@skipUnless(os.environ.get('QUALITY_BROWSER_TEST') == '1', 'requires built Vue frontend and local Chromium')
class GitLabBrowserTest(LiveServerTestCase):
    host = '127.0.0.1'

    def test_configure_receive_tag_trigger_and_verify_callback(self):
        password, hook, callback = (secrets.token_urlsafe(20) for _ in range(3))
        owner = create_supervisor('gitlab-browser-qa', password)
        project = Project.objects.create(name='本地协议验收', owner=owner)
        with upstream() as (base, api_token, state):
            approvals = {str(project.pk): {
                'repositories': {'orders': {'base_url': base, 'project_id': 42, 'api_token_env': 'LOCAL_QA_API',
                                            'webhook_token_env': 'LOCAL_QA_HOOK', 'callback_token_env': 'LOCAL_QA_CALLBACK',
                                            'pipeline_refs': ['qa-ci'], 'environments': {'staging': 'orders-qa'}}},
                'targets': {'orders-qa': {'access_url': base, 'health_url': base + '/ready'}},
            }}
            with patch.dict(os.environ, {'QUALITY_DELIVERY_APPROVALS': json.dumps(approvals), 'LOCAL_QA_API': api_token,
                                         'LOCAL_QA_HOOK': hook, 'LOCAL_QA_CALLBACK': callback}), sync_playwright() as pw:
                browser = pw.chromium.launch(channel=os.environ.get('QUALITY_BROWSER_CHANNEL') or None)
                page = browser.new_page(viewport={'width': 1440, 'height': 900})
                page.goto(f'{self.live_server_url}/deployments?project={project.pk}&delivery=app')
                page.get_by_placeholder('请输入用户名').fill(owner.username)
                page.get_by_placeholder('请输入密码').fill(password)
                page.locator('button[type=submit]').click()
                page.get_by_text('GitLab 仓库设置', exact=True).click()
                page.get_by_role('button', name='添加仓库').click()
                dialog = page.get_by_role('dialog', name='添加仓库')
                dialog.get_by_label('仓库别名').select_option('orders')
                dialog.get_by_label('标签规则（每行一条）').fill('v*')
                dialog.get_by_label('流水线编排分支').fill('qa-ci')
                dialog.get_by_role('button', name='保存配置').click()
                hook_url = page.locator('code').filter(has_text=re.compile(r'/webhook/$'))
                expect(hook_url).to_be_visible()
                machine_url = hook_url.inner_text()
                callback_url = page.locator('code').filter(has_text=re.compile(r'/callback/$')).inner_text()
                page.get_by_role('button', name='添加环境').click()
                dialog = page.get_by_role('dialog', name='添加环境')
                dialog.get_by_label('环境名称', exact=True).fill('订单 QA')
                dialog.get_by_label('接入目标别名').select_option('orders-qa')
                dialog.get_by_label('负责人').select_option(str(owner.pk))
                dialog.get_by_role('combobox', name=re.compile('^GitLab 仓库')).select_option(label='orders')
                dialog.get_by_label('GitLab 环境名称').fill('staging')
                dialog.get_by_role('checkbox').check()
                dialog.get_by_role('button', name='保存配置').click()
                expect(page.get_by_role('button', name='订单 QA', exact=True)).to_be_visible()

                machine = pw.request.new_context()
                event = {'object_kind': 'tag_push', 'project': {'id': 42}, 'ref': 'refs/tags/v1', 'after': state['sha']}
                headers = {'X-Gitlab-Event': 'Tag Push Hook', 'X-Gitlab-Token': hook, 'Idempotency-Key': 'test-tag-v1'}
                for _ in range(2):
                    self.assertEqual(machine.post(machine_url, data=event, headers=headers).status, 202)
                page.get_by_role('button', name='刷新环境').click()
                record = page.get_by_role('button', name='GitLab v1', exact=True)
                expect(record).to_have_count(1)
                record.click()
                detail = page.get_by_role('region', name='送测详情')
                expect(detail.get_by_role('link', name='前往接口测试')).not_to_be_visible()
                detail.get_by_role('button', name='触发部署').click()
                expect(detail.get_by_role('link', name='流水线 #59')).to_be_visible()
                self.assertEqual(state['triggers'], 1)
                message = {'project_id': 42, 'submission_id': int(state['variables']['QUALITY_SUBMISSION_ID']),
                           'requested_sha': state['sha'], 'pipeline_id': 59, 'job_id': 84,
                           'phase': 'deploy', 'status': 'success'}
                wrong = machine.post(callback_url, data=message, headers={'X-Quality-Deploy-Token': hook})
                self.assertEqual(wrong.status, 403)
                result = machine.post(callback_url, data=message, headers={'X-Quality-Deploy-Token': callback})
                self.assertEqual((result.status, result.json()['data']['status']), (200, 'ready'))
                page.reload()
                expect(detail.get_by_role('link', name='部署日志')).to_have_attribute('href', base + '/qa/orders/-/jobs/84')
                expect(detail.get_by_role('link', name='前往接口测试')).to_be_visible()
                self.assertNotIn(api_token, page.locator('body').inner_text())
                machine.dispose()
                browser.close()
