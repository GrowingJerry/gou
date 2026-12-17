from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase

from apps.api_test.models import ApiCollection, ApiRun
from apps.core.models import PlatformAccount, Project
from apps.perf_test.models import PerfRun, PerfScenario
from apps.test_mgmt.models import ManagedTestCase, ReportArtifact, TestPlan
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport


class PlanResultBackfill(TestCase):
    """验证计划确认的证据、身份和版本边界。"""

    def setUp(self):
        self.owner = User.objects.create_user('plan-owner', password='x' * 20)
        PlatformAccount.objects.create(user=self.owner, role='supervisor')
        self.project = Project.objects.create(owner=self.owner, name='计划回填')
        self.client.force_login(self.owner)

        self.ui_case = ManagedTestCase.objects.create(
            project=self.project, case_id='TC-UI', name='登录验证', case_type='ui')
        ui_case = UiTestCase.objects.create(project=self.project, name='登录验证', created_by=self.owner)
        TestReport.objects.create(project=self.project, case=ui_case, status='success',
                                  total=2, passed=2, failed=0)

        self.api_case = ManagedTestCase.objects.create(
            project=self.project, case_id='TC-API', name='订单查询', case_type='api')
        collection = ApiCollection.objects.create(project=self.project, name='订单查询')
        ApiRun.objects.create(collection=collection, status='passed', total=1, passed=1, failed=0)

        self.perf_case = ManagedTestCase.objects.create(
            project=self.project, case_id='TC-PERF', name='首页压测', case_type='perf')
        scenario = PerfScenario.objects.create(
            project=self.project, name='首页压测', endpoint='https://app.example.test', users=1,
            duration_seconds=1, ramp_up_seconds=0)
        PerfRun.objects.create(scenario=scenario, status='failed', error_rate=0.3)

        self.unmatched = ManagedTestCase.objects.create(
            project=self.project, case_id='TC-NONE', name='无证据用例', case_type='ui')

        self.plan = TestPlan.objects.create(
            project=self.project, name='回归计划',
            case_ids=[self.ui_case.pk, self.api_case.pk, self.perf_case.pk, self.unmatched.pk])

    def url(self, action):
        return f'/api/v1/mgmt/{self.project.pk}/actions/{action}/'

    def post(self, action, body):
        return self.client.post(self.url(action), body, content_type='application/json')

    def payload(self):
        preview = self.post('plan-preview', {'id': self.plan.pk}).json()['data']
        return {'id': self.plan.pk, 'plan_version': preview['plan']['version'], 'confirmation': preview['confirmation'],
                'results': [{'case_id': row['id'], 'version': row['version'], 'execution': row['execution'],
                             'status': 'passed'} for row in preview['cases']]}

    def test_same_names_and_previous_status_are_not_evidence(self):
        self.ui_case.status = 'passed'
        self.ui_case.save()
        rows = self.post('plan-preview', {'id': self.plan.pk}).json()['data']['cases']
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(row['suggested'] == '' and row['execution'] is None for row in rows))

    def test_signed_manual_confirmation_replay_does_not_write_again(self):
        payload = self.payload()
        result = self.post('plan', payload)
        self.assertEqual(result.status_code, 200, result.content)
        report = ReportArtifact.objects.get(pk=result.json()['data']['report_id'])
        self.assertEqual(report.summary['confirmed_by'], self.owner.pk)
        self.assertTrue(all(row['method'] == 'manual' and row['execution'] is None for row in report.summary['cases']))
        self.assertEqual(self.post('plan', payload).status_code, 409)
        self.assertEqual(self.post('plan', {'id': self.plan.pk}).json()['data']['report_id'], report.pk)
        self.assertEqual(ReportArtifact.objects.filter(source='plan').count(), 1)

    def test_stale_plan_and_case_previews(self):
        payload = self.payload()
        self.plan.version = 'v2'
        self.plan.save()
        self.assertEqual(self.post('plan', payload).status_code, 409)
        payload = self.payload()
        self.api_case.expected = '更新断言'
        self.api_case.save()
        self.assertEqual(self.post('plan', payload).status_code, 409)
        self.assertFalse(ReportArtifact.objects.exists())

    def test_out_of_scope_duplicate_and_fabricated_evidence(self):
        for change, code in [({'case_id': 99999}, 400), ({'case_id': self.ui_case.pk}, 400),
                             ({'execution': {'run_id': 1}}, 409), ({'version': 'older'}, 409)]:
            payload = self.payload()
            payload['results'][-1].update(change)
            self.assertEqual(self.post('plan', payload).status_code, code)
        self.assertFalse(ManagedTestCase.objects.exclude(status='draft').exists())

    def test_unsigned_expired_and_other_user(self):
        payload = self.payload()
        self.assertEqual(self.post('plan', {**payload, 'confirmation': ''}).status_code, 409)
        with patch('django.core.signing.time.time', return_value=1):
            expired = self.payload()
        self.assertEqual(self.post('plan', expired).status_code, 409)
        other = User.objects.create_user('other-supervisor')
        PlatformAccount.objects.create(user=other, role='supervisor')
        self.client.force_login(other)
        self.assertEqual(self.post('plan', payload).status_code, 409)
        self.assertFalse(ReportArtifact.objects.exists())

    def test_manual_registration_without_preview(self):
        self.assertEqual(self.post('plan', {'id': self.plan.pk}).status_code, 400)
        ManagedTestCase.objects.filter(project=self.project).update(status='passed')
        res = self.post('plan', {'id': self.plan.pk})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(ReportArtifact.objects.get().passed, 4)
