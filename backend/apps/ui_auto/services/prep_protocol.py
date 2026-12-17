"""前置 WS 上行协议契约与错误脱敏（WP3）。

**职责边界**：本模块只做「纯协议」判定——字段白名单、类型、方向和错误文本脱敏；
身份、归属与 attempt 阶段判定由 ``agent_service`` 基于 ``prep_state`` 完成（DB 是
唯一事实源）。这里不读写数据库、不发通道，便于逐字段单测。

**红线**（设计 7.3）：拒绝文本与失败错误一律脱敏——不含 URL 查询串、secrets、
storage state、Token、``input_value``、``tag_html``、原始堆栈或页面 HTML；未知字段
不得被静默忽略，避免协议演进差异悄悄改变语义。
"""
from __future__ import annotations

import re

# 前置上行消息类型（与 APPENDIX A 一致；下行不在此表）
PREP_MESSAGE_TYPES = ('prep_started', 'prep_progress', 'prep_result', 'prep_ack')

# 每类消息的字段白名单：(必填, 可选)。公共 session_id 必填，未知字段一律拒绝。
PREP_MESSAGE_FIELDS = {
    'prep_started': (('session_id', 'attempt_id', 'plan_fingerprint'),
                     ('request_seq',)),
    'prep_progress': (('session_id', 'attempt_id', 'progress_seq'),
                      ('current_index', 'current_case_id', 'completed')),
    'prep_result': (('session_id', 'attempt_id', 'plan_fingerprint', 'ok'),
                    ('request_seq', 'error', 'chain_vars')),
    'prep_ack': (('session_id', 'attempt_id', 'cleanup_state'), ('request_seq',)),
}

# session_state.preparation 只允许这五个非敏感键（不含秘密/计划/变量）
PREPARATION_KEYS = ('attempt_id', 'plan_fingerprint', 'phase', 'progress_seq',
                    'result_pending')

CLEANUP_STATES = ('cleaned', 'lost')

# 错误分类白名单（设计 7.3）；未知分类按 protocol 收敛，不回显原值
ERROR_CATEGORIES = ('navigation', 'locator', 'assertion', 'timeout', 'browser_lost',
                    'protocol', 'permission', 'sensitive_data', 'cancelled')

ERROR_MESSAGE_MAX = 300
ERROR_CODE_MAX = 64
ERROR_SCREENSHOT_MAX = 500

_ATTEMPT_ID_RE = re.compile(r'^[A-Za-z0-9_-]{8,64}$')
_FINGERPRINT_RE = re.compile(r'^[0-9a-f]{64}$')
_CODE_RE = re.compile(r'^[A-Za-z0-9_.-]{1,%d}$' % ERROR_CODE_MAX)
# URL 查询串/片段：先剪绝对地址尾部，再剪任意 token 上的 ?k=v / #k=v 形态
_URL_TAIL_RE = re.compile(r'(?i)((?:https?|wss?)://[^\s?#]+)[?#][^\s]*')
_QUERY_PAIR_RE = re.compile(r'(?i)([^\s?#]+)[?#][^\s?#=]+=[^\s]*')
_HTML_TAG_RE = re.compile(r'<[^>]{0,4096}>')
_CREDENTIAL_RE = re.compile(
    r'(?i)\b(bearer|basic|token|password|passwd|secret|pwd|sessionid|cookie)'
    r'\s*[:=]?\s*[^\s,;，；]{3,}')
_DATA_URL_RE = re.compile(r'(?i)^\s*data:')
_CONTROL_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_WS_RE = re.compile(r'\s+')

DEFAULT_ERROR_MESSAGE = '前置执行失败'


class PrepProtocolRejected(Exception):
    """上行消息被拒（脱敏）：只暴露 code/category/message，不回显载荷。"""

    def __init__(self, code: str, message: str, category: str = 'protocol'):
        super().__init__(message)
        self.code = str(code)
        self.category = category if category in ERROR_CATEGORIES else 'protocol'
        self.message = message

    def as_payload(self, *, session_id=None, attempt_id=None) -> dict:
        payload = {'code': self.code, 'category': self.category,
                   'message': self.message}
        if isinstance(session_id, int) and not isinstance(session_id, bool):
            payload['session_id'] = session_id
        if isinstance(attempt_id, str) and _ATTEMPT_ID_RE.match(attempt_id):
            payload['attempt_id'] = attempt_id
        return payload


def unknown_message_error() -> PrepProtocolRejected:
    """未识别上行类型的统一拒绝（不带原始类型文本，避免回显任意载荷）。"""
    return PrepProtocolRejected(
        'unsupported_message_type', '服务端不支持该上行消息类型', 'protocol')


# ---------------- 字段校验 ----------------

