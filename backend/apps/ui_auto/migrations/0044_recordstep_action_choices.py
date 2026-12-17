# US-ELEM-04：RecordStep.action choices 补齐录制器实际产出动作族（步骤编辑器动作下拉
# 可编辑的校验口径）；choices 只影响校验，DB 列不变
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ui_auto', '0043_element_disabled'),
    ]

    operations = [
        migrations.AlterField(
            model_name='recordstep',
            name='action',
            field=models.CharField(
                choices=[
                    ('click', '点击'), ('input', '输入'), ('open', '打开URL'),
                    ('select_option', '选择'),
                    ('assert_text', '文本断言'), ('assert_visible', '可见断言'),
                    ('assert_count', '计数断言'),
                    ('assert_attribute', '属性断言'),
                    ('assert_url', 'URL 断言'),
                    ('assert_title', '标题断言'),
                    ('assert_hidden', '不可见断言'),
                    ('hover', '悬停'),
                    ('wait', '等待'), ('sleep', '休眠'),
                    ('dblclick', '双击'), ('contextmenu', '右键'),
                    ('scroll', '滚动'), ('drag', '拖拽'),
                    ('upload', '上传'), ('download', '下载断言'),
                    ('key_press', '按键'), ('switch_tab', '切换标签页'),
                ],
                max_length=20),
        ),
    ]
