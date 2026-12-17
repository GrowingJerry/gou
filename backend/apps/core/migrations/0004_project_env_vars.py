from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0003_apitoken_run_id'),
    ]

    operations = [
        migrations.AddField(
            model_name='project',
            name='env_vars',
            field=models.JSONField(blank=True, default=dict,
                                   help_text='环境键值配置：{环境地址: {变量名: 值}}'),
        ),
    ]