def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def check_message(message_type: str, payload) -> dict:
    """白名单校验 + 必填校验；不合法抛 ``PrepProtocolRejected``。"""
    if message_type not in PREP_MESSAGE_FIELDS:
        raise unknown_message_error()
    if not isinstance(payload, dict):
        raise PrepProtocolRejected('invalid_payload', '消息载荷必须是对象', 'protocol')
    required, optional = PREP_MESSAGE_FIELDS[message_type]
    unknown = sorted(set(payload) - set(required) - set(optional))
    if unknown:
        raise PrepProtocolRejected(
            'invalid_payload',
            f'{message_type} 含未知字段（已拒绝，不静默忽略）', 'protocol')
    missing = [key for key in required if key not in payload]
    if missing:
        raise PrepProtocolRejected(
            'invalid_payload', f'{message_type} 缺少必填字段', 'protocol')
    return payload


def attempt_id_of(payload) -> str:
    value = payload.get('attempt_id') if isinstance(payload, dict) else None
    if not isinstance(value, str) or not _ATTEMPT_ID_RE.match(value):
        raise PrepProtocolRejected('invalid_payload', 'attempt_id 不合法', 'protocol')
    return value


def plan_fingerprint_of(payload) -> str:
    value = payload.get('plan_fingerprint') if isinstance(payload, dict) else None
    if not isinstance(value, str) or not _FINGERPRINT_RE.match(value):
        raise PrepProtocolRejected('invalid_payload', 'plan_fingerprint 不合法', 'protocol')
    return value


def session_id_of(payload):
    value = payload.get('session_id') if isinstance(payload, dict) else None
    if not _is_int(value) or value <= 0:
        return None
    return value


def request_seq_of(payload):
    value = payload.get('request_seq') if isinstance(payload, dict) else None
    if value is None:
        return None
    if not _is_int(value) or value <= 0:
        raise PrepProtocolRejected('invalid_payload', 'request_seq 不合法', 'protocol')
    return value


def ok_of(payload) -> bool:
    value = payload.get('ok') if isinstance(payload, dict) else None
    if not isinstance(value, bool):
        raise PrepProtocolRejected('invalid_payload', 'ok 必须是布尔值', 'protocol')
    return value


def progress_of(payload) -> dict:
    """prep_progress 非敏感进度字段（序号从 1 起；类型不合法直接拒绝，不做宽松转换）。"""
    seq = payload.get('progress_seq')
    if not _is_int(seq) or seq < 1:
        raise PrepProtocolRejected('invalid_payload', 'progress_seq 必须是正整数', 'protocol')
    fields = {'progress_seq': seq}
    if 'current_index' in payload:
        index = payload.get('current_index')
        if not _is_int(index) or index < 0:
            raise PrepProtocolRejected('invalid_payload', 'current_index 不合法', 'protocol')
        fields['current_index'] = index
    if 'current_case_id' in payload:
        case_id = payload.get('current_case_id')
        if case_id is not None and not _is_int(case_id):
            raise PrepProtocolRejected('invalid_payload', 'current_case_id 不合法', 'protocol')
        fields['current_case_id'] = case_id
    if 'completed' in payload:
        completed = payload.get('completed')
        if not isinstance(completed, list) or any(not _is_int(cid) for cid in completed):
            raise PrepProtocolRejected('invalid_payload', 'completed 必须是整数数组', 'protocol')
        fields['completed'] = completed
    return fields


def chain_vars_of(payload):
    value = payload.get('chain_vars') if isinstance(payload, dict) else None
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise PrepProtocolRejected('invalid_payload', 'chain_vars 必须是对象', 'protocol')
    return value


def cleanup_state_of(payload) -> str:
    value = payload.get('cleanup_state') if isinstance(payload, dict) else None
    if value not in CLEANUP_STATES:
        raise PrepProtocolRejected('invalid_payload', 'cleanup_state 不合法', 'protocol')
    return value


def preparation_of(payload):
    """session_state.preparation 严格白名单解析；缺失或显式 null 返回 None。"""
    if not isinstance(payload, dict) or 'preparation' not in payload:
        return None
    preparation = payload.get('preparation')
    if preparation is None:
        # 显式 null = 本机没有前置执行态（例如已 arm 完成/无前置），按「无准备」对账
        return None
    if not isinstance(preparation, dict):
        raise PrepProtocolRejected('invalid_payload', 'preparation 必须是对象', 'protocol')
    unknown = sorted(set(preparation) - set(PREPARATION_KEYS))
    if unknown:
        raise PrepProtocolRejected('invalid_payload', 'preparation 含未知字段', 'protocol')
    result = {
        'attempt_id': attempt_id_of(preparation),
        'plan_fingerprint': plan_fingerprint_of(preparation),
    }
    phase = preparation.get('phase')
    if phase is not None and not isinstance(phase, str):
        raise PrepProtocolRejected('invalid_payload', 'preparation.phase 不合法', 'protocol')
    result['phase'] = phase
    seq = preparation.get('progress_seq')
    if seq is not None and (not _is_int(seq) or seq < 0):
        raise PrepProtocolRejected('invalid_payload', 'preparation.progress_seq 不合法',
                                   'protocol')
    result['progress_seq'] = seq
    pending = preparation.get('result_pending')
    if pending is not None and not isinstance(pending, bool):
        raise PrepProtocolRejected('invalid_payload', 'preparation.result_pending 不合法',
                                   'protocol')
    result['result_pending'] = pending
    return result


