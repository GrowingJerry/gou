"""提示词构建器：录制步骤 + 项目元素库样例 + 平台契约 + few-shot → 完整提示词。

设计原则（说明书 8.1 红线）：
- 不让 AI 凭空生成：以真实录制步骤为上下文
- 强约束输出：只输出 Python 代码，禁 Selenium / webdriver
- 元素库优先：命中元素库的步骤用 tool_get_object 写法

输出格式：单段 prompt（System + User 合并为一段，兼容各 Provider）。
"""
import json
import logging

from apps.core.models import Project
from apps.core.ai_service.models import AIGenerationTask

logger = logging.getLogger(__name__)

# 元素库采样上限（避免提示词过长）
MAX_ELEMENT_SAMPLES = 30

# ============ 平台契约（固定文本） ============

PLATFORM_CONTRACT = """你是 UITestPlatform 的 AI 脚本生成助手。请根据录制步骤生成 Playwright 脚本。

【平台脚本契约】
- 脚本必须定义函数 `def run(page, client=None, run_id=None, case_id=None):`
- `page` 是 Playwright Page 对象
- `client` 是 PlatformClient 对象（可为 None，非平台模式时为 None）
- 返回值：返回 True 或 dict 视为通过；抛异常或返回 False 视为失败

【可用的定位方式】
1. 元素库调用（优先）：
   from tools import find_element, tool_get_object
   find_element(page, tool_get_object(client, <元素ID>)).click()
   其中 <元素ID> 是整数
2. 内联定位符（元素未入库时，同样经 find_element 使动作记录/逐步截图生效）：
   find_element(page, {'method': 'css selector', 'value': '<css选择器>', 'elem_index': 0}).click()
   find_element(page, {'method': 'xpath', 'value': '<xpath表达式>', 'elem_index': 0}).click()
   find_element(page, {'method': 'css selector', 'value': '<css选择器>', 'elem_index': 0}).fill("输入值")

【断言方式】
- 文本断言（包含语义）：assert_text(page, <定位>, "期望文本")
- 可见断言：assert_visible(page, <定位>)
- 计数断言：assert_count(page, <定位>, 数量)
- <定位> 与动作步同形：元素库 tool_get_object(client, <元素ID>) 或
  内联 {'method': 'css selector', 'value': '...', 'elem_index': 0}
- 断言失败自动截图入报告；不要 try/except 包裹断言

【重试折叠指引】
- 若录制步骤中同一元素被多次填充、同一按钮被重复点击（典型的"输错密码重试"场景），
  属于冗余重试：只保留最后一次 fill 和最后一次 click，生成最简等价脚本

【禁止使用】
- 严禁使用 selenium、webdriver、driver
- 严禁 import os、subprocess、sys、eval、exec
- 严禁文件读写操作
- 严禁使用裸 assert 做页面断言（断言一律走 assert_text/assert_visible/assert_count 函数）

【输出格式】
只输出 Python 代码，不要解释、不要 markdown 围栏、不要 ```python 标记。
第一行必须直接是 `import` 语句或 `def run(...)`。
"""

# ============ few-shot 正例 ============

FEW_SHOT_EXAMPLE = """【示例】

输入（录制步骤 JSON）：
[
  {"seq": 1, "action": "open", "value": "https://example.com/login"},
  {"seq": 2, "action": "input", "value": "#username", "input_value": "testuser", "element_id": 5},
  {"seq": 3, "action": "input", "value": "#password", "input_value": "Test@123"},
  {"seq": 4, "action": "click", "value": "#login-btn", "element_id": 6},
  {"seq": 5, "action": "assert_text", "value": "#welcome", "input_value": "欢迎回来"}
]

输出（脚本）：
from tools import find_element, tool_get_object, assert_text


def run(page, client=None, run_id=None, case_id=None):
    page.goto("https://example.com/login")
    find_element(page, tool_get_object(client, 5)).fill("testuser")
    find_element(page, {'method': 'css selector', 'value': '#password', 'elem_index': 0}).fill("Test@123")
    find_element(page, tool_get_object(client, 6)).click()
    assert_text(page, {'method': 'css selector', 'value': '#welcome', 'elem_index': 0}, "欢迎回来")
    return True
"""


# ============ 提示词构建 ============

def build_prompt(task: AIGenerationTask) -> str:
    """构建完整提示词（单段字符串，System + User 合并）。按 task_type 分支。"""
    if task.task_type == 'intent_to_steps':
        return _build_steps_prompt(task)

    # 预合并公共服务（US-PIPELINE-01 下沉；core→ui_auto 红线同款函数内 import 先例）
    from apps.ui_auto.services.step_normalize import normalize_steps

    project = task.project
    payload = task.input_payload or {}
    steps = payload.get('steps', [])

    if not steps:
        raise ValueError('input_payload.steps 为空，无法构建提示词')

    steps = normalize_steps(steps)
    element_samples = _sample_elements(project, steps)

    parts = [
        PLATFORM_CONTRACT,
        '',
        FEW_SHOT_EXAMPLE,
        '',
        '【项目元素库样例】',
        _format_element_samples(element_samples),
        '',
        '【当前任务】',
        '请根据以下录制步骤生成脚本：',
        '',
        '录制步骤 JSON：',
        json.dumps(steps, ensure_ascii=False, indent=2),
        '',
        '请输出符合契约的 Python 脚本（只输出代码，不要围栏，不要解释）：',
    ]

    prompt = '\n'.join(parts)
    logger.info(
        f'提示词已构建: task_id={task.id}, steps={len(steps)}, '
        f'element_samples={len(element_samples)}, prompt_len={len(prompt)}'
    )
    return prompt


