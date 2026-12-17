# H5 前置漂移检测：记录绑定时的前置来源快照（来源会话/步骤数/指纹）。
# 快照只含 id/计数/哈希，不含 storage_state、密码或步骤明文；存量会话空 dict 零回填。
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ui_auto', '0045_recordsession_pre_cases'),
    ]

    operations = [
        migrations.AddField(
            model_name='recordsession',
            name='pre_case_snapshot',
            field=models.JSONField(
                blank=True, default=dict,
                help_text='前置来源快照（漂移检测，不落凭证）'),
        ),
    ]
