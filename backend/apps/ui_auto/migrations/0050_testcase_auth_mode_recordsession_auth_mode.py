from django.db import migrations, models


def forwards(apps, schema_editor):
    TestCase = apps.get_model('ui_auto', 'TestCase')
    RecordSession = apps.get_model('ui_auto', 'RecordSession')
    TestCase.objects.filter(auth_profile__isnull=False).update(auth_mode='profile')
    RecordSession.objects.filter(auth_profile__isnull=False).update(auth_mode='profile')


def backwards(apps, schema_editor):
    TestCase = apps.get_model('ui_auto', 'TestCase')
    RecordSession = apps.get_model('ui_auto', 'RecordSession')
    TestCase.objects.update(auth_mode='inherit')
    RecordSession.objects.update(auth_mode='inherit')


class Migration(migrations.Migration):
    dependencies = [
        ('ui_auto', '0049_element_retirement_merge_operation'),
    ]

    operations = [
        migrations.AddField(
            model_name='testcase',
            name='auth_mode',
            field=models.CharField(
                choices=[('inherit', '跟随环境/测试集'), ('profile', '指定登录态'),
                         ('anonymous', '明确不注入')],
                default='inherit', max_length=10,
                help_text='登录态策略：继承 / 指定 / 明确不注入'),
        ),
        migrations.AddField(
            model_name='recordsession',
            name='auth_mode',
            field=models.CharField(
                choices=[('inherit', '跟随环境/测试集'), ('profile', '指定登录态'),
                         ('anonymous', '明确不注入')],
                default='inherit', max_length=10,
                help_text='会话登录态策略：继承 / 指定 / 明确不注入'),
        ),
        migrations.RunPython(forwards, backwards),
    ]
