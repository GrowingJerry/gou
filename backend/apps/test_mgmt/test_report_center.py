import json
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command, CommandError
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from apps.core.models import PlatformAccount, Project
from apps.test_mgmt.models import ReportArtifact
from apps.ui_auto.models import TestReport


class ReportCenterUnification(TestCase):
    """UI 自动化执行记录应幂等归档到统一报告索引，并支持按来源筛选。"""

    def setUp(self):
        self.supervisor = User.objects.create_user('report-supervisor', password='x' * 20)
        PlatformAccount.objects.create(user=self.supervisor, role='supervisor')
        self.project = Project.objects.create(owner=self.supervisor, name='报告统一')
        self.client.force_login(self.supervisor)
        now = timezone.now()
        self.passed_run = TestReport.objects.create(
            project=self.project, status='success', total=3, passed=3, failed=0,
            host='https://app.example.test', trigger_type='manual',
            started_at=now, finished_at=now,
        )
        self.failed_run = TestReport.objects.create(
            project=self.project, status='failed', total=4, passed=2, failed=2,
            host='https://app.example.test', trigger_type='batch',
            started_at=now, finished_at=now,
        )
        TestReport.objects.create(project=self.project, status='running', total=1)

    def url(self, tail=''):
        return f'/api/v1/mgmt/{self.project.pk}/reports/{tail}'

    def test_ui_reports_are_indexed_once_and_filterable(self):
        first = self.client.get(self.url()).json()['data']
        self.assertEqual(first['total'], 2)
        self.assertEqual({row['source'] for row in first['results']}, {'ui'})
        by_run = {row['summary']['run_id']: row for row in first['results']}
        self.assertEqual(by_run[self.passed_run.pk]['status'], 'passed')
        self.assertEqual(by_run[self.failed_run.pk]['status'], 'failed')
        self.assertEqual(by_run[self.failed_run.pk]['failed'], 2)

        # 重复读取不产生重复索引
        second = self.client.get(self.url()).json()['data']
        self.assertEqual(second['total'], 2)
        self.assertEqual(ReportArtifact.objects.filter(project=self.project, source='ui').count(), 2)

        only_ui = self.client.get(self.url() + '?source=ui').json()['data']
        self.assertEqual(only_ui['total'], 2)
        only_api = self.client.get(self.url() + '?source=api').json()['data']
        self.assertEqual(only_api['total'], 0)

    def test_first_read_includes_history_and_preserves_source_time(self):
        old = timezone.now() - timedelta(days=181)
        TestReport.objects.filter(pk=self.passed_run.pk).update(finished_at=old)
        TestReport.objects.bulk_create([TestReport(project=self.project, status='success') for _ in range(301)])
        for _ in range(2):
            data = self.client.get(self.url(), {'period': 'archive', 'source': 'ui'}).json()['data']
            self.assertEqual(data['total'], 1)
            self.assertEqual(data['results'][0]['summary']['run_id'], self.passed_run.pk)
            self.assertEqual(ReportArtifact.objects.filter(project=self.project).count(), 303)
        raw = self.client.get(f'/api/v1/ui/reports/{self.passed_run.pk}/').json()['data']
        self.assertEqual(raw['artifact_id'], data['results'][0]['id'])

    def test_combined_filters_and_retention_boundary(self):
        now = timezone.now()
        cutoff = now - timedelta(days=180)
        kwargs = dict(project=self.project, source='perf', status='passed', created_by=self.supervisor,
                      name='联动冒烟', reported_at=cutoff, summary={'provenance': {'environment_id': 8, 'submission_id': 9}})
        wanted = ReportArtifact.objects.create(**kwargs)
        for field, value in [('source', 'api'), ('status', 'failed'), ('created_by', None), ('name', '其他'),
                             ('summary', {'provenance': {'environment_id': 8, 'submission_id': 10}}),
                             ('summary', {'provenance': {'environment_id': 3, 'submission_id': 9}}),
                             ('reported_at', cutoff - timedelta(microseconds=1)), ('reported_at', now)]:
            ReportArtifact.objects.create(**{**kwargs, field: value})
        day = timezone.localdate(cutoff).isoformat()
        params = dict(source='perf', status='passed', actor=self.supervisor.pk, environment=8, submission=9,
                      q='联动', period='hot', **{'from': day, 'to': day})
        with patch('django.utils.timezone.now', return_value=now):
            data = self.client.get(self.url(), params).json()['data']
            self.assertEqual([r['id'] for r in data['results']], [wanted.pk])
            self.assertEqual(data['total'], 1)
        self.assertEqual(self.client.get(self.url(), {'actor': -1}).status_code, 400)

    def test_archive_preview_export_and_source_preservation(self):
        old = timezone.now() - timedelta(days=181)
        report = ReportArtifact.objects.create(project=self.project, name='旧报告', reported_at=old, summary={'run_id': 17})
        ReportArtifact.objects.create(project=self.project, name='热报告')
        output = StringIO()
        call_command('archive_reports', project=self.project.pk, stdout=output)
        self.assertIn('1 条', output.getvalue())
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'reports.jsonl'
            call_command('archive_reports', project=self.project.pk, output=path, stdout=output)
            row = json.loads(path.read_text())
            self.assertEqual((row['id'], row['summary']), (report.pk, {'run_id': 17}))
            with self.assertRaises(CommandError):
                call_command('archive_reports', project=self.project.pk, output=path)
        report.refresh_from_db()
        self.assertEqual(report.summary['run_id'], 17)
        self.assertEqual(ReportArtifact.objects.count(), 2)

    def test_report_detail_exposes_ui_run_id(self):
        report = ReportArtifact.objects.create(
            project=self.project, source='api', name='接口报告', summary={}
        )
        self.client.get(self.url())  # 触发归档
        ui_row = self.client.get(self.url() + '?source=ui').json()['data']['results'][0]
        detail = self.client.get(self.url(f'{ui_row["id"]}/')).json()['data']
        self.assertEqual(detail['source'], 'ui')
        self.assertIn(detail['summary']['run_id'], (self.passed_run.pk, self.failed_run.pk))
        # 已有非 UI 报告不受影响
        self.assertTrue(ReportArtifact.objects.filter(pk=report.pk, source='api').exists())
