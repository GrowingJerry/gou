# #126 前置软失效标记：前置被 force 删除自动解绑时为消费者置标，知情后清标。
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ui_auto', '0046_recordsession_pre_case_snapshot'),
    ]

    operations = [
        migrations.AddField(
            model_name='testcase',
            name='pre_case_stale',
            field=models.BooleanField(
                default=False,
                help_text='绑定的前置曾被删除（执行链可能不完整，知情后清标）'),
        ),
    ]
