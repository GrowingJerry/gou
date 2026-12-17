"""步骤动作中文口径（US-METRICS-03 单一事实源）：短标签 + 句式模板 + 客户端缓存解析。

三渲染面（Web 报告页 / 客户端 HTML 报告 / 服务端 Word 导出）共用本模块：
- 步骤行文案唯一入口 ``label_for_step``（上下文全取自步骤数据，服务端不回查元素库）；
- 服务端经 ``client_runtime.public.step_labels`` 导入（既有跨端复用惯例）；
- 客户端随 zip 分发，离线时即内置表；在线时可用映射端点返回的表刷新本地缓存
  （缓存带版本，落后于内置表即失效——否则升级后会被旧词条永久钉死）。

红线：仅呈现层文案转换；``RecordStep.action`` / ``steps.jsonl.action`` 保持英文。
"""
import json
import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)

VERSION = '2026-10-22'

# 冻结清单（T-1）：tools.py 落点 + make_scripts 关键字 + RecordStep.ACTION_CHOICES + actionText.js
ACTION_LABELS = {
    'open': '打开',
    'goto': '打开',
    'click': '点击',
    'dblclick': '双击',
    'contextmenu': '右键',
    'hover': '悬停',
    'input': '输入',
    'fill': '输入',              # Playwright 方法名（_LoggingLocator 记录名）
    'select': '选择',
    'select_option': '选择',     # Playwright 方法名
    'check': '勾选',
    'uncheck': '取消勾选',
    'scroll': '滚动',
    'drag': '拖拽',
    'upload': '上传',
    'download': '下载断言',
    'dialog': '对话框',
    'key_press': '按键',
    'press': '按键',             # Playwright 方法名
    'switch_tab': '切换标签页',
    'wait': '等待',
    'sleep': '休眠',
    'screenshot': '截图',
    'assert': '断言',
    'assert_text': '文本断言',
    'assert_visible': '可见断言',
    'assert_count': '计数断言',
    'assert_attribute': '属性断言',  # #112
    'assert_url': 'URL 断言',  # #112
    'assert_title': '标题断言',  # #112
    'assert_hidden': '不可见断言',  # #112
    'skip': '跳过',  # #114 数据表跳过段
    'group': '数据组',
    'auth_inject': '登录态注入',
    'param_check': '参数检查',
    'execute_script': '执行脚本',
}

# 取值类动作：句式里的「值」位从步骤结果或显式 value 取（按键取键名、断言取期望值）
VALUE_ACTIONS = ('input', 'fill', 'select', 'select_option', 'upload', 'download',
                 'press', 'key_press', 'assert_text', 'assert_count',
                 'assert_attribute', 'assert_url', 'assert_title')
_ACTION_ALIASES = {'fill': 'input', 'press': 'key_press', 'select_option': 'select'}
_VALUE_RE = re.compile(r'「(.+?)」')
_LOCATOR_PREFIXES = {
    'css selector', 'xpath', 'id', 'name', 'class name', 'tag name',
    'link text', 'partial link text', 'role', 'text', 'placeholder', 'label',
}


def is_supported(action) -> bool:
    return str(action or '') in ACTION_LABELS


def payload() -> dict:
    """映射端点载荷：版本 + 全量短标签（轻量小表）。"""
    return {'version': VERSION, 'labels': dict(ACTION_LABELS)}


def value_from_result(result) -> str:
    """从步骤结果中取首个「…」内容（客户端已按 SECRET 红线打码，服务端不读明文）。"""
    match = _VALUE_RE.search(str(result or ''))
    return match.group(1) if match else ''


def display_value(step) -> str:
    """步骤展示值：显式 ``value`` 优先，其次从结果「…」提取（仅取值类动作）。

    ``value`` 由执行侧写入 steps.jsonl（容错包装行结果只有「成功（第 N 次尝试）」，
    值必须另行带出）；两处取法收敛在本函数，避免三渲染面各写一份。
    """
    value = str((step or {}).get('value') or '')
    if value:
        return value
    if str((step or {}).get('action') or '') in VALUE_ACTIONS:
        return value_from_result((step or {}).get('result'))
    return ''


