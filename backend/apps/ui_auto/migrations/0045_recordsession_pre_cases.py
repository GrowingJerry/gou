# US-RECORD-05：录制会话前置链——声明前置用例、链变量与预备进度持久化；
# 状态机增加 preparing（预备中）/prep_failed（预备失败）。
# 三个 JSON 字段均带默认值，存量会话零回填。
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ui_auto', '0044_recordstep_action_choices'),
    ]

    operations = [
        migrations.AddField(
            model_name='recordsession',
            name='pre_cases',
            field=models.JSONField(
                blank=True, default=list,
                help_text='录制前按序原地执行的前置用例 id 列表'),
        ),
        migrations.AddField(
            model_name='recordsession',
            name='pre_chain_vars',
            field=models.JSONField(
                blank=True, default=dict,
                help_text='前置链已生成的链级变量'),
        ),
        migrations.AddField(
            model_name='recordsession',
            name='prep_state',
            field=models.JSONField(
                blank=True, default=dict,
                help_text='前置预备进度与失败留痕（prep_progress 数据源）'),
        ),
        migrations.AlterField(
            model_name='recordsession',
            name='status',
            field=models.CharField(
                choices=[
                    ('preparing', '预备中'),
                    ('prep_failed', '预备失败'),
                    ('recording', '录制中'),
                    ('stopped', '已停止'),
                    ('generated', '已生成脚本'),
                ],
                default='recording', max_length=20),
        ),
    ]
