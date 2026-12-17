from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ui_auto', '0040_recordstep_action_select_option'),
    ]

    operations = [
        migrations.AlterField(
            model_name='recordstep',
            name='action',
            field=models.CharField(choices=[('click', '点击'), ('input', '输入'), ('open', '打开URL'), ('select_option', '选择'), ('assert_text', '文本断言'), ('assert_visible', '可见断言'), ('assert_count', '计数断言'), ('hover', '悬停'), ('wait', '等待'), ('sleep', '休眠')], max_length=20),
        ),
    ]
