from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('test_mgmt', '0008_knowledge_article_names')]

    operations = [
        migrations.AddField(
            model_name='expertreview', name='reviewer_role',
            field=models.CharField(blank=True, max_length=10, null=True),
        ),
        migrations.AddField(
            model_name='expertreview', name='reviewer_snapshot', field=models.JSONField(blank=True, null=True),
        ),
    ]
