# US-ENV-02：viewport 分辨率配置化（录制侧+服务侧）
# RecordSession.viewport NULL=录制端回退 {'width':1280,'height':720}（录制端现状值）；
# TestCase.viewport NULL=执行端回退 {'width':1920,'height':1080}（执行端现状，存量零回归——
# 与录制端默认值不同是有意的：老用例行为不变）。合法范围：宽 320~3840、高 240~2160（整数）。

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ui_auto', '0026_testreport_stats_aggregated_at'),
    ]

    operations = [
        migrations.AddField(
            model_name='recordsession',
            name='viewport',
            field=models.JSONField(blank=True, default=None, help_text='视口分辨率（宽 320~3840 / 高 240~2160；NULL=录制端回退 1280x720）', null=True),
        ),
        migrations.AddField(
            model_name='testcase',
            name='viewport',
            field=models.JSONField(blank=True, default=None, help_text='视口分辨率（宽 320~3840 / 高 240~2160；NULL=执行端回退 1920x1080）', null=True),
        ),
    ]
