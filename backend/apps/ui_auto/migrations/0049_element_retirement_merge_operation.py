# Generated manually for #128 D2 logical retirement and idempotent merge.

import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0004_project_env_vars'),
        ('ui_auto', '0048_record_session_operation'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='element',
            name='merged_into',
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name='retired_sources', to='ui_auto.element',
                help_text='逻辑退役后指向的合并目标'),
        ),
        migrations.AddField(
            model_name='element',
            name='retired_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='element',
            name='retired_by',
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name='+', to=settings.AUTH_USER_MODEL),
        ),
        migrations.RemoveConstraint(
            model_name='element',
            name='uq_element_project_locator',
        ),
        migrations.AddConstraint(
            model_name='element',
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    models.Q(('method', ''), _negated=True),
                    models.Q(('value', ''), _negated=True),
                    ('merged_into__isnull', True),
                ),
                fields=('project', 'method', 'value'),
                name='uq_element_project_locator'),
        ),
        migrations.CreateModel(
            name='ElementMergeOperation',
            fields=[
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('source_element_id', models.BigIntegerField()),
                ('target_element_id', models.BigIntegerField()),
                ('source_version', models.PositiveIntegerField()),
                ('target_version', models.PositiveIntegerField()),
                ('request_fingerprint', models.CharField(max_length=64)),
                ('status', models.CharField(
                    choices=[('pending', '待执行/执行中'), ('succeeded', '已成功'),
                             ('blocked', '已阻断'), ('failed', '失败')],
                    default='pending', max_length=20)),
                ('block_type', models.CharField(blank=True, default='', max_length=50)),
                ('error_code', models.CharField(blank=True, default='', max_length=50)),
                ('error_message', models.CharField(blank=True, default='', max_length=500)),
                ('result', models.JSONField(blank=True, default=dict)),
                ('lease_expires_at', models.DateTimeField(blank=True, null=True)),
                ('lease_token', models.PositiveIntegerField(default=0)),
                ('attempt_count', models.PositiveIntegerField(default=0)),
                ('started_at', models.DateTimeField(blank=True, null=True)),
                ('finished_at', models.DateTimeField(blank=True, null=True)),
                ('created_by', models.ForeignKey(
                    null=True, on_delete=django.db.models.deletion.SET_NULL,
                    related_name='element_merge_operations', to=settings.AUTH_USER_MODEL)),
                ('project', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='element_merge_operations', to='core.project')),
            ],
            options={
                'db_table': 'ui_elementmergeoperation',
                'ordering': ['-created_at'],
                'indexes': [
                    models.Index(fields=['project', 'status'], name='ui_elementm_project_de884d_idx'),
                    models.Index(fields=['created_by'], name='ui_elementm_created_4446d3_idx'),
                    models.Index(fields=['status', 'lease_expires_at'], name='ui_elementm_status_e2e456_idx'),
                    models.Index(fields=['source_element_id'], name='ui_elementm_source__751961_idx'),
                    models.Index(fields=['target_element_id'], name='ui_elementm_target__63a35a_idx'),
                ],
            },
        ),
    ]
