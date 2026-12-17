"""敏感值占位符服务（US-SECRET-01）。

核心契约（BR-2/BR-6 安全红线）：
- 脚本文件只写占位符 `{{SECRET:<键名>}}`，真实值存 `TestCase.secrets` JSON 字段
- 值永不出 Web API（序列化仅键名）；唯一出口=客户端 Token 通道下发执行器
- 本模块是保存期的**权威替换点**：无论前端如何编辑脚本，落盘前明文必须消失
"""
import re

# 生成端对敏感行的现状标记（script_generator._render_step 输出）——替换的锚点
SENSITIVE_TODO_MARK = '请手工填入真实密码'

# 占位符形态 {{SECRET:<键名>}}（键名不含花括号/冒号，见 sanitize_secret_key）
SECRET_PLACEHOLDER_RE = re.compile(r'\{\{SECRET:(?P<key>[^{}]+)\}\}')

# fill/healed_fill 调用中第一个字符串参数的值（单/双引号通用；与存量清理命令同族）
_FILL_RE = re.compile(r"(?:healed_)?fill\([^)]*?(['\"])(?P<val>[^'\"]*)\1")

# 键名合法字符集（R-3 拍板：中文/字母/数字/下划线/横线/空格，禁冒号花括号）
_KEY_ILLEGAL_RE = re.compile(r'[:{}\r\n\t]')

MAX_SECRET_KEYS = 50
MAX_SECRET_VALUE_LEN = 1000


def sanitize_secret_key(name) -> str:
    """键名净化：去空白与非法字符；非法/空键返回空串（调用方丢弃）。"""
    cleaned = _KEY_ILLEGAL_RE.sub('', str(name or '')).strip()
    return cleaned[:50]


def sanitize_secrets(raw) -> dict:
    """请求体 secrets 归一化：仅收 dict；键净化、值去空白；空值/非法键丢弃；限量限长。"""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, v in raw.items():
        key = sanitize_secret_key(k)
        value = str(v if v is not None else '').strip()
        if not key or not value:
            continue
        out[key] = value[:MAX_SECRET_VALUE_LEN]
        if len(out) >= MAX_SECRET_KEYS:
            break
    return out


def apply_secret_placeholders(script_text: str, secrets: dict) -> str:
    """保存期权威替换：敏感行写占位符 + 明文值兜底清除。

    - secrets 非空：含敏感 TODO 标记的 fill 行值 → `{{SECRET:<首个键名>}}`；
      且每个 secret 值在全文的出现 → 一并替换（防用户手填进未标记行，BR-2 不落明文）
    - secrets 为空：原样返回（AC-1 未填密码保持 `***`+TODO 现状形态）
    """
    if not secrets:
        return script_text

    lines = script_text.splitlines(keepends=True)
    default_key = next(iter(secrets))
    placeholder = '{{SECRET:%s}}' % default_key
    for i, line in enumerate(lines):
        if SENSITIVE_TODO_MARK not in line or 'fill(' not in line:
            continue
        m = _FILL_RE.search(line)
        if not m:
            continue
        lines[i] = line[:m.start('val')] + placeholder + line[m.end('val'):]
    text = ''.join(lines)

    # 值兜底：真实值出现在脚本任意位置（手填进未标记行/注释）→ 替换为对应占位符
    for key, value in secrets.items():
        if value:
            text = text.replace(value, '{{SECRET:%s}}' % key)
    return text
