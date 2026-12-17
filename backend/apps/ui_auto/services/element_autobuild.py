"""录制自动建库服务（US-ELEM-01）：步骤落库后精确匹配元素库，命中绑定 / 未命中新建并绑定。

口径（BR-1 / R-1 拍板）：仅 (method, value) 严格相等才复用（与 ElementMatcher.exact_match
同口径），不做 locators 全链比较、不做模糊合并——候选取舍属 US-ELEM-02 的人工合并范畴。
失败隔离：任何异常只记日志并返回 None，自动建库失败不得阻塞步骤落库。
"""
import logging
import re

from django.db import IntegrityError, transaction

from apps.ui_auto.models import Element, RecordStep
from apps.ui_auto.services.element_matcher import MATCHABLE_ACTIONS, ElementMatcher

logger = logging.getLogger(__name__)

# 页面标题清洗：空白坍缩 + 截断（超长标题不进名称，避免撑爆 Element.name）
MAX_TITLE_LENGTH = 80
# 同名后缀探测上限（-2 ... -51），超出后回退带步骤 id 的候选名
NAME_SUFFIX_LIMIT = 50
# 并发撞约束后的创建重试次数（撞定位=转绑定，撞名=换后缀）
CREATE_RETRIES = 3
# tag_html 列宽（快照对齐列宽，PG 下超长会整条插入失败）
_TAG_HTML_MAX_LENGTH = Element._meta.get_field('tag_html').max_length
# 元素角色映射（R-2 倾向：tag_html 标签类型为主，可见文本仅作命名片段不作角色来源）
ROLE_BY_TAG = {
    'button': '按钮',
    'a': '链接',
    'input': '输入框',
    'textarea': '文本域',
    'select': '下拉框',
    'img': '图片',
    'li': '列表项',
}
FALLBACK_ROLE = '元素'
_TAG_PATTERN = re.compile(r'<\s*([a-zA-Z][\w:-]*)')
_WHITESPACE_PATTERN = re.compile(r'\s+')


def _clean_page_title(page_title) -> str:
    """页面标题清洗：空白坍缩、strip、截断 80 字符（非字符串按缺失处理）。"""
    if not isinstance(page_title, str):
        return ''
    return _WHITESPACE_PATTERN.sub(' ', page_title).strip()[:MAX_TITLE_LENGTH].strip()


def _element_role(tag_html: str) -> str:
    """按 tag_html 首个标签名映射元素角色；无标签用标签名本身，解析不出用「元素」。"""
    match = _TAG_PATTERN.search(tag_html or '')
    if not match:
        return FALLBACK_ROLE
    tag = match.group(1).lower()
    return ROLE_BY_TAG.get(tag, tag)


def _base_name(step: RecordStep, page_title: str) -> str:
    """自动命名：页面标题-元素角色；标题缺失降级「未命名元素-{步骤序号}」。"""
    if not page_title:
        return f'未命名元素-{step.id}'
    return f'{page_title}-{_element_role(step.tag_html)}'


def _unique_name(project_id: int, base_name: str, step_id: int) -> str:
    """项目内名称去重：同名追加 -2/-3…（最多 NAME_SUFFIX_LIMIT 次）。"""
    if not Element.objects.filter(project_id=project_id, name=base_name).exists():
        return base_name
    for suffix in range(2, NAME_SUFFIX_LIMIT + 2):
        candidate = f'{base_name}-{suffix}'
        if not Element.objects.filter(project_id=project_id, name=candidate).exists():
            return candidate
    # 极端撞名（同标题同角色 50+ 个元素）：带步骤 id 兜底，仍撞则由调用方重试
    return f'{base_name}-{step_id}'


def _step_locator(step: RecordStep):
    """取步骤定位：主定位优先，为空时回退 locators 首候选（录制链路失效候选兜底）。"""
    method = step.method or ''
    value = step.value or ''
    if method and value:
        return method, value
    first = (step.locators or [None])[0]
    if isinstance(first, dict):
        method = first.get('method') or ''
        value = first.get('value') or ''
    return method, value


def _create_element(step: RecordStep, project_id: int, method: str, value: str,
                    page_title: str):
    """新建自动元素（source=record / auto_created=True）并返回；并发撞约束时转绑定或换名重试。"""
    base_name = _base_name(step, page_title)
    defaults = {
        'page': page_title or 'recorded',
        # tag_html 是快照非语义字段：录制端按 500 字符截断后还带省略号，落库前对齐列宽
        # （PostgreSQL 严格校验 varchar 长度，超长会让该步建库永久失败）
        'tag_html': (step.tag_html or '')[:_TAG_HTML_MAX_LENGTH],
        'elem_index': step.elem_index or 0,
        # US-REPAIR-01：备用定位候选随步骤沉淀（新元素取步骤快照，已存在元素不覆盖）
        'locators': step.locators or [],
        'source': 'record',
        'auto_created': True,
        'created_by': step.session.created_by,
    }
    frame_chain = (step.extra or {}).get('frame_chain')
    if frame_chain:
        defaults['extra'] = {'frame_chain': frame_chain}

    for attempt in range(1, CREATE_RETRIES + 1):
        name = _unique_name(project_id, base_name, step.id)
        try:
            # savepoint：撞唯一约束只回滚本次插入，不污染步骤落库的既有事务
            with transaction.atomic():
                return Element.objects.create(
                    project_id=project_id, name=name, method=method, value=value, **defaults)
        except IntegrityError as e:
            # 并发竞态：另一进程已建同定位元素 → 转绑定；仅撞名 → 换后缀重试
            element = ElementMatcher.exact_match(project_id, method, value)
            if element is not None:
                return element
            logger.warning(
                f'自动建库创建元素失败（第 {attempt} 次，name={name}）: {e}')
    logger.warning(f'步骤 {step.id} 自动建库重试 {CREATE_RETRIES} 次仍失败，保留未绑定')
    return None


def auto_bind_record_step(step: RecordStep, page_title: str = ''):
    """步骤落库后自动建库并绑定元素（US-ELEM-01 A-1）。

    仅处理 element 空位、动作可匹配、有定位的步骤；已有绑定（手工确认或先前匹配）不覆盖。
    返回绑定的 Element；跳过或异常返回 None（不阻塞步骤落库）。
    """
    try:
        if step.element_id is not None:
            return None
        if step.action not in MATCHABLE_ACTIONS:
            return None

        method, value = _step_locator(step)
        if not method or not value:
            return None

        project_id = step.session.project_id
        element = ElementMatcher.exact_match(project_id, method, value)
        if element is None:
            element = _create_element(step, project_id, method, value,
                                      _clean_page_title(page_title))
        if element is None:
            return None

        # 仅填空位：与 BR-6/BR-7「不覆盖手工确认」同口径，条件更新消除并发覆盖窗口
        updated = RecordStep.objects.filter(
            id=step.id, element__isnull=True).update(element=element)
        if updated:
            step.element_id = element.id
        logger.info(
            f'步骤 {step.id} 自动建库完成: element={element.id} ({element.name}) '
            f'locator={method}:{value}')
        return element
    except Exception as e:
        logger.warning(f'步骤 {step.id} 自动建库失败（不阻塞步骤落库）: {e}')
        return None
