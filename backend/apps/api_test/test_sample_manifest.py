"""Public evidence belongs to the persisted run, not to a later replay or a live dataset."""
import json
import os
from copy import deepcopy
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from requests import Response, Timeout

from apps.core.models import Project
from apps.core.tests.factories import create_supervisor
from apps.test_mgmt.factory import report_inputs
from apps.test_mgmt.models import DataSet, ReportArtifact

from . import perf_inputs
from .models import ApiCollection, ApiEnvironment, ApiRequest, ApiRun
from .sample_manifest import public_report_summary


class ContractSamplePrivacyTests(SimpleTestCase):
    def test_new_evidence_hides_each_input_value_but_preserves_row_evidence(self):
        values = {'customer': 728004101, 'amount': 503.8125, 'flag': False, 'zero': 0, 'nil': None,
                  'label': 'sample-private', 'nested': {'phone': 728004101}, 'token': 'credential-private'}
        row = {'row_id': 'example-row', 'values': values, 'intent': '检查边界', 'expected': '拒绝重复请求',
               'missing_fields': ['optional'], 'invalid_fields': ['amount'], 'outputs': {}}
        published, = report_inputs({'selection': {'template_version_id': 4}, 'rows': [row]})['rows']
        self.assertEqual(published['inputs'], dict.fromkeys(values.keys() - {'token'}, '[已隐藏]'))
        self.assertRegex(published['input_fingerprint'], r'^[a-f0-9]{64}$')
        self.assertEqual((published['row_id'], published['expected'], published['missing_fields']),
                         ('example-row', '拒绝重复请求', ['optional']))
        self.assertEqual(values['customer'], 728004101)

    def test_historical_contract_is_detached_redacted_and_idempotent(self):
        stored = {'workflow': 'contract', 'sample': {'version_id': 4}, 'steps': [{'expected': 200, 'actual': 200}],
                  'data': {'recipe_run_id': 13, 'rows': [{'row_id': 'old-row', 'input_fingerprint': 'f' * 64,
                      'intent': '检查边界', 'expected': '状态正确', 'inputs': {'phone': 728004101, 'amount': 503.8125,
                      'label': 'sample-private', 'nested': ['nested-private'], 'token': 'credential-private'},
                      'outputs': {'safe': '***8888', 'old': 'raw-output-private'}}]}}
        original = deepcopy(stored)
        public = public_report_summary(stored)
        row, = public['data']['rows']
        self.assertEqual(row['inputs'], dict.fromkeys(['phone', 'amount', 'label', 'nested'], '[已隐藏]'))
        self.assertEqual(row['outputs']['safe'], '***8888')
        for private in ('728004101', '503.8125', 'sample-private', 'nested-private', 'credential-private', 'raw-output-private'):
            self.assertNotIn(private, json.dumps(public))
        self.assertEqual((row['row_id'], row['input_fingerprint'], public['sample']), ('old-row', 'f' * 64, {'version_id': 4}))
        self.assertEqual(public_report_summary(public), public)
        public['steps'][0]['actual'] = 418
        self.assertEqual(stored, original)

    def test_non_contract_is_not_reinterpreted_and_missing_history_is_not_filled(self):
        manual = {'data': {'rows': [{'inputs': {'count': 321}}]}, 'checks': []}
        copy = public_report_summary(manual)
        self.assertEqual(copy, manual)
        copy['data']['rows'].clear()
        self.assertEqual(len(manual['data']['rows']), 1)
        for old in (None, [], {'workflow': 'contract', 'steps': []}, {'workflow': 'contract', 'data': {}}):
            self.assertEqual(public_report_summary(old), old)

    def test_malformed_historical_sample_blocks_cannot_echo_values(self):
        for data in ('raw-private', {'rows': 'raw-private'}, {'values': ['raw-private']},
                     {'rows': ['raw-private', {'inputs': ['raw-private'], 'outputs': 'raw-private',
                                               'values': {'unknown': 'raw-private'}}]}):
            with self.subTest(data=data):
                self.assertNotIn('raw-private', json.dumps(public_report_summary({'workflow': 'contract', 'data': data})))


