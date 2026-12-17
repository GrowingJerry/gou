from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('test_mgmt', '0009_expertreview_reviewer_role')]

    operations = [
        migrations.AddField(
            model_name='expertopinionrevision',
            name='meeting_origin',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE,
                                    related_name='+', to='test_mgmt.expertopinion'),
        ),
    ]
