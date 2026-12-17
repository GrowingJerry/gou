"""生成脚本的 AST 校验器。

校验维度：
1. 语法：ast.parse() 通过
2. 顶层必须有 def run(...) 定义
3. run 函数参数兼容 run(page, client=None, run_id=None, case_id=None)
4. import 白名单（禁 selenium、webdriver、os、subprocess、sys 等）
5. 危险调用黑名单（eval、exec、__import__、compile、open 等）
6. 裸 assert 断言黑名单（页面断言一律走 assert_text/assert_visible/assert_count）

设计原则：宁可拒绝，不可放行——防止 LLM 幻觉生成危险代码。
"""
import ast
import json
import logging
from typing import Optional

logger = logging.getLogger(__name__)

# ============ 白名单 / 黑名单 ============

# 允许的 import 模块白名单（前缀匹配）
ALLOWED_IMPORT_MODULES = {
    'tools',                # 平台契约（client_runtime 运行时 sys.path[0]=public/）
    'public.tools',         # 平台契约（包模式兼容）
    'public',               # 平台兼容层
    'time',                 # 常用工具
    're',
    'json',
    'datetime',
    'typing',
    'math',
    'random',
}

# 明确禁止的 import（前缀匹配；黑名单优先于白名单）
FORBIDDEN_IMPORT_MODULES = {
    'selenium', 'webdriver',
    'os', 'subprocess', 'sys', 'shutil',
    'socket', 'urllib', 'requests',
    'importlib', 'builtins', '__builtin__',
    'pathlib', 'tempfile',
    'pickle', 'shelve', 'marshal',
}

# 明确禁止的调用名（函数或属性）
FORBIDDEN_CALLS = {
    'eval', 'exec', 'compile',
    '__import__', 'open',
    'execfile', 'input',
    'globals', 'locals', 'vars',
    'getattr', 'setattr', 'delattr',
    'breakpoint',
}

# 明确禁止的属性访问（如 os.system）
FORBIDDEN_ATTRS = {
    'system', 'popen', 'spawn', 'exec',
    'remove', 'unlink', 'rmdir', 'removedirs',
}


# ============ 校验异常 ============

class ScriptValidationError(Exception):
    """脚本校验失败。"""


# ============ 校验入口 ============

def validate_script(script: str) -> None:
    """校验生成的脚本。通过返回 None；失败抛 ScriptValidationError（含明确原因）。"""
    if not script or not script.strip():
        raise ScriptValidationError('脚本内容为空')

    # 1. 语法校验
    try:
        tree = ast.parse(script)
    except SyntaxError as e:
        raise ScriptValidationError(f'语法错误（第 {e.lineno} 行）：{e.msg}')

    # 2. 检查 run 函数定义
    run_func = _find_run_function(tree)
    if run_func is None:
        raise ScriptValidationError('缺少 def run(...) 函数定义')

    # 3. 检查 run 函数参数兼容性
    _validate_run_signature(run_func)

    # 4. 遍历 AST，检查 import 和调用
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            _check_import_names(node.names)
        elif isinstance(node, ast.ImportFrom):
            _check_import_from(node)
        elif isinstance(node, ast.Call):
            _check_call(node)
        elif isinstance(node, ast.Attribute):
            _check_attribute(node)
        elif isinstance(node, ast.Assert):
            _check_assert(node)

    logger.debug(f'脚本校验通过（{len(script)} 字符）')


def _find_run_function(tree: ast.Module) -> Optional[ast.FunctionDef]:
    """查找顶层 def run 函数。"""
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == 'run':
            return node
    return None


def _validate_run_signature(func: ast.FunctionDef) -> None:
    """校验 run 函数参数：最多 1 个必填参数（page），其余需有默认值；拒绝 *args。"""
    args = func.args
    pos_args = args.args  # 位置参数（含带默认值的）
    num_required = len(pos_args) - len(args.defaults)

    if num_required > 1:
        raise ScriptValidationError(
            f'run 函数必填参数过多（{num_required} 个），'
            '期望最多 1 个必填参数（page）'
        )
    if args.vararg:
        raise ScriptValidationError('run 函数不接受 *args')


def _check_import_names(names: list) -> None:
    """检查 import xxx 形式。"""
    for alias in names:
        module = alias.name.split('.')[0]
        if _is_forbidden_module(module):
            raise ScriptValidationError(f'禁止 import 模块：{alias.name}')
        if not _is_allowed_module(alias.name):
            raise ScriptValidationError(f'import 模块不在白名单：{alias.name}')


def _check_import_from(node: ast.ImportFrom) -> None:
    """检查 from xxx import yyy 形式。"""
    module = (node.module or '').split('.')[0]
    if _is_forbidden_module(module):
        raise ScriptValidationError(f'禁止 from {node.module} import')
    if not _is_allowed_module(node.module or ''):
        raise ScriptValidationError(f'from 模块不在白名单：{node.module}')


def _check_call(node: ast.Call) -> None:
    """检查函数调用：禁止 eval/exec/open 等。"""
    func = node.func
    if isinstance(func, ast.Name):
        if func.id in FORBIDDEN_CALLS:
            raise ScriptValidationError(f'禁止调用：{func.id}()')
    elif isinstance(func, ast.Attribute):
        if func.attr in FORBIDDEN_ATTRS:
            raise ScriptValidationError(f'禁止调用属性：.{func.attr}()')


def _check_attribute(node: ast.Attribute) -> None:
    """检查属性访问：禁止 os.system 等。"""
    if node.attr in FORBIDDEN_ATTRS:
        raise ScriptValidationError(f'禁止访问属性：.{node.attr}')


