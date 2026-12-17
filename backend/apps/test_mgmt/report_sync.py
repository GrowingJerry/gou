"""按批次将 UI 执行快照补入统一报告索引。"""

from django.db import models
from django.db.models.functions import Cast

from apps.test_mgmt.models import ReportArtifact
from apps.ui_auto.models import TestReport

UI_SYNC_LIMIT = 300
REPORT_HOT_DAYS = 180


def sync_ui_reports(project, limit=None):
    indexed = ReportArtifact.objects.filter(project=project, source='ui').values('external_id')
    missing = (TestReport.objects.filter(project=project).exclude(status__in=('queued', 'running'))
               .annotate(index_key=Cast('pk', models.CharField())).exclude(index_key__in=indexed)
               .select_related('case').order_by('-pk'))
    processed = 0
    while limit is None or processed < limit:
        size = UI_SYNC_LIMIT if limit is None else min(UI_SYNC_LIMIT, limit - processed)
        runs = list(missing[:size])
        if not runs:
            break
        ReportArtifact.objects.bulk_create([_artifact(project, run) for run in runs], ignore_conflicts=True)
        processed += len(runs)
        if len(runs) < size:
            break
        missing = missing.filter(pk__lt=runs[-1].pk)
    return processed


def ui_artifact_id(run):
    if run.status in ('queued', 'running'):
        return None
    rows = ReportArtifact.objects.filter(project_id=run.project_id, source='ui', external_id=str(run.pk))
    existing = rows.values_list('pk', flat=True).first()
    if existing is not None:
        return existing
    ReportArtifact.objects.bulk_create([_artifact(run.project, run)], ignore_conflicts=True)
    return rows.values_list('pk', flat=True).get()


def _artifact(project, run):
    duration = run.duration_ms
    if duration is None and run.started_at and run.finished_at:
        duration = int((run.finished_at - run.started_at).total_seconds() * 1000)
    case_name = run.case.name if run.case_id else ''
    return ReportArtifact(
        project=project, created_by_id=run.created_by_id, external_id=str(run.pk),
        name=(f'UI 自动化 · {case_name}' if case_name else f'UI 自动化执行 #{run.pk}')[:200],
        report_type='ui', source='ui', status='passed' if run.status == 'success' and not run.failed else 'failed',
        total=run.total, passed=run.passed, failed=run.failed, duration_ms=max(0, duration or 0),
        reported_at=run.finished_at or run.started_at or run.created_at,
        summary={'run_id': run.pk, 'workflow': 'ui', 'case_id': run.case_id, 'case_name': case_name,
                 'host': run.host, 'trigger_type': run.trigger_type,
                 'started_at': run.started_at.isoformat() if run.started_at else None,
                 'finished_at': run.finished_at.isoformat() if run.finished_at else None},
    )
