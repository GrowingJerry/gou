from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('test_mgmt', '0010_expertopinionrevision_meeting_origin')]

    operations = [
        migrations.AddField(
            model_name='expertimpact', name='trigger_revision',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name='+', to='test_mgmt.expertopinionrevision'),
        ),
    ]
