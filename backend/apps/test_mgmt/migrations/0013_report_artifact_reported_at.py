from django.db import migrations, models
from django.db.models.functions import Coalesce
from django.utils import timezone


def restore_report_dates(apps, schema_editor):
    reports = apps.get_model('test_mgmt', 'ReportArtifact').objects.using(schema_editor.connection.alias)
    runs = apps.get_model('ui_auto', 'TestReport').objects.using(schema_editor.connection.alias)
    reports.update(reported_at=models.F('created_at'))
    # external_id is text and legacy records may contain non-numeric values.
    batch = []
    for report in reports.filter(source='ui').only('id', 'project_id', 'external_id').iterator(chunk_size=300):
        if report.external_id.isascii() and report.external_id.isdecimal() and len(report.external_id) <= 19 and int(report.external_id) < 2**63:
            batch.append(report)
        if len(batch) == 300:
            update_dates(reports, runs, batch)
            batch.clear()
    if batch:
        update_dates(reports, runs, batch)


def update_dates(reports, runs, batch):
    dates = {(project, str(pk)): date for project, pk, date in runs.filter(pk__in=[int(r.external_id) for r in batch])
             .annotate(date=Coalesce('finished_at', 'started_at', 'created_at')).values_list('project_id', 'id', 'date')}
    matched = []
    for report in batch:
        if date := dates.get((report.project_id, report.external_id)):
            report.reported_at = date
            matched.append(report)
    reports.bulk_update(matched, ['reported_at'])


class Migration(migrations.Migration):
    dependencies = [('test_mgmt', '0012_report_artifact_external_id'), ('ui_auto', '0032_testreport_duration_ms_testreport_error_info')]
    operations = [
        migrations.AddField(model_name='reportartifact', name='reported_at', field=models.DateTimeField(default=timezone.now, db_index=True)),
        migrations.RunPython(restore_report_dates, migrations.RunPython.noop),
    ]
