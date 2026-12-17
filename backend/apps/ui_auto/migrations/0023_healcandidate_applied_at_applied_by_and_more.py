"""#43/#44：HealCandidate 同 (run, element) 唯一约束 + 采纳持久化字段。

加约束前先 RunPython 去重历史堆叠数据（每组保留 id 最大的最新一条）；
element 为 NULL（元素已删 SET_NULL）的行不参与去重（与部分唯一约束口径一致）。
"""
from django.conf import settings
from django.db import migrations, models
from django.db.models import Max, Q


def dedupe_heal_candidates(apps, schema_editor):
    """同 (run, element) 历史重复留痕去重：每组保留最新一条（id 最大），其余删除。"""
    HealCandidate = apps.get_model('ui_auto', 'HealCandidate')
    keep_ids = (
        HealCandidate.objects.filter(element__isnull=False)
        .values('run_id', 'element_id')
        .annotate(latest_id=Max('id'))
        .values_list('latest_id', flat=True)
    )
    HealCandidate.objects.filter(element__isnull=False).exclude(id__in=keep_ids).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('ui_auto', '0022_testcase_data_sheet'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(dedupe_heal_candidates, migrations.RunPython.noop),
        migrations.AddField(
            model_name='healcandidate',
            name='applied_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='healcandidate',
            name='applied_by',
            field=models.ForeignKey(
                blank=True, help_text='采纳操作人（客户端/系统通道为空）', null=True,
                on_delete=models.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddConstraint(
            model_name='healcandidate',
            constraint=models.UniqueConstraint(
                condition=Q(element__isnull=False), fields=('run', 'element'),
                name='uq_healcandidate_run_element'),
        ),
    ]
