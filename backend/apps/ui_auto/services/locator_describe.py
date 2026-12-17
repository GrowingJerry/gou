"""定位人话描述生成器（US-ELEM-04 N3）：method/value → 规则中文描述。

单一事实源：步骤序列化（RecordStepSerializer.locator_desc）与报告时间线失败行
（report_labels.enrich_steps）同源调用，防编辑器与报告页文案漂移（对齐
US-METRICS-03 step_labels 三面一致先例）。

口径（story BR-4）：规则生成非 AI；覆盖不了的形态一律降级「自定义定位」，
不承诺全覆盖，修改一律走重新点选。纯函数无 IO，序列化期逐行计算零开销。
"""
import re

FALLBACK = '自定义定位'
_DESC_LIMIT = 40

# recorder.js role 定位值为「role:name」形态（recorder.js buildSelector 链）
_ROLE_NAMES = {
    'button': '按钮', 'link': '链接', 'textbox': '输入框', 'checkbox': '复选框',
    'radio': '单选框', 'combobox': '下拉框', 'img': '图片', 'image': '图片',
    'heading': '标题', 'table': '表格', 'row': '表格行', 'cell': '单元格',
    'list': '列表', 'listitem': '列表项', 'tab': '标签页', 'dialog': '对话框',
    'menu': '菜单', 'menuitem': '菜单项',
}

_CSS_ID_RE = re.compile(r'^#([\w-]+)$')
_CSS_CLASS_RE = re.compile(r'^\.([\w-]+)$')
_CSS_ATTR_RE = re.compile(r'^\[([\w-]+)=["\']?(.+?)["\']?\]$')
_CSS_TAG_PLACEHOLDER_RE = re.compile(r'^[a-z][\w-]*\[placeholder=["\']?(.+?)["\']?\]$', re.I)
_XPATH_TEXT_RE = re.compile(r"(?:text\(\)\s*=\s*|contains\(\s*text\(\)\s*,\s*)['\"](.+?)['\"]")

# steps.jsonl target 的「前缀=值」形态（与 step_labels._LOCATOR_PREFIXES 同口径）
_TARGET_PREFIXES = {
    'css selector', 'xpath', 'id', 'name', 'class name', 'tag name',
    'link text', 'partial link text', 'role', 'text', 'placeholder',
}


def _clip(text: str) -> str:
    text = str(text or '').strip()
    return text if len(text) <= _DESC_LIMIT else f'{text[:_DESC_LIMIT]}…'


def describe(method, value) -> str:
    """method/value → 人话描述；无法规则化时返回「自定义定位」。"""
    method = str(method or '').strip().lower()
    value = str(value or '').strip()
    if not method or not value:
        return FALLBACK

    if method in ('text', 'link text', 'partial link text'):
        return f'文字「{_clip(value)}」'
    if method == 'placeholder':
        return f'输入框，提示「{_clip(value)}」'
    if method == 'label':
        return f'表单标签「{_clip(value)}」'
    if method == 'role':
        # 形态：role:name（recorder.js）；name 可空
        role, _, name = value.partition(':')
        label = _ROLE_NAMES.get(role.strip().lower())
        if not label:
            return FALLBACK
        name = name.strip()
        return f'{label}「{_clip(name)}」' if name else label
    if method == 'id':
        return f'ID「{_clip(value)}」'
    if method == 'name':
        return f'name「{_clip(value)}」'
    if method == 'class name':
        return f'类「{_clip(value)}」'
    if method == 'tag name':
        return f'「{_clip(value)}」标签'
    if method == 'css selector':
        m = _CSS_ID_RE.match(value)
        if m:
            return f'ID「{_clip(m.group(1))}」'
        m = _CSS_CLASS_RE.match(value)
        if m:
            return f'类「{_clip(m.group(1))}」'
        m = _CSS_TAG_PLACEHOLDER_RE.match(value)
        if m:
            return f'输入框，提示「{_clip(m.group(1))}」'
        m = _CSS_ATTR_RE.match(value)
        if m:
            attr, attr_value = m.group(1).lower(), m.group(2)
            if attr in ('data-testid', 'data-cy'):
                return f'测试标记「{_clip(attr_value)}」'
            if attr == 'name':
                return f'name「{_clip(attr_value)}」'
            if attr == 'placeholder':
                return f'输入框，提示「{_clip(attr_value)}」'
        return FALLBACK
    if method == 'xpath':
        m = _XPATH_TEXT_RE.search(value)
        if m:
            return f'文字「{_clip(m.group(1))}」'
        return FALLBACK
    return FALLBACK


def describe_target(target) -> str:
    """steps.jsonl 的 target（可能为「前缀=值」或裸值）→ 人话描述（报告失败行用）。"""
    text = str(target or '').strip()
    if not text:
        return FALLBACK
    if '=' in text:
        left, right = text.split('=', 1)
        if left.strip().lower() in _TARGET_PREFIXES and right.strip():
            return describe(left.strip(), right.strip())
    # 裸值按 css selector 处理（执行侧 target 主流形态）
    return describe('css selector', text)