def _summary(target, limit: int = 40) -> str:
    text = str(target or '').strip()
    if not text:
        return ''
    if '=' in text:
        left, right = text.split('=', 1)
        if left.strip().lower() in _LOCATOR_PREFIXES and right.strip():
            text = right.strip()
    return text if len(text) <= limit else f'{text[:limit]}…'


def _quote(text) -> str:
    return f'「{text}」'


def _subject(element_name: str, target: str) -> str:
    return str(element_name or '').strip() or _summary(target)


def sentence(action, element_name: str = '', target: str = '', value: str = '',
             url: str = '', labels=None, attribute: str = '') -> str:
    """action + 上下文 → 中文步骤描述；未知动作返回英文原文（BR-10）。

    ``element_name`` 为空时回退 ``target`` 定位摘要；两者皆空且无其它上下文时回退原文
    （AC 边界 3）。``value`` 由调用方保证已按既有口径打码。``labels`` 可注入服务端下发
    的短标签表（缺省内置表）。
    """
    act = str(action or '')
    table = labels if isinstance(labels, dict) and labels else ACTION_LABELS
    if act not in table:
        return act
    display_action = act
    act = _ACTION_ALIASES.get(act, act)
    name = _subject(element_name, target)
    text = str(value or '').strip()
    label = table.get(display_action, ACTION_LABELS.get(act, display_action))

    if act in ('open', 'goto'):
        page = str(url or target or '').strip()
        return f'打开页面 {page}' if page else label
    if act == 'click':
        return f'点击{_quote(name)}' if name else act
    if act == 'dblclick':
        return f'双击{_quote(name)}' if name else act
    if act == 'contextmenu':
        return f'右键{_quote(name)}' if name else act
    if act == 'hover':
        return f'悬停{_quote(name)}' if name else act
    if act == 'input':
        if not name:
            return act
        return f'在{_quote(name)}输入{_quote(text)}' if text else f'在{_quote(name)}输入'
    if act == 'select':
        if not name:
            return act
        return f'在{_quote(name)}选择{_quote(text)}' if text else f'在{_quote(name)}选择'
    if act in ('check', 'uncheck'):
        if not name:
            return act
        return f'{label}{_quote(name)}'
    if act == 'assert_text':
        if not name:
            return act
        return f'断言{_quote(name)}文本包含{_quote(text)}' if text else f'断言{_quote(name)}'
    if act == 'assert_visible':
        return f'断言{_quote(name)}可见' if name else act
    if act == 'assert_count':
        if not name:
            return act
        return f'断言{_quote(name)}数量为 {text}' if text else f'断言{_quote(name)}'
    if act == 'assert_attribute':
        if not name:
            return act
        attr = str(attribute or '').strip()
        attr_part = f'的 {attr} 属性' if attr else '属性'
        return f'断言{_quote(name)}{attr_part}' + (f'为{_quote(text)}' if text else '')
    if act == 'assert_url':
        return f'断言 URL 包含{_quote(text)}' if text else act
    if act == 'assert_title':
        return f'断言标题包含{_quote(text)}' if text else act
    if act == 'assert_hidden':
        return f'断言{_quote(name)}不可见' if name else act
    if act == 'skip':
        return f'按数据表跳过{_quote(name)}' if name else '按数据表跳过'
    if act == 'assert':
        return f'断言{_quote(name)}' if name else act
    if act == 'key_press':
        key = text or _summary(target)
        return f'按键{_quote(key)}' if key else label
    if act == 'dialog':
        detail = _summary(target)
        return f'处理对话框 {detail}' if detail else '处理对话框'
    if act == 'switch_tab':
        detail = _summary(target)
        return f'切换标签页 {detail}' if detail else '切换标签页'
    if act == 'scroll':
        detail = _summary(target)
        return f'滚动页面 {detail}' if detail else '滚动页面'
    if act == 'drag':
        return f'拖拽{_quote(name)}' if name else act
    if act == 'upload':
        detail = text or _summary(target)
        return f'上传文件{_quote(detail)}' if detail else '上传文件'
    if act == 'download':
        detail = text or _summary(target)
        return f'下载断言{_quote(detail)}' if detail else '下载断言'
    if act in ('wait', 'sleep'):
        detail = _summary(target)
        return f'等待 {detail} 秒' if detail else label
    if act == 'screenshot':
        detail = _summary(target)
        return f'截图 {detail}' if detail else '截图'
    if act == 'group':
        detail = _summary(target)
        return f'数据组 {detail}' if detail else '数据组'
    if act == 'auth_inject':
        detail = _summary(target)
        return f'登录态注入 {detail}' if detail else '登录态注入'
    if act == 'param_check':
        detail = _summary(target)
        return f'参数检查 {detail}' if detail else '参数检查'
    if act == 'execute_script':
        detail = _summary(target)
        return f'执行脚本 {detail}' if detail else '执行脚本'
    return act