# ============ 意图 → 步骤契约（US-AI-01） ============

STEPS_CONTRACT = """你是 UITestPlatform 的 AI 测试步骤生成助手。请把用户的自然语言测试意图转成步骤序列 JSON。

【动作白名单】（仅可使用以下动作，超出不要编造）
- open：打开 URL，value=完整 http(s) URL
- click：点击，value=页面可见文本优先（按钮/链接文字）
- input：输入，value=输入框 placeholder 或 label 文本，input_value=输入内容
- key_press：按键，value=Enter/Tab/Escape 等
- assert_text：文本断言，value=页面可见文本，input_value=期望包含文本
- assert_visible：可见断言，value=页面可见文本
- assert_count：计数断言，value=页面可见文本，input_value=数量数字
- wait：固定等待（与 sleep 同义，value 或 input_value 写秒数数字）
- sleep：固定等待，input_value=秒数

【定位引导】
- value 一律写页面可见文本，不要编造 css selector / xpath
- open 的 value 必须是完整 http(s) URL；若意图没给 URL，使用任务附带的起始环境地址

【步骤要求】
- 每步带 target_desc（目标中文描述，简述本步操作对象）
- 敏感值（密码等）input_value 写 "***"，并在 notes 提示用户回填

【输出格式】
只输出 JSON：{"steps": [...], "confidence": 0.0~1.0, "notes": "..."}
不要 markdown 围栏，不要解释。意图模糊或信息不足时 confidence 给低分，并在 notes 说明原因。
"""

STEPS_FEW_SHOT_EXAMPLE = """【示例】

起始环境地址：https://example.com/login

输入（用户测试意图）：
打开登录页，用账号 demo 密码 Test@123 登录，成功后应看到"欢迎回来"

输出（JSON）：
{"steps": [
  {"seq": 1, "action": "open", "value": "https://example.com/login", "target_desc": "登录页"},
  {"seq": 2, "action": "input", "value": "用户名", "input_value": "demo", "target_desc": "用户名输入框"},
  {"seq": 3, "action": "input", "value": "密码", "input_value": "***", "target_desc": "密码输入框"},
  {"seq": 4, "action": "click", "value": "登录", "target_desc": "登录按钮"},
  {"seq": 5, "action": "assert_text", "value": "欢迎回来", "input_value": "欢迎回来", "target_desc": "欢迎文案"}
], "confidence": 0.85, "notes": "密码为敏感值已脱敏为 ***，执行前请回填真实密码"}
"""


def _build_steps_prompt(task: AIGenerationTask) -> str:
    """意图 → 步骤提示词：意图原文 + 起始环境地址 + 元素库样例 + 契约 + few-shot。"""
    project = task.project
    payload = task.input_payload or {}
    intent = (payload.get('intent') or '').strip()
    if not intent:
        raise ValueError('input_payload.intent 为空，无法构建提示词')

    host = (payload.get('host') or '').strip()
    if not host:
        envs = project.environments or []
        host = envs[0] if envs else ''

    element_samples = _sample_elements(project, [])

    parts = [
        STEPS_CONTRACT,
        '',
        STEPS_FEW_SHOT_EXAMPLE,
        '',
        '【项目元素库样例】',
        _format_element_samples(element_samples),
        '',
        '【当前任务】',
        f'起始环境地址：{host}' if host else '起始环境地址：（未提供；若意图也未含 URL，请降低 confidence 并在 notes 说明）',
        '',
        '用户测试意图：',
        intent,
        '',
        '请输出符合契约的 JSON（只输出 JSON，不要围栏，不要解释）：',
    ]

    prompt = '\n'.join(parts)
    logger.info(
        f'意图提示词已构建: task_id={task.id}, intent_len={len(intent)}, '
        f'element_samples={len(element_samples)}, prompt_len={len(prompt)}'
    )
    return prompt


def _sample_elements(project: Project, steps: list) -> list:
    """从项目元素库采样：步骤引用元素优先，同页面补充，上限 MAX_ELEMENT_SAMPLES。"""
    from apps.ui_auto.models import Element

    referenced_ids = set()
    for step in steps:
        eid = step.get('element_id')
        if eid:
            referenced_ids.add(eid)

    sampled = []
    seen_ids = set()

    if referenced_ids:
        for el in Element.objects.filter(project=project, id__in=referenced_ids):
            sampled.append(el)
            seen_ids.add(el.id)

    remaining = MAX_ELEMENT_SAMPLES - len(sampled)
    if remaining > 0:
        pages = _infer_pages(steps)
        qs = Element.objects.filter(project=project).exclude(id__in=seen_ids)
        if pages:
            qs = qs.filter(page__in=pages)
        for el in qs[:remaining]:
            sampled.append(el)

    return sampled


def _infer_pages(steps: list) -> list:
    """从步骤 value 推断页面关键词分组；无法推断返回空列表（不过滤）。"""
    pages = set()
    for step in steps:
        value = (step.get('value') or '').lower()
        for keyword in ('login', 'register', 'order', 'product', 'home', 'profile'):
            if keyword in value:
                pages.add(keyword)
    return list(pages)


def _format_element_samples(elements: list) -> str:
    """格式化元素库样例为人类可读 + 机器可解析的文本。"""
    if not elements:
        return '（本项目元素库为空；如需使用元素库，请先将元素录入元素库）'

    lines = []
    for el in elements:
        lines.append(
            f'- ID={el.id} | name={el.name} | page={el.page} | '
            f'method={el.method} | value={el.value}'
        )
    return '\n'.join(lines)
