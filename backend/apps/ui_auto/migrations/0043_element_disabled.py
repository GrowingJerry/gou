# US-ELEM-04：Element.disabled 停用态（执行前阻断，可再启用）；存量零回填
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ui_auto', '0042_recordstep_label_and_assert_actions'),
    ]

    operations = [
        migrations.AddField(
            model_name='element',
            name='disabled',
            field=models.BooleanField(
                default=False, help_text='元素停用态（执行前阻断，可再启用）'),
        ),
    ]