def label_for_step(step, labels=None) -> str:
    """步骤行中文描述（三渲染面唯一入口）：Web 时间线 / 客户端 HTML / Word 导出均调本函数。

    上下文全部取自步骤数据本身（元素名 / 定位摘要 / 展示值 / open 的 url），不做服务端
    元素库回查——离线 HTML 拿不到元素库，回查会造成同一报告 Web 与 HTML 文案漂移（AC-5）。
    """
    step = step or {}
    action = step.get('action')
    extra = step.get('extra') if isinstance(step.get('extra'), dict) else {}
    return sentence(
        action,
        element_name=str(step.get('element_name') or ''),
        target=step.get('target'),
        value=display_value(step),
        url=step.get('target') if action in ('open', 'goto') else '',
        labels=labels,
        # #112：属性断言句式带属性名（extra.attribute），报告可读性
        attribute=str(step.get('attribute') or extra.get('attribute') or ''),
    )


def _valid_labels(value) -> bool:
    return isinstance(value, dict) and all(
        isinstance(key, str) and isinstance(label, str)
        for key, label in value.items())


def _read_cache(cache_path) -> tuple:
    """读缓存 → (version, labels)；文件缺失/损坏返回 ('', {})。"""
    if not cache_path:
        return '', {}
    try:
        payload_data = json.loads(Path(cache_path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return '', {}
    if not isinstance(payload_data, dict) or not _valid_labels(payload_data.get('labels')):
        return '', {}
    return str(payload_data.get('version') or ''), payload_data['labels']


def _version_key(version) -> tuple:
    """版本比较键：按 ``.``/``-`` 切段取整数（'2026-10-21' → (2026, 10, 21)）。

    无法解析的版本视为最小，等价于「过期缓存」——宁可多拉一次也不钉死旧词条。
    """
    parts = re.split(r'[.\-]', str(version or ''))
    keys = tuple(int(part) for part in parts if part.isdigit())
    return keys or (0,)


def _write_cache(cache_path, version, labels):
    if not cache_path:
        return
    try:
        path = Path(cache_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(
            {'version': version or VERSION, 'labels': labels}, ensure_ascii=False),
            encoding='utf-8')
    except OSError:
        logger.debug('步骤文案缓存写入失败（忽略）: %s', cache_path)


def resolve_labels(cache_path=None, fetcher=None) -> dict:
    """缓存（版本未落后于内置表）→ 服务端拉取（成功覆写缓存）→ 内置表（BR-7 离线降级）。

    缓存必须比对版本：内置表随客户端版本分发，客户端升级后内置表已是新版，若旧缓存
    无条件命中就会永久遮蔽新词条（缓存只是端点快照，基线永远是随版本分发的那份）。
    """
    cached_version, cached = _read_cache(cache_path)
    if cached and _version_key(cached_version) >= _version_key(VERSION):
        return dict(cached)
    if fetcher is not None:
        try:
            data = fetcher()
        except Exception as exc:  # noqa: BLE001 离线/端点异常一律降级，不阻断报告
            logger.info('步骤文案拉取失败（降级内置表）: %s', exc.__class__.__name__)
            data = None
        if isinstance(data, dict) and _valid_labels(data.get('labels')):
            labels = dict(data['labels'])
            _write_cache(cache_path, data.get('version'), labels)
            return labels
    return dict(ACTION_LABELS)


def reset_cache_for_tests():
    """预留：本模块无进程级状态，测试如需隔离请用临时 cache_path。"""
    return None