class ManualSampleEvidenceTests(TestCase):
    def setUp(self):
        self.owner = create_supervisor('sample-owner')
        self.project = Project.objects.create(name='sample QA', owner=self.owner)
        self.client.force_login(self.owner)
        self.root = f'/api/v1/mgmt/{self.project.pk}/'
        base = 'https://manifest.example.test'
        self.env = ApiEnvironment.objects.create(project=self.project, name='QA', base_url=base)
        self.collection = ApiCollection.objects.create(project=self.project, name='cases')
        self.req = ApiRequest.objects.create(collection=self.collection, name='check', path='/items')
        self.dataset = DataSet.objects.create(project=self.project, name='samples', schema=['customer'],
                                              rows=[{'customer': 728004101}, {'customer': 728004101}, {'customer': 811004201}])
        self.enterContext(patch.dict(os.environ, {'QUALITY_HTTP_TARGETS': json.dumps({str(self.project.pk): {
            base + '/items': ['GET', 'POST']}})}))
        response = Response()
        response.status_code, response._content, response._content_consumed = 200, b'', True
        self.http = self.enterContext(patch('requests.sessions.Session.request', autospec=True, return_value=response))

    def execute(self, *, dataset=True):
        body = {'id': self.collection.pk, 'environment_id': self.env.pk}
        if dataset:
            body['dataset_id'] = self.dataset.pk
        response = self.client.post(self.root + 'actions/api/', body, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        report = ReportArtifact.objects.get(pk=response.json()['data']['report_id'])
        return ApiRun.objects.get(pk=report.summary['run_id']), report

    def manifest(self, run, report):
        self.assertIn('sample', run.summary, '已落库的手工运行缺少独立于性能资格的样本清单')
        sample = run.summary['sample']
        self.assertEqual(report.summary.get('sample'), sample)
        self.assertEqual(set(sample), {'dataset_id', 'row_count', 'row_ids', 'digest'})
        self.assertRegex(sample['digest'], r'^[a-f0-9]{64}$')
        self.assertEqual((sample['dataset_id'], sample['row_count']), (self.dataset.pk, 3))
        self.assertEqual(len(set(sample['row_ids'])), 3, '重复值的两行也必须可分别定位')
        self.assertEqual(len(sample['row_ids']), 3)
        for row_id in sample['row_ids']:
            self.assertRegex(row_id, r'^[a-f0-9]{64}$')
        for kind, row in [('api-runs', run), ('reports', report)]:
            response = self.client.get(f'{self.root}{kind}/{row.pk}/')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['data']['summary']['sample'], sample)
            self.assertNotIn(b'728004101', response.content)
            self.assertNotIn(b'811004201', response.content)
        return sample

    def test_write_only_runs_keep_distinct_frozen_rows_after_dataset_reorder_and_edit(self):
        self.req.method, self.req.body = 'POST', {'id': '{{customer}}'}
        self.req.save()
        run, report = self.execute()
        self.assertEqual(run.status, 'passed')
        self.assertIsNone(run.perf_snapshot)
        first = self.manifest(run, report)
        self.dataset.rows.reverse()
        self.dataset.save()
        reordered = self.manifest(*self.execute())
        self.assertEqual(reordered['row_ids'], [first['row_ids'][2], *first['row_ids'][:2]])
        self.assertNotEqual(reordered['digest'], first['digest'])
        self.dataset.rows = [{'customer': 'later'}]
        self.dataset.save()
        run.refresh_from_db()
        report.refresh_from_db()
        self.assertEqual(self.manifest(run, report), first)

    def test_failed_run_still_persists_its_source(self):
        self.http.return_value.status_code = 503
        run, report = self.execute()
        self.assertEqual(run.status, 'failed')
        self.assertIsNone(run.perf_snapshot)
        self.manifest(run, report)

    def test_unconfirmed_write_identifies_selected_rows_without_claiming_skipped_rows_were_sent(self):
        self.req.method = 'POST'
        self.req.save()
        self.http.side_effect = Timeout('simulated timeout')
        run, report = self.execute()
        self.assertEqual((run.status, run.total, run.summary['skipped']), ('unconfirmed', 1, 2))
        self.manifest(run, report)

    def test_passed_read_not_safe_to_replay_still_has_public_evidence(self):
        self.req.query = {'token': '{{customer}}'}
        self.req.save()
        run, report = self.execute()
        self.assertEqual(run.status, 'passed')
        self.assertIsNone(run.perf_snapshot)
        self.manifest(run, report)

    def test_replayable_run_uses_the_same_row_ids_and_digest_as_performance(self):
        self.req.query = {'customer': '{{customer}}'}
        self.req.save()
        run, report = self.execute()
        self.assertEqual(self.manifest(run, report), run.perf_snapshot['sample'])
        self.assertEqual([call.kwargs['params'] for call in self.http.call_args_list], self.dataset.rows)

    def test_freezing_replay_hashes_the_sample_batch_only_once(self):
        for use_dataset in (False, True):
            with self.subTest(use_dataset=use_dataset):
                with patch.object(perf_inputs, 'digest', wraps=perf_inputs.digest) as hashed:
                    run, _ = self.execute(dataset=use_dataset)
                self.assertIsNotNone(run.perf_snapshot)
                # A list is the ordered sample batch; the separate envelope digest hashes a dict.
                self.assertEqual(sum(isinstance(call.args[0], list) for call in hashed.call_args_list), 1)

    def test_default_row_is_explicit_but_old_run_and_report_are_not_backfilled(self):
        old_run = ApiRun.objects.create(collection=self.collection, environment=self.env, status='passed')
        old_report = ReportArtifact.objects.create(project=self.project, created_by=self.owner, name='old', source='api',
                                                   summary={'run_id': old_run.pk})
        for kind, row in [('api-runs', old_run), ('reports', old_report)]:
            response = self.client.get(f'{self.root}{kind}/{row.pk}/')
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('sample', response.json()['data']['summary'])
        run, report = self.execute(dataset=False)
        self.assertIn('sample', run.summary)
        sample = run.summary['sample']
        self.assertEqual(report.summary['sample'], sample)
        self.assertIsNone(sample['dataset_id'])
        self.assertEqual((sample['row_count'], sample['row_ids']), (1, ['default']))
        self.assertRegex(sample['digest'], r'^[a-f0-9]{64}$')
        self.assertEqual(run.perf_snapshot['sample'], sample)
        detail = self.client.get(f'{self.root}api-runs/{run.pk}/').json()['data']
        self.assertIs(detail['perf_eligible'], True)
