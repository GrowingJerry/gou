import re


_STEP_ZOOM_STYLE = '''<style>
.report-shot-zoom{display:inline-block;cursor:zoom-in;}
.report-shot-zoom:target{position:fixed;inset:0;z-index:10000;display:flex;align-items:center;justify-content:center;padding:24px;background:rgba(15,23,42,.92);}
.report-shot-zoom:target img{display:block;width:auto!important;height:auto!important;max-width:96vw!important;max-height:96vh!important;object-fit:contain;background:#fff;}
.report-shot-close{display:none;text-decoration:none;font:28px/1 Arial,sans-serif;color:#fff;background:rgba(15,23,42,.72);border-radius:4px;padding:10px 14px;}
.report-shot-zoom:target+.report-shot-close{display:block;position:fixed;top:16px;right:20px;z-index:10001;}
</style>'''


def enable_step_screenshot_zoom(html_content):
    """为步骤表图片添加纯 CSS 放大层，不复制图片也不引入脚本。"""
    start = html_content.find('<h2>执行步骤</h2>')
    if start < 0:
        return html_content
    end = html_content.find('</table>', start)
    if end < 0:
        return html_content
    section = html_content[start:end]
    section = section.replace('<table>', '<table id="report-step-table">', 1)
    index = 0

    def replace_image(match):
        nonlocal index
        index += 1
        target = f'report-step-shot-{index}'
        image = match.group(0)
        return (f'<a id="{target}" class="report-shot-zoom" href="#{target}" '
                f'title="点击放大截图">{image}</a>'
                f'<a class="report-shot-close" href="#report-step-table" '
                f'aria-label="关闭放大截图">× 关闭</a>')

    section = re.sub(r'<img\b[^>]*>', replace_image, section)
    result = html_content[:start] + section + html_content[end:]
    if '</head>' in result:
        result = result.replace('</head>', _STEP_ZOOM_STYLE + '</head>', 1)
    return result
