from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ui_auto', '0041_recordstep_action_hover'),
    ]

    operations = [
        migrations.AddField(
            model_name='recordstep',
            name='label',
            field=models.CharField(blank=True, default='', help_text='步骤业务段标签（#114 数据表「跳过.标签」控制列）', max_length=50),
        ),
        migrations.AlterField(
            model_name='recordstep',
            name='action',
            field=models.CharField(choices=[('click', '点击'), ('input', '输入'), ('open', '打开URL'), ('select_option', '选择'), ('assert_text', '文本断言'), ('assert_visible', '可见断言'), ('assert_count', '计数断言'), ('assert_attribute', '属性断言'), ('assert_url', 'URL 断言'), ('assert_title', '标题断言'), ('assert_hidden', '不可见断言'), ('hover', '悬停'), ('wait', '等待'), ('sleep', '休眠')], max_length=20),
        ),
    ]