# ---------------- 错误脱敏 ----------------

REDACTED = '***'


def redaction_values(materials) -> list:
    """收集需从文本中抹除的敏感值（secrets / storage_state 内的字符串）。

    不按长度阈值跳过：短 secret（如 2 位口令）同样是泄露，必须参与替换；只跳过空白。
    结果按长度倒序，保证长值先替换，不因短值先命中而残留片段。
    """
    found = []

    def _walk(value):
        if isinstance(value, str):
            if value.strip() and value not in found:
                found.append(value)
        elif isinstance(value, dict):
            for item in value.values():
                _walk(item)
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                _walk(item)

    _walk(materials)
    return sorted(found, key=len, reverse=True)


def sanitize_text(value, *, limit: int = ERROR_MESSAGE_MAX, secrets=None) -> str:
    """脱敏摘要：去 HTML/原始换行/控制符、去 URL 查询串、隐去凭证与已知敏感值。"""
    if value is None:
        return ''
    text = _CONTROL_RE.sub(' ', str(value))
    text = _URL_TAIL_RE.sub(r'\1', text)
    text = _QUERY_PAIR_RE.sub(r'\1', text)
    text = _HTML_TAG_RE.sub(' ', text)
    text = _CREDENTIAL_RE.sub(r'\1 ' + REDACTED, text)
    for secret in secrets or ():
        if secret and str(secret) in text:
            text = text.replace(str(secret), REDACTED)
    text = _WS_RE.sub(' ', text).strip()
    return text[:limit]


def sanitize_prep_error(error, *, default_code='prep_failed',
                        default_category='protocol', secrets=None,
                        allow_data_screenshot=False) -> dict:
    """把 Agent 回传的错误收敛为 ``{code, category, message, case_id?, step_seq?,
    screenshot?}``；非白名单键（含 input_value/tag_html/堆栈）一律丢弃。"""
    if not isinstance(error, dict):
        return {'code': default_code, 'category': default_category,
                'message': DEFAULT_ERROR_MESSAGE}
    category = error.get('category')
    if category not in ERROR_CATEGORIES:
        category = default_category
    code = str(error.get('code') or default_code)
    if not _CODE_RE.match(code):
        code = default_code
    message = sanitize_text(error.get('message') or error.get('error'), secrets=secrets)
    result = {'code': code, 'category': category,
              'message': message or DEFAULT_ERROR_MESSAGE}
    for key in ('case_id', 'step_seq'):
        value = error.get(key)
        if _is_int(value) and value >= 0:
            result[key] = value
    screenshot = error.get('screenshot')
    if (isinstance(screenshot, str) and screenshot
            and (allow_data_screenshot or not _DATA_URL_RE.match(screenshot))):
        cleaned = sanitize_text(screenshot, limit=ERROR_SCREENSHOT_MAX, secrets=secrets)
        if cleaned:
            result['screenshot'] = cleaned
    return result


# prep_state.error 白名单（沿用 US-RECORD-05 卡片口径，另带结构化 code/category）
STATE_ERROR_KEYS = ('code', 'category', 'message', 'case_id', 'case_name',
                    'step_seq', 'step_action', 'screenshot', 'error')


def prepare_state_error(error, *, case_name='', step_action='', secrets=None,
                        allow_data_screenshot=False) -> dict:
    """结构化错误 → prep_state.error（message 同时写 legacy ``error`` 供旧卡片展示）。

    ``allow_data_screenshot``：服务端自产截图（本地失败卡片沿用 US-RECORD-05 的
    data URL 契约）保留；Agent 上行截图默认丢弃 data URL，避免页面数据过通道。
    """
    structured = sanitize_prep_error(
        error, secrets=secrets, allow_data_screenshot=allow_data_screenshot)
    state_error = dict(structured)
    state_error['error'] = structured['message']
    state_error['case_name'] = sanitize_text(case_name, limit=120)
    state_error['step_action'] = sanitize_text(step_action, limit=40)
    return {key: state_error.get(key) for key in STATE_ERROR_KEYS}