def _check_assert(node: ast.Assert) -> None:
    """禁止裸 assert 语句（页面断言一律走 assert_text/assert_visible/assert_count）。

    保守边界：只拦 assert 语句本身；assert_text(...) 等函数调用是 ast.Call，
    不会落到此分支。
    """
    raise ScriptValidationError(
        f'禁止使用裸 assert 做断言（第 {node.lineno} 行），'
        '请使用 assert_text/assert_visible/assert_count'
    )


def _is_forbidden_module(module: str) -> bool:
    """判断模块是否在禁止列表（前缀匹配）。"""
    if not module:
        return False
    for forbidden in FORBIDDEN_IMPORT_MODULES:
        if module == forbidden or module.startswith(forbidden + '.'):
            return True
    return False


def _is_allowed_module(module: str) -> bool:
    """判断模块是否在白名单（前缀匹配）。"""
    if not module:
        return False
    for allowed in ALLOWED_IMPORT_MODULES:
        if module == allowed or module.startswith(allowed + '.'):
            return True
    return False


# ============ 意图 → 步骤 JSON 校验（US-AI-01） ============

# 步骤动作白名单（与 prompt_builder.STEPS_CONTRACT 一致）
STEPS_ACTION_WHITELIST = {
    'open', 'click', 'input', 'key_press',
    'assert_text', 'assert_visible', 'assert_count',
    'wait', 'sleep',
}

# 各动作必填字段
_STEP_REQUIRES_VALUE = {
    'open', 'click', 'key_press',
    'assert_text', 'assert_visible', 'assert_count',
}
# wait/sleep 均为固定秒数等待（契约已对齐管线）：秒数在 value 或 input_value 均可
_STEP_REQUIRES_INPUT_VALUE = {'input', 'assert_text', 'assert_count', 'sleep'}

_STEP_TEXT_MAX = 500   # value / input_value
_STEP_DESC_MAX = 100   # target_desc


def validate_steps_json(output: str) -> dict:
    """校验意图→步骤输出。通过返回 {steps, confidence, notes, warnings}；失败抛 ScriptValidationError。

    单步不合规不整体拒绝：丢弃该步并追加 warnings；全部丢弃后才报错。
    """
    from apps.core.ai_service.output_cleaner import strip_code_fence

    cleaned = strip_code_fence(output or '')
    try:
        data = json.loads(cleaned)
    except (json.JSONDecodeError, TypeError):
        # 兜底提取（审核加固）：模型在 JSON 前后带废话/解释时，按首 `{` 末 `}` 截取重试
        first, last = cleaned.find('{'), cleaned.rfind('}')
        if first != -1 and last > first:
            try:
                data = json.loads(cleaned[first:last + 1])
                logger.info('JSON 首尾括号兜底提取成功')
            except (json.JSONDecodeError, TypeError):
                raise ScriptValidationError('输出不是合法 JSON')
        else:
            raise ScriptValidationError('输出不是合法 JSON')

    if not isinstance(data, dict):
        raise ScriptValidationError('输出必须是 JSON 对象')

    raw_steps = data.get('steps')
    if not isinstance(raw_steps, list):
        raise ScriptValidationError('输出缺少 steps 数组')

    warnings = []
    model_warnings = data.get('warnings')
    if isinstance(model_warnings, list):
        warnings.extend(str(w)[:200] for w in model_warnings)

    steps = []
    for idx, raw in enumerate(raw_steps, start=1):
        if not isinstance(raw, dict):
            warnings.append(f'步骤 {idx} 格式错误，已跳过')
            continue
        action = raw.get('action')
        if action not in STEPS_ACTION_WHITELIST:
            warnings.append(f'步骤 {idx} 动作 {action} 暂不支持，已跳过')
            continue

        step = dict(raw)
        step['seq'] = idx
        for field in ('value', 'input_value', 'target_desc'):
            v = step.get(field)
            if v is None:
                continue
            v = str(v)
            limit = _STEP_DESC_MAX if field == 'target_desc' else _STEP_TEXT_MAX
            if len(v) > limit:
                v = v[:limit]
            step[field] = v

        if action in _STEP_REQUIRES_VALUE and not (step.get('value') or '').strip():
            warnings.append(f'步骤 {idx} 动作 {action} 缺少 value，已跳过')
            continue
        if action in _STEP_REQUIRES_INPUT_VALUE and not str(step.get('input_value') or '').strip():
            warnings.append(f'步骤 {idx} 动作 {action} 缺少 input_value，已跳过')
            continue
        # wait/sleep 为固定秒数等待（契约对齐管线）：秒数非正数 → 丢弃
        if action in ('wait', 'sleep'):
            secs = str(step.get('input_value') or step.get('value') or '').strip()
            try:
                if float(secs) <= 0:
                    raise ValueError
            except ValueError:
                warnings.append(f'步骤 {idx} 动作 {action} 秒数无效，已跳过')
                continue
        steps.append(step)

    if not steps:
        raise ScriptValidationError('无有效步骤')

    confidence = data.get('confidence', 0.5)
    try:
        confidence = float(confidence)
    except (TypeError, ValueError):
        confidence = 0.5
    confidence = max(0.0, min(1.0, confidence))

    notes = data.get('notes') or ''
    if not isinstance(notes, str):
        notes = str(notes)

    return {
        'steps': steps,
        'confidence': confidence,
        'notes': notes,
        'warnings': warnings,
    }
