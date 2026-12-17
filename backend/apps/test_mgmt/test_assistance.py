import json
from unittest.mock import Mock, patch

from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.tests.factories import create_supervisor
from apps.core.ai_service.models import AIProviderConfig
from apps.core.ai_service.providers.base import AIProviderTimeout
from apps.core.models import Project
from .models import ActivityLog, ManagedTestCase, PmState


class AssistanceAcceptance(TestCase):
    def setUp(self):
        self.user = create_supervisor('author')
        self.project = Project.objects.create(name='验收项目', owner=self.user)
        self.client.force_login(self.user)
        self.url = f'/api/v1/mgmt/{self.project.pk}/assistance/'
        self.payload = {'mode': 'generate', 'source': 'REQ-10 v1', 'material': '显示提交确认消息', 'confirmed': True}
        self.item = {'title': '提交确认', 'steps': ['提交有效表单'], 'expected': '出现确认消息', 'finding': '覆盖正常路径'}
        AIProviderConfig.objects.create(model='test-model')

    def post(self, url, payload):
        return self.client.post(url, payload, content_type='application/json')

    def test_analysis_is_read_only_and_human_decision_is_replay_safe(self):
        with patch('apps.test_mgmt.assistance.get_current', return_value=Mock(model='test-model', timeout=60)) as make:
            make.return_value.generate.return_value = json.dumps([self.item])
            result = self.post(self.url, self.payload)
            self.assertEqual(result.status_code, 200)
            self.assertIn('REQ-10 v1', make.return_value.generate.call_args.args[0])
        data = result.json()['data']
        self.assertEqual(data['items'], [self.item])
        self.assertFalse(ManagedTestCase.objects.exists())
        decision = {'receipt': data['receipt'], 'index': 0, 'decision': 'accept', 'reason': '已按需求逐项检查'}
        endpoint = self.url + 'decisions/'
        self.assertEqual(self.post(endpoint, {**decision, 'reason': '  '}).status_code, 400)
        self.assertEqual(self.post(endpoint, {**decision, 'receipt': data['receipt'] + 'other'}).status_code, 400)
        response = self.post(endpoint, decision)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.post(endpoint, decision).json()['data'], response.json()['data'])
        self.assertEqual(self.post(endpoint, {**decision, 'decision': 'reject'}).status_code, 409)
        case = ManagedTestCase.objects.get()
        self.assertEqual((case.project, case.status, case.steps), (self.project, 'draft', self.item['steps']))
        self.assertEqual(ActivityLog.objects.filter(action='accept-suggestion').get().detail['reason'], decision['reason'])

    def test_several_candidates_can_be_adopted_from_the_same_source(self):
        second = self.item | {'title': '再次提交'}
        self.payload['source'] = 'A' * 160
        with patch('apps.test_mgmt.assistance.get_current', return_value=Mock(model='test-model', timeout=60)) as make:
            make.return_value.generate.return_value = json.dumps([self.item, second])
            analysis = self.post(self.url, self.payload).json()['data']
        decisions = [self.post(self.url + 'decisions/', {
            'receipt': analysis['receipt'], 'index': index, 'decision': 'accept', 'reason': '已核对',
        }) for index in range(2)]
        self.assertEqual([response.status_code for response in decisions], [200, 200])
        drafts = list(ManagedTestCase.objects.order_by('pk'))
        self.assertEqual([draft.name for draft in drafts], [self.item['title'], second['title']])
        self.assertEqual([draft.source_ref for draft in drafts], ['ai:' + self.payload['source']] * 2)

    def test_review_has_no_write_before_a_decision_and_reject_creates_no_draft(self):
        payload = {'mode': 'review', 'source': 'CASE-1 v2', 'cases': [self.item | {'name': '提交确认'}], 'confirmed': True}
        with patch('apps.test_mgmt.assistance.get_current', return_value=Mock(model='test-model', timeout=60)) as make:
            make.return_value.generate.return_value = json.dumps([self.item])
            result = self.post(self.url, payload)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.post(self.url + 'decisions/', {
            'receipt': result.json()['data']['receipt'], 'index': 0, 'decision': 'reject', 'reason': '证据不足',
        }).status_code, 200)
        self.assertFalse(ManagedTestCase.objects.exists())
        self.assertTrue(ActivityLog.objects.filter(action='reject-suggestion').exists())

    def test_permission_input_provider_failures_and_controlled_project(self):
        another = User.objects.create_user('visitor')
        self.client.force_login(another)
        self.assertEqual(self.post(self.url, self.payload).status_code, 404)
        self.client.force_login(self.user)
        with patch('apps.test_mgmt.assistance.get_current', return_value=Mock(model='test-model', timeout=60)) as make:
            self.assertEqual(self.post(self.url, self.payload | {'confirmed': False}).status_code, 400)
            make.assert_not_called()
            make.return_value.generate.side_effect = AIProviderTimeout('private endpoint')
            failed = self.post(self.url, self.payload)
            self.assertEqual(failed.status_code, 504)
            self.assertNotIn('private endpoint', failed.content.decode())
            make.return_value.generate.side_effect = None
            make.return_value.generate.return_value = '{"invalid": true}'
            self.assertEqual(self.post(self.url, self.payload).status_code, 502)
            make.reset_mock()
            PmState.objects.create(project=self.project, code='CONTROLLED-01', revision=1,
                                   state={'project': {'classification': 'CONTROLLED'}})
            self.assertFalse(self.client.get(self.url).json()['data']['enabled'])
            self.assertEqual(self.post(self.url, self.payload).status_code, 403)
            make.assert_not_called()
