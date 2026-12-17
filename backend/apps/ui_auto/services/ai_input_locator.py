"""AI 输入步骤的真实表单属性定位。"""
from html.parser import HTMLParser

from apps.ui_auto.models import Element

_INPUT_ATTRIBUTES = ('placeholder', 'aria-label', 'name', 'id')
_TEXT_METHODS = ('text', 'link text', 'partial link text')


class _FormAttributeParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.controls = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() in ('input', 'textarea', 'select'):
            self.controls.append(dict(attrs))


def _control_attributes(tag_html):
    parser = _FormAttributeParser()
    try:
        parser.feed(tag_html or '')
        parser.close()
    except (ValueError, TypeError):
        return []
    return parser.controls


def apply_ai_input_locator(step, project):
    value = step.value.strip()
    step.method = 'placeholder'
    step.locators = [
        {'method': 'label', 'value': value},
        {'method': 'name', 'value': value},
        {'method': 'id', 'value': value},
    ]
    if not value:
        return

    candidates = Element.objects.filter(
        project=project, disabled=False, merged_into__isnull=True,
        tag_html__icontains=value,
    )
    matched = []
    for element in candidates:
        if not element.method or not element.value or element.method in _TEXT_METHODS:
            continue
        controls = _control_attributes(element.tag_html)
        if any(value == attrs.get(key)
               for attrs in controls for key in _INPUT_ATTRIBUTES):
            matched.append(element)
    if len(matched) != 1:
        return

    element = matched[0]
    step.element = element
    step.method = element.method
    step.value = element.value
    step.elem_index = element.elem_index
    step.locators = element.locators or []
    step.tag_html = element.tag_html
