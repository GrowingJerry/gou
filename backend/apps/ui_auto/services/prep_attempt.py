"""前置 attempt 权威状态、纯 JSON 计划校验与变量提交（WP2）。

**事实源**：``RecordSession.prep_state``（既有 JSONField）。不新建 attempt 表，也不把
进程内登记表或 Redis 当重启后的事实源——Redis 只表示活跃占用，扫描/重连一律以数据库
为准。``prep_state`` 同时保留 US-RECORD-05 的 ``prep_progress`` 键（``current_index`` /
``current_case_id`` / ``current_case_name`` / ``completed`` / ``total`` /
``estimated_ms`` / ``error`` / ``drift``）与 attempt 元数据，序列化器旧口径继续可读。

**红线**：秘密材料（secrets／storage_state）、完整前置计划和未提交变量一律不写此
字段，也不进 Redis／日志。变量只在成功结果被接受时，按「当前 attempt + 成功 + 截止前 +
未取消 + 可信敏感值集合」校验后与阶段一起原子替换 ``pre_chain_vars``。

**并发口径**：所有写路径都是「读取当前状态 → 校验阶段/序号 → 单语句条件更新」，条件里
同时限定「会话 + 当前 attempt + version（+ 状态）」。受影响行数为 0 即竞争失败返回
``None``，调用方不得退化成无条件读改写；重复/旧 attempt 回执也因 attempt_id 不符而失效。
不用长事务包住读改写：生产 PostgreSQL 下 version CAS 已能串行化竞争，SQLite 共享缓存
测试库也不会因长事务把整表锁住（短锁冲突由 ``_with_lock_retry`` 整段重试）。
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import logging
import time
import uuid
from datetime import datetime

from django.db import DatabaseError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.ui_auto.models import RecordSession
from client_runtime.public import step_executor

logger = logging.getLogger(__name__)

# 内部阶段：preparing 外部状态不变，阶段只表达 attempt 自身进度
PHASE_DISPATCHED = 'dispatched'
PHASE_RUNNING = 'running'
PHASE_SUCCEEDED_PENDING_ARM = 'succeeded_pending_arm'
PHASE_ARMING = 'arming'
PHASE_CLEANUP_PENDING = 'cleanup_pending'
PHASE_FINISHED = 'finished'

# 清理口径：cleaned=本机在线清理完成；lost=现场不可恢复（不表示浏览器已正常关闭）
CLEANUP_CLEANED = 'cleaned'
CLEANUP_LOST = 'lost'
CLEANUP_STATES = (CLEANUP_CLEANED, CLEANUP_LOST)

EXECUTION_LOCAL = 'local'
EXECUTION_AGENT = 'agent'

# attempt 可推进/可收口的会话状态：recording 为权威开录态，prep 写不得越过它
ACTIVE_STATUSES = ('preparing',)
RELEASABLE_STATUSES = ('preparing', 'prep_failed', 'stopped')

# prep_progress 兼容键（序列化器按这些键派生，不得改名）
LEGACY_PROGRESS_KEYS = ('current_index', 'current_case_id', 'current_case_name',
                        'completed', 'total', 'estimated_ms', 'error', 'drift')
ATTEMPT_KEYS = ('attempt_id', 'plan_fingerprint', 'internal_phase', 'progress_seq',
                'completed', 'deadline_at', 'result_pending', 'cleanup_state',
                'cancel_reason', 'version', 'execution', 'agent_id',
                'secret_keys', 'secret_digests')

# 计划字段白名单：未知关键字段在执行前拒绝（版本/能力不匹配不得静默忽略）
PLAN_KEYS = ('attempt_id', 'session_id', 'host', 'viewport', 'ignore_https_errors',
             'auth', 'estimated_ms', 'timeout_seconds', 'deadline_at', 'entries')
AUTH_KEYS = ('storage_state',)
ENTRY_KEYS = ('case_id', 'index', 'name', 'host', 'source_session_id',
              'source_deleted', 'steps', 'steps_fingerprint', 'storage_state',
              'secrets', 'error', 'last_duration_ms')

# 指纹材料排除项：展示噪声与可能含页面明文/大数据的字段不参与
_FINGERPRINT_EXTRA_EXCLUDE = ('page_title', 'screenshot')
_CHAIN_VAR_MAX_KEY = 200
_CHAIN_VAR_MAX_VALUE = 4000

# record_failure 返回哨兵：会话没有 attempt（旧会话/旧路径），调用方按原口径落 legacy
NO_ATTEMPT = object()

_UNSET = object()


class PrepAttemptConflict(Exception):
    """attempt 竞争失败／阶段不允许／旧 attempt（调用方按冲突处理，不重试掩盖）。"""


class PrepPlanInvalid(ValueError):
    """前置计划不合法（未知关键字段、动作不支持、指纹不一致）。"""


class PrepVariablesRejected(Exception):
    """变量不可提交：可信敏感值集合缺失或变量命中敏感数据（fail-closed）。"""


class _SoftReject(Exception):
    """条件写内部软拒绝：不报错，直接返回 None（阶段/序号/截止时间不满足）。"""


def _is_lock_conflict(error) -> bool:
    """SQLite/PostgreSQL 短锁冲突或序列化失败判定（仅这类错误允许整段重试）。"""
    text = str(error).lower()
    markers = ('locked', 'busy', 'could not obtain lock', 'deadlock',
               'could not serialize', 'serialization failure', 'concurrent update',
               'lock not available', 'retry transaction')
    return any(marker in text for marker in markers)


def _with_lock_retry(callback, attempts: int = 3):
    """执行条件写并在短锁冲突时整段重试（每轮重读最新状态，CAS 防重复生效）。

    条件 UPDATE 带「会话 + 当前 attempt + version（+ 预期 status）」，重试只能重放
    同一次 CAS：并发下先到者成功、后到者受影响行数为 0 返回 None；不会把竞争失败
    吞成成功或改写成截止超时。
    """
    for index in range(attempts):
        try:
            return callback()
        except DatabaseError as e:
            if index == attempts - 1 or not _is_lock_conflict(e):
                raise
            logger.warning(f'prep_state 写入遇到数据库锁冲突，重试（第 {index + 1} 次）: {e}')
            time.sleep(0.15 * (index + 1))


# ---------------- 计划指纹 ----------------

def _as_int(value, default=0) -> int:
    try:
        if isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def new_attempt_id() -> str:
    return uuid.uuid4().hex


def _viewport_material(viewport) -> dict:
    if not isinstance(viewport, dict):
        return {}
    width, height = viewport.get('width'), viewport.get('height')
    if isinstance(width, bool) or isinstance(height, bool):
        return {}
    if not isinstance(width, int) or not isinstance(height, int):
        return {}
    return {'width': width, 'height': height}


def _step_material(step) -> dict:
    extra = step.get('extra') if isinstance(step.get('extra'), dict) else {}
    extra = {str(k): v for k, v in extra.items()
             if k not in _FINGERPRINT_EXTRA_EXCLUDE}
    locators = step.get('locators') if isinstance(step.get('locators'), list) else []
    frame_chain = step.get('frame_chain')
    frame_chain = list(frame_chain) if isinstance(frame_chain, (list, tuple)) else []
    # 执行敏感字段全覆盖：动作/定位/输入/元素回源/框架链/扩展参数/标签快照
    return {
        'action': str(step.get('action') or ''),
        'seq': _as_int(step.get('seq')),
        'method': step.get('method'),
        'value': step.get('value'),
        'input_value': step.get('input_value'),
        'elem_index': _as_int(step.get('elem_index')),
        'element_id': step.get('element_id'),
        'tag_html': step.get('tag_html'),
        'locators': locators,
        'extra': extra,
        'frame_chain': frame_chain,
    }


def _entry_material(entry) -> dict:
    steps = entry.get('steps') if isinstance(entry.get('steps'), list) else []
    return {
        'case_id': entry.get('case_id'),
        'index': _as_int(entry.get('index')),
        'name': str(entry.get('name') or ''),
        'host': str(entry.get('host') or ''),
        'source_session_id': entry.get('source_session_id'),
        'source_deleted': bool(entry.get('source_deleted')),
        'steps_fingerprint': str(entry.get('steps_fingerprint') or ''),
        'error': str(entry.get('error') or ''),
        # storage_state/secrets 只按「有无」参与，值本身绝不进入指纹材料
        'has_storage_state': bool(entry.get('storage_state')),
        'has_secrets': bool(entry.get('secrets')),
        'steps': [_step_material(step) for step in steps if isinstance(step, dict)],
    }


def _fingerprint_material(plan) -> dict:
    entries = plan.get('entries') if isinstance(plan, dict) else None
    if not isinstance(entries, list):
        entries = []
    return {
        'host': str(plan.get('host') or '') if isinstance(plan, dict) else '',
        'viewport': _viewport_material(plan.get('viewport')
                                       if isinstance(plan, dict) else None),
        'ignore_https_errors': bool(plan.get('ignore_https_errors'))
        if isinstance(plan, dict) else False,
        'entries': [_entry_material(entry) for entry in entries
                    if isinstance(entry, dict)],
    }


def plan_fingerprint(plan) -> str:
    """计划指纹：从不含秘密材料的规范化执行字段计算（同 attempt 不可变）。"""
    raw = json.dumps(_fingerprint_material(plan), ensure_ascii=False,
                     sort_keys=True, separators=(',', ':'), default=str)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def validate_plan(plan, *, fingerprint=None):
    """执行前校验计划完整性：未知关键字段/动作/结构/指纹不符一律拒绝。

    返回原计划（便于链式调用）；不合法抛 ``PrepPlanInvalid``。
    """
    if not isinstance(plan, dict):
        raise PrepPlanInvalid('前置计划必须是 JSON 对象')
    unknown = sorted(set(plan) - set(PLAN_KEYS))
    if unknown:
        raise PrepPlanInvalid(f'前置计划含未知关键字段: {", ".join(unknown)}')
    viewport = plan.get('viewport')
    if viewport is not None and not _viewport_material(viewport):
        raise PrepPlanInvalid('前置计划 viewport 必须是 {width,height} 整数')
    auth = plan.get('auth')
    if auth is not None:
        if not isinstance(auth, dict):
            raise PrepPlanInvalid('前置计划 auth 必须是对象')
        unknown = sorted(set(auth) - set(AUTH_KEYS))
        if unknown:
            raise PrepPlanInvalid(f'前置计划 auth 含未知关键字段: {", ".join(unknown)}')
    entries = plan.get('entries')
    if not isinstance(entries, list):
        raise PrepPlanInvalid('前置计划 entries 必须是数组')
    for entry in entries:
        if not isinstance(entry, dict):
            raise PrepPlanInvalid('前置计划条目必须是对象')
        unknown = sorted(set(entry) - set(ENTRY_KEYS))
        if unknown:
            raise PrepPlanInvalid(f'前置条目含未知关键字段: {", ".join(unknown)}')
        case_id = entry.get('case_id')
        if not isinstance(case_id, int) or isinstance(case_id, bool):
            raise PrepPlanInvalid('前置条目 case_id 必须是整数')
        secrets = entry.get('secrets')
        if secrets is not None and not isinstance(secrets, dict):
            raise PrepPlanInvalid('前置条目 secrets 必须是对象')
        steps = entry.get('steps')
        if steps is None:
            steps = []
        if not isinstance(steps, list):
            raise PrepPlanInvalid('前置条目 steps 必须是数组')
        for step in steps:
            if not isinstance(step, dict):
                raise PrepPlanInvalid('前置步骤必须是对象')
            unknown = sorted(set(step) - set(step_executor.STEP_FIELDS))
            if unknown:
                raise PrepPlanInvalid(f'前置步骤含未知关键字段: {", ".join(unknown)}')
            action = step.get('action')
            if action not in step_executor.STEP_ACTIONS:
                raise PrepPlanInvalid(f'前置步骤动作不受支持: {action!r}')
            extra = step.get('extra')
            if extra is not None and not isinstance(extra, dict):
                raise PrepPlanInvalid('前置步骤 extra 必须是对象')
    try:
        # 计划必须能原样 JSON 序列化（不得夹带 ORM 对象/bytes 等）
        json.dumps(plan, ensure_ascii=False)
    except (TypeError, ValueError) as e:
        raise PrepPlanInvalid(f'前置计划必须是纯 JSON: {e}') from e
    if fingerprint is not None:
        actual = plan_fingerprint(plan)
        if not hmac.compare_digest(str(fingerprint), actual):
            raise PrepPlanInvalid('前置计划指纹不一致（计划已变更）')
    return plan


# ---------------- 可信敏感集合 ----------------

def secret_digest(value) -> str:
    """敏感值摘要（只存摘要、不存明文；用于核对 attempt 创建时的真实值集合）。"""
    return hashlib.sha256(str(value).encode('utf-8')).hexdigest()


class SecretMaterial:
    """可信敏感集合：键集合 + 值全集（同名键不互相覆盖，所有入口 secrets 取并集）。

    多个前置可以对同名键配置不同的真实值：按 ``dict.update`` 合并会让后者覆盖前者，
    从而使前一个 secret 从可信集合里消失（可被变量提交/脱敏漏掉）。这里按键、值分别
    并集，``validate_chain_vars`` 与错误脱敏共用同一实例。
    """

    def __init__(self, sources=()):
        self.keys = []
        self.values = []
        self._collect(sources if isinstance(sources, (dict, SecretMaterial))
                      else (sources or ()))

    def _collect(self, source):
        if isinstance(source, SecretMaterial):
            self._extend(source.keys, source.values)
        elif isinstance(source, dict):
            self._extend([str(key) for key in source],
                         [str(value) for value in source.values()
                          if str(value or '')])
        elif isinstance(source, (list, tuple, set)):
            for item in source:
                self._collect(item)

    def _extend(self, keys, values):
        for key in keys:
            if key and key not in self.keys:
                self.keys.append(key)
        for value in values:
            if value and value not in self.values:
                self.values.append(value)

    def digests(self) -> list:
        return sorted({secret_digest(value) for value in self.values})

    def state_meta(self) -> dict:
        """写入 prep_state 的安全材料（仅键名与值摘要，无明文）。"""
        return {'secret_keys': sorted(self.keys), 'secret_digests': self.digests()}


# ---------------- attempt 状态读取 ----------------

def state_of(session_or_state) -> dict:
    """读取 prep_state（兼容传会话或状态 dict；非法值按空状态处理）。"""
    state = getattr(session_or_state, 'prep_state', session_or_state)
    return state if isinstance(state, dict) else {}


def deadline_of(state) -> datetime | None:
    value = state_of(state).get('deadline_at')
    if isinstance(value, datetime):
        deadline = value
    elif isinstance(value, str):
        deadline = parse_datetime(value)
    else:
        deadline = None
    if deadline is not None and timezone.is_naive(deadline):
        deadline = timezone.make_aware(deadline)
    return deadline


def _iso(value) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value or '')


def attempt_released(state) -> bool:
    """attempt 是否已收口并可被新 attempt 替换（清理完成或确认丢失）。"""
    state = state_of(state)
    if not state.get('attempt_id'):
        return True
    return (state.get('internal_phase') == PHASE_FINISHED
            and state.get('cleanup_state') in CLEANUP_STATES)


def attempt_needs_cleanup(state) -> bool:
    """attempt 是否仍占用现场（执行中／清理协调中），删除或停止前必须先收口。

    与 ``attempt_released`` 的差别：``finished`` 且 ``cleanup_state`` 为空表示已成功
    开录（录制现场归会话本身，不再由 attempt 负责清理），同样不阻塞删除；只有
    「有 attempt 且未到 finished」的执行/清理协调阶段才算现场未收口。
    """
    state = state_of(state)
    if not state.get('attempt_id'):
        return False
    return state.get('internal_phase') != PHASE_FINISHED


def is_agent_attempt_waiting(session_or_state, now=None) -> bool:
    """Agent 前置 attempt 是否仍在截止前合法执行（不得被本地回收提前杀死）。"""
    state = state_of(session_or_state)
    if state.get('execution') != EXECUTION_AGENT:
        return False
    if state.get('internal_phase') == PHASE_FINISHED:
        return False
    deadline = deadline_of(state)
    return bool(deadline and (now or timezone.now()) < deadline)


# ---------------- attempt 条件写 ----------------

def _new_attempt_state(*, attempt_id, plan_fingerprint, deadline_at, total,
                       estimated_ms, execution, agent_id,
                       secret_meta=None) -> dict:
    state = {
        'attempt_id': attempt_id,
        'plan_fingerprint': plan_fingerprint,
        'internal_phase': PHASE_DISPATCHED,
        'progress_seq': 0,
        'completed': [],
        'deadline_at': _iso(deadline_at),
        'result_pending': False,
        'cleanup_state': None,
        'cancel_reason': None,
        'version': 1,
        'execution': execution,
        'agent_id': agent_id,
        # prep_progress 兼容键
        'current_index': 0,
        'current_case_id': None,
        'current_case_name': '',
        'total': _as_int(total),
        'estimated_ms': _as_int(estimated_ms) if estimated_ms is not None else None,
        'error': None,
    }
    # attempt 创建时的敏感值摘要/键名（无明文）：结果提交与脱敏只认这份材料
    state.update(secret_meta or {'secret_keys': [], 'secret_digests': []})
    return state


def _insert_attempt(session_id, *, expected_status, new_state) -> dict | None:
    """按「会话 + 当前 attempt + version」条件写入新 attempt（单赢家）。"""

    def _run():
        row = (RecordSession.objects
               .filter(id=session_id)
               .values('id', 'status', 'prep_state').first())
        if row is None:
            return None
        if row['status'] != expected_status:
            return None
        state = state_of(row['prep_state'])
        current = state.get('attempt_id')
        if current and not attempt_released(state):
            logger.warning(f'attempt 创建竞争失败（已有未收口 attempt）: '
                           f'session={session_id}, attempt={current}')
            return None
        filters = {'id': session_id, 'status': expected_status}
        if current:
            filters['prep_state__attempt_id'] = current
            if isinstance(state.get('version'), int):
                filters['prep_state__version'] = state['version']
        else:
            filters['prep_state__attempt_id__isnull'] = True
        updated = RecordSession.objects.filter(**filters).update(
            prep_state=new_state, pre_chain_vars={}, status='preparing',
            updated_at=timezone.now())
        if not updated:
            return None
        return copy.deepcopy(new_state)

    return _with_lock_retry(_run)


def create_attempt(session_id, *, plan_fingerprint, deadline_at, total=0,
                   estimated_ms=None, execution=EXECUTION_AGENT,
                   agent_id=None, secrets=None) -> dict | None:
    """创建首个 attempt（preparing 会话；无未收口 attempt 才算赢家）。

    ``secrets`` 为本次下发计划的 secrets 集合（可多前置同名键），只落键名与值摘要。
    """
    new_state = _new_attempt_state(
        attempt_id=new_attempt_id(), plan_fingerprint=plan_fingerprint,
        deadline_at=deadline_at, total=total, estimated_ms=estimated_ms,
        execution=execution, agent_id=agent_id,
        secret_meta=SecretMaterial(secrets).state_meta() if secrets is not None else None)
    return _insert_attempt(session_id, expected_status='preparing',
                           new_state=new_state)


def retry_attempt(session_id, *, plan_fingerprint, deadline_at, total=0,
                  estimated_ms=None, execution=EXECUTION_AGENT,
                  agent_id=None, secrets=None) -> dict | None:
    """显式整链重试：仅 prep_failed 且上一 attempt 已清理（cleaned/lost）时建新 attempt。"""
    new_state = _new_attempt_state(
        attempt_id=new_attempt_id(), plan_fingerprint=plan_fingerprint,
        deadline_at=deadline_at, total=total, estimated_ms=estimated_ms,
        execution=execution, agent_id=agent_id,
        secret_meta=SecretMaterial(secrets).state_meta() if secrets is not None else None)
    return _insert_attempt(session_id, expected_status='prep_failed',
                           new_state=new_state)


def _conditional_update(session_id, attempt_id, *, allowed_phases, mutate,
                        status_rule=None, expected_fingerprint=None,
                        expected_status=None):
    """通用条件写：会话 + 当前 attempt + version + 预期 status；mutate 返回额外字段。

    ``expected_status`` 同时进入 WHERE：会话状态被并发改写（如停止/开录）时受影响行数
    为 0 返回 None，不会把阶段写越过 status 竞争结果。
    """

    def _run():
        row = (RecordSession.objects
               .filter(id=session_id)
               .values('id', 'status', 'prep_state').first())
        if row is None:
            return None
        if expected_status and row['status'] not in expected_status:
            return None
        state = state_of(row['prep_state'])
        if state.get('attempt_id') != attempt_id:
            return None
        if state.get('internal_phase') not in allowed_phases:
            return None
        if expected_fingerprint is not None and \
                state.get('plan_fingerprint') != expected_fingerprint:
            return None
        new_state = copy.deepcopy(state)
        try:
            extra = mutate(new_state) or {}
        except _SoftReject:
            return None
        version = state.get('version')
        new_state['version'] = (version + 1) if isinstance(version, int) else 1
        updates = {'prep_state': new_state, 'updated_at': timezone.now()}
        updates.update(extra)
        if status_rule is not None:
            new_status = status_rule(row['status'])
            if new_status and new_status != row['status']:
                updates['status'] = new_status
        filters = {'id': session_id, 'prep_state__attempt_id': attempt_id}
        if isinstance(version, int):
            filters['prep_state__version'] = version
        if expected_status:
            filters['status__in'] = tuple(expected_status)
        if not RecordSession.objects.filter(**filters).update(**updates):
            return None
        return new_state

    return _with_lock_retry(_run)


def mark_started(session_id, attempt_id) -> dict | None:
    """dispatched → running（重复 started 幂等返回当前状态，不回退）。"""

    def _run():
        row = (RecordSession.objects
               .filter(id=session_id)
               .values('id', 'status', 'prep_state').first())
        if row is None:
            return None
        state = state_of(row['prep_state'])
        if state.get('attempt_id') != attempt_id:
            return None
        phase = state.get('internal_phase')
        if phase == PHASE_RUNNING:
            return copy.deepcopy(state)
        if phase != PHASE_DISPATCHED:
            return None
        new_state = copy.deepcopy(state)
        new_state['internal_phase'] = PHASE_RUNNING
        new_state['version'] = (state.get('version') or 0) + 1
        filters = {'id': session_id, 'prep_state__attempt_id': attempt_id,
                   'status__in': ACTIVE_STATUSES}
        if isinstance(state.get('version'), int):
            filters['prep_state__version'] = state['version']
        if not RecordSession.objects.filter(**filters).update(
                prep_state=new_state, updated_at=timezone.now()):
            return None
        return new_state

    return _with_lock_retry(_run)


def record_progress(session_id, attempt_id, *, progress_seq, current_index=None,
                    current_case_id=None, current_case_name=None,
                    completed=None) -> dict | None:
    """进度单调写：只接受当前 attempt 的递增 progress_seq，completed 不得回退。"""

    def mutate(state):
        if not isinstance(progress_seq, int) or isinstance(progress_seq, bool):
            raise _SoftReject
        if progress_seq <= _as_int(state.get('progress_seq')):
            raise _SoftReject
        total = state.get('total')
        if current_index is not None:
            if not isinstance(current_index, int) or isinstance(current_index, bool) \
                    or current_index < 0:
                raise _SoftReject
            if isinstance(total, int) and current_index > total:
                raise _SoftReject
            state['current_index'] = current_index
        if current_case_id is not None and current_case_id != '':
            if not isinstance(current_case_id, int) or isinstance(current_case_id, bool):
                raise _SoftReject
            state['current_case_id'] = current_case_id
        elif current_case_id == '' or current_case_id is None:
            state['current_case_id'] = None
        if current_case_name is not None:
            state['current_case_name'] = (current_case_name
                                          if isinstance(current_case_name, str) else '')
        if completed is not None:
            if not isinstance(completed, (list, tuple)):
                raise _SoftReject
            normalized = []
            for case_id in completed:
                if not isinstance(case_id, int) or isinstance(case_id, bool):
                    raise _SoftReject
                if case_id not in normalized:
                    normalized.append(case_id)
            previous = [c for c in (state.get('completed') or [])
                        if isinstance(c, int)]
            if any(case_id not in normalized for case_id in previous):
                raise _SoftReject
            state['completed'] = normalized
        state['progress_seq'] = progress_seq

    return _conditional_update(
        session_id, attempt_id,
        allowed_phases=(PHASE_DISPATCHED, PHASE_RUNNING), mutate=mutate,
        expected_status=ACTIVE_STATUSES)


def validate_chain_vars(chain_vars, secrets=_UNSET) -> dict:
    """变量安全校验（fail-closed）：可信敏感集合缺失或命中敏感值即拒绝。

    只接受非空字符串键与字符串值；None/空串/纯空白按「空值不生成」丢弃。
    ``secrets`` 支持 ``SecretMaterial``（多前置同名键取值全集）与 dict（旧口径）。
    """
    if isinstance(secrets, SecretMaterial):
        secret_keys = set(secrets.keys)
        secret_values = set(secrets.values)
    elif isinstance(secrets, dict):
        secret_keys = {str(key) for key in secrets}
        secret_values = {str(value) for value in secrets.values() if str(value or '')}
    else:
        raise PrepVariablesRejected('可信敏感值集合不可建立，变量不提交')
    if chain_vars is None:
        chain_vars = {}
    if not isinstance(chain_vars, dict):
        raise PrepVariablesRejected('链变量必须是对象')
    accepted = {}
    for key, value in chain_vars.items():
        if not isinstance(key, str) or not key.strip() \
                or len(key) > _CHAIN_VAR_MAX_KEY:
            raise PrepVariablesRejected('链变量名不合法')
        if key in secret_keys:
            raise PrepVariablesRejected('链变量名命中敏感键，拒绝提交')
        if not isinstance(value, str):
            raise PrepVariablesRejected('链变量值必须是字符串')
        if len(value) > _CHAIN_VAR_MAX_VALUE:
            raise PrepVariablesRejected('链变量值超长，拒绝提交')
        for secret_value in secret_values:
            if value == secret_value:
                raise PrepVariablesRejected('链变量命中敏感值，拒绝提交')
            if len(secret_value) >= 3 and secret_value in value:
                raise PrepVariablesRejected('链变量内嵌敏感值，拒绝提交')
        if value.strip():
            accepted[key] = value
    return accepted


def accept_success(session_id, attempt_id, *, fingerprint, chain_vars=None,
                   secrets=_UNSET) -> dict | None:
    """接受成功结果：校验 attempt/指纹/截止/取消与变量后，阶段+变量一次原子写。

    返回新状态；竞争/截止/取消返回 None；变量不合格抛 ``PrepVariablesRejected``
    （调用方据此不 arm，按失败收口）。成功结果本身不等于允许开录。
    """

    def mutate(state):
        if state.get('cancel_reason'):
            raise _SoftReject
        deadline = deadline_of(state)
        if deadline is None or timezone.now() >= deadline:
            raise _SoftReject
        committed = validate_chain_vars(chain_vars, secrets)
        state['internal_phase'] = PHASE_SUCCEEDED_PENDING_ARM
        state['result_pending'] = True
        state['error'] = None
        return {'pre_chain_vars': committed}

    return _conditional_update(
        session_id, attempt_id,
        allowed_phases=(PHASE_DISPATCHED, PHASE_RUNNING), mutate=mutate,
        expected_fingerprint=fingerprint, expected_status=ACTIVE_STATUSES)


def commit_pre_chain_vars(session_id, attempt_id, *, chain_vars, secrets=_UNSET) -> bool:
    """已接受成功结果后的变量（重）提交：仍要求当前 attempt、成功阶段、截止前未取消。"""

    def mutate(state):
        if state.get('cancel_reason'):
            raise _SoftReject
        deadline = deadline_of(state)
        if deadline is None or timezone.now() >= deadline:
            raise _SoftReject
        committed = validate_chain_vars(chain_vars, secrets)
        return {'pre_chain_vars': committed}

    state = _conditional_update(
        session_id, attempt_id,
        allowed_phases=(PHASE_SUCCEEDED_PENDING_ARM, PHASE_ARMING),
        mutate=mutate, expected_status=ACTIVE_STATUSES)
    return state is not None


def record_failure(session_id, *, attempt_id=None, legacy=None,
                   cancel_reason='failed', cleanup_state=None):
    """失败收口：status=prep_failed + 阶段 cleanup_pending（不释放映射）。

    返回新状态；旧 attempt/已 finished/状态非可收口返回 None（不得倒写）；会话无
    attempt 返回 ``NO_ATTEMPT``（调用方按旧口径写 legacy 状态）。

    有未收口 attempt 时必须显式指明 ``attempt_id``：只带「失败」的旧回执不得把当前
    （更新的）attempt 打成失败。
    """

    def _run():
        row = (RecordSession.objects
               .filter(id=session_id)
               .values('id', 'status', 'prep_state').first())
        if row is None:
            return None
        state = state_of(row['prep_state'])
        current = state.get('attempt_id')
        if current and not attempt_id:
            logger.warning(f'失败回执缺少 attempt_id，拒绝收口当前 attempt: '
                           f'session={session_id}, attempt={current}')
            return None
        if attempt_id and current != attempt_id:
            return None
        if not current:
            return NO_ATTEMPT if not attempt_id else None
        if state.get('internal_phase') == PHASE_FINISHED:
            return None
        if row['status'] not in RELEASABLE_STATUSES:
            return None
        new_state = copy.deepcopy(state)
        for key in LEGACY_PROGRESS_KEYS:
            if isinstance(legacy, dict) and key in legacy:
                new_state[key] = legacy[key]
        if isinstance(legacy, dict) and isinstance(legacy.get('error'), dict):
            new_state['error'] = legacy['error']
        if isinstance(legacy, dict) and 'drift' in legacy:
            if legacy['drift']:
                new_state['drift'] = legacy['drift']
            else:
                new_state.pop('drift', None)
        new_state['internal_phase'] = (
            PHASE_FINISHED if cleanup_state in CLEANUP_STATES
            else PHASE_CLEANUP_PENDING)
        new_state['result_pending'] = False
        new_state['cancel_reason'] = cancel_reason
        if cleanup_state in CLEANUP_STATES:
            new_state['cleanup_state'] = cleanup_state
        new_state['version'] = (state.get('version') or 0) + 1
        updates = {'prep_state': new_state, 'updated_at': timezone.now()}
        if row['status'] in ('preparing', 'prep_failed'):
            updates['status'] = 'prep_failed'
        filters = {'id': session_id, 'prep_state__attempt_id': current,
                   'status__in': RELEASABLE_STATUSES}
        if isinstance(state.get('version'), int):
            filters['prep_state__version'] = state['version']
        if not RecordSession.objects.filter(**filters).update(**updates):
            return None
        return new_state

    return _with_lock_retry(_run)


def cancel_attempt(session_id, attempt_id, *, reason='cancelled',
                   require_expired=False, now=None) -> dict | None:
    """取消/超时：当前 attempt 进入 cleanup_pending（映射保留到清理回执/丢失扫描）。"""

    def mutate(state):
        if require_expired:
            deadline = deadline_of(state)
            if deadline is None or (now or timezone.now()) < deadline:
                raise _SoftReject
        if state.get('cancel_reason') and state.get('internal_phase') == \
                PHASE_CLEANUP_PENDING:
            raise _SoftReject
        state['internal_phase'] = PHASE_CLEANUP_PENDING
        state['result_pending'] = False
        state['cancel_reason'] = reason

    return _conditional_update(
        session_id, attempt_id,
        allowed_phases=(PHASE_DISPATCHED, PHASE_RUNNING,
                        PHASE_SUCCEEDED_PENDING_ARM, PHASE_ARMING),
        mutate=mutate, expected_status=RELEASABLE_STATUSES,
        status_rule=lambda status: 'prep_failed'
        if status in ('preparing', 'prep_failed') else None)


def mark_cleanup(session_id, attempt_id, cleanup_state) -> dict | None:
    """清理回执收口：cleanup_pending → finished + cleaned/lost（幂等）。"""
    if cleanup_state not in CLEANUP_STATES:
        raise ValueError(f'cleanup_state 不合法: {cleanup_state!r}')

    def _run():
        row = (RecordSession.objects
               .filter(id=session_id)
               .values('id', 'status', 'prep_state').first())
        if row is None:
            return None
        state = state_of(row['prep_state'])
        if state.get('attempt_id') != attempt_id:
            return None
        phase = state.get('internal_phase')
        if phase == PHASE_FINISHED:
            if state.get('cleanup_state') == cleanup_state:
                return copy.deepcopy(state)
            return None
        if phase != PHASE_CLEANUP_PENDING:
            return None
        new_state = copy.deepcopy(state)
        new_state['internal_phase'] = PHASE_FINISHED
        new_state['cleanup_state'] = cleanup_state
        new_state['result_pending'] = False
        new_state['version'] = (state.get('version') or 0) + 1
        updates = {'prep_state': new_state, 'updated_at': timezone.now()}
        if row['status'] == 'preparing':
            updates['status'] = 'prep_failed'
        filters = {'id': session_id, 'prep_state__attempt_id': attempt_id,
                   'status__in': RELEASABLE_STATUSES}
        if isinstance(state.get('version'), int):
            filters['prep_state__version'] = state['version']
        if not RecordSession.objects.filter(**filters).update(**updates):
            return None
        return new_state

    return _with_lock_retry(_run)


def mark_arming(session_id, attempt_id) -> dict | None:
    """成功结果待 arm → arming（arm 指令已下发，仍未开录；结果不再待收）。"""

    def mutate(state):
        state['internal_phase'] = PHASE_ARMING
        state['result_pending'] = False

    return _conditional_update(
        session_id, attempt_id,
        allowed_phases=(PHASE_SUCCEEDED_PENDING_ARM,), mutate=mutate,
        expected_status=ACTIVE_STATUSES)


def revert_arming(session_id, attempt_id) -> dict | None:
    """arm 下发失败回滚：arming → succeeded_pending_arm（保持待 arm，不放宽门禁）。"""

    def mutate(state):
        state['internal_phase'] = PHASE_SUCCEEDED_PENDING_ARM
        state['result_pending'] = True

    return _conditional_update(
        session_id, attempt_id,
        allowed_phases=(PHASE_ARMING,), mutate=mutate,
        expected_status=ACTIVE_STATUSES)


def mark_recording(session_id, attempt_id) -> dict | None:
    """arm + 注入完成（session_ready 已接受）→ finished + status=recording。

    status 同时进入 WHERE：并发停止（stopped）先到则 CAS 失败返回 None，ready 不得
    覆盖停止结果；只有 preparing/recording 才能落 recording。
    """

    def mutate(state):
        state['internal_phase'] = PHASE_FINISHED
        state['result_pending'] = False

    return _conditional_update(
        session_id, attempt_id,
        allowed_phases=(PHASE_ARMING, PHASE_SUCCEEDED_PENDING_ARM),
        mutate=mutate,
        expected_status=('preparing', 'recording'),
        status_rule=lambda status: 'recording')


def merge_prep_state(session_id, fields):
    """合并少量非敏感键（如 drift）到 prep_state：条件写，禁止读改写裸竞争。

    返回合并后的新状态；会话不存在/竞争失败返回 None（调用方保留原值）。
    """
    if not isinstance(fields, dict) or not fields:
        return None

    def _run():
        row = (RecordSession.objects
               .filter(id=session_id)
               .values('id', 'prep_state').first())
        if row is None:
            return None
        state = state_of(row['prep_state'])
        new_state = copy.deepcopy(state)
        new_state.update(fields)
        attempt_id = state.get('attempt_id')
        filters = {'id': session_id}
        if attempt_id:
            filters['prep_state__attempt_id'] = attempt_id
            if isinstance(state.get('version'), int):
                filters['prep_state__version'] = state['version']
                new_state['version'] = state['version'] + 1
        else:
            # 无 attempt 的旧会话：至少限定「仍未创建 attempt」，不覆盖并发新建的 attempt
            filters['prep_state__attempt_id__isnull'] = True
        updated = RecordSession.objects.filter(**filters).update(
            prep_state=new_state, updated_at=timezone.now())
        if not updated:
            logger.warning(f'prep_state 合并竞争失败（保持原值）: session={session_id}, '
                           f'keys={sorted(fields)}')
            return None
        return new_state

    return _with_lock_retry(_run)
