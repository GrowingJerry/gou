"""Agent 领域服务（US-AGENT-03）：绑定码/注册/令牌/心跳/吊销/会话编排/离线扫描。

凭证口径（拍板 #36）：库内只存 SHA-256 哈希，明文仅在签发响应出现一次，禁止进日志；
绑定码 30 分钟一次性，令牌 90 天过期；验码失败统一 403（不区分不存在/已用/过期）。
运行态（会话映射/心跳标记/指令序号）一律经 agent_channel 走 US-AGENT-01 Redis。

广播口径：本模块的 notify=True 默认走同步广播（REST/定时任务）；Async Consumer 传
notify=False 自行 await agent_channel.abroadcast —— 避免在事件循环线程里开新 loop。
"""
import hashlib
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.ui_auto.models import Agent, AgentBindCode, RecordSession
from apps.ui_auto.services import agent_channel, prep_attempt, prep_protocol
from apps.ui_auto.services.prep_attempt import PrepAttemptConflict

logger = logging.getLogger(__name__)

BIND_CODE_TTL_MINUTES = 30
TOKEN_TTL_DAYS = 90
DEFAULT_PLATFORM_BASE_URL = 'http://127.0.0.1:8000'
DEFAULT_ACTION_TIMEOUT = 30

# 空现场对账宽限（D2）：刚创建/正在派发的会话在窗口内不抢收口，交给 ready 或
# 派发未就绪看门狗（AGENT_READY_TIMEOUT）处理，避免误杀在场会话。
IDLE_RECONCILE_GRACE_SECONDS = 5


class BindCodeInvalid(Exception):
    """绑定码无效（不存在/已消费/已过期）——对外统一 403，不区分原因。"""


class AgentNameConflict(Exception):
    """同项目 Agent 名称重复——409，绑定码不作废。"""


class AgentOffline(Exception):
    """Agent 离线（无可用 WS 连接）——409。"""


class AgentSessionBusy(Exception):
    """Agent 已有占用会话——409。"""


class AgentChannelUnavailable(Exception):
    """Redis/Channel layer 不可用——503（不静默降级为内存映射）。"""


def hash_secret(raw: str) -> str:
    return hashlib.sha256(str(raw).encode()).hexdigest()


_session_service_instance = None


def _session_service():
    """进程内共享的 RecordSessionService（步骤落库需跨步保留 tab 状态）。"""
    global _session_service_instance
    if _session_service_instance is None:
        from apps.ui_auto.services.recorder_service import RecordSessionService
        _session_service_instance = RecordSessionService()
    return _session_service_instance


AGENT_BIND_LAUNCHERS = {
    'windows-x64': 'start_agent.cmd',
    'kylin-v10-arm64': 'sh start_agent.sh',
}


def bind_command(raw_code: str, name_hint: str = None, platform: str = 'windows-x64') -> str:
    """按目标平台生成绑定命令；name_hint 缺省时用码前缀兜底。"""
    launcher = AGENT_BIND_LAUNCHERS.get(platform)
    if launcher is None:
        raise ValueError('不支持的 Agent 启动平台')
    base = getattr(settings, 'PLATFORM_BASE_URL', DEFAULT_PLATFORM_BASE_URL).rstrip('/')
    raw_code = str(raw_code)
    name = str(name_hint or '').strip() or f'agent-{raw_code[:8]}'
    quoted = f'"{name}"' if ' ' in name else name
    return (f'{launcher} --mode=agent --server={base} '
            f'--bind={raw_code} --name={quoted}')


def create_bind_code(project, user):
    """生成一次性关联码：返回 (明文码, AgentBindCode)；库内仅哈希。"""
    raw_code = secrets.token_urlsafe(16)
    code = AgentBindCode.objects.create(
        project=project,
        code_hash=hash_secret(raw_code),
        expires_at=timezone.now() + timedelta(minutes=BIND_CODE_TTL_MINUTES),
        created_by=user,
    )
    logger.info(f'Agent 绑定码已生成: project={project.id}, user={getattr(user, "id", None)}, '
                f'code_id={code.id}, expires_at={code.expires_at}')
    return raw_code, code


def register_agent(raw_code: str, name: str, host_info: dict = None):
    """凭绑定码注册：创建 Agent + 签发 90 天令牌，返回 (agent, 明文 token)。

    绑定码一次性消费（select_for_update 防并发重复消费）；名称冲突 409 且不消费码。
    同名命中已吊销（token_hash=NULL）且无 recording 会话时复用该行重新绑定（P2-1），
    保留 agent id——历史会话/报告溯源不断链。
    """
    code_hash = hash_secret(raw_code or '')
    with transaction.atomic():
        code = (AgentBindCode.objects.select_for_update()
                .filter(code_hash=code_hash, consumed_at__isnull=True,
                        expires_at__gt=timezone.now())
                .first())
        if code is None or code.created_by_id is None:
            raise BindCodeInvalid('绑定码无效')
        existing = (Agent.objects.select_for_update()
                    .filter(project_id=code.project_id, name=name).first())
        if existing is not None and (
                existing.token_hash is not None
                or RecordSession.objects.filter(agent_id=existing.id,
                                                status='recording').exists()):
            raise AgentNameConflict(f'Agent 名称已存在: {name}')

        raw_token = secrets.token_urlsafe(32)
        expires_at = timezone.now() + timedelta(days=TOKEN_TTL_DAYS)
        if existing is not None:
            Agent.objects.filter(pk=existing.pk).update(
                token_hash=hash_secret(raw_token),
                token_expires_at=expires_at,
                host_info=host_info or {},
                status='offline',
                user_id=code.created_by_id,
                created_by_id=code.created_by_id,
            )
            existing.refresh_from_db()
            agent = existing
        else:
            try:
                agent = Agent.objects.create(
                    project_id=code.project_id,
                    user_id=code.created_by_id,
                    name=name,
                    token_hash=hash_secret(raw_token),
                    token_expires_at=expires_at,
                    host_info=host_info or {},
                    created_by_id=code.created_by_id,
                )
            except IntegrityError as e:  # 并发同名（唯一约束兜底）
                raise AgentNameConflict(f'Agent 名称已存在: {name}') from e
        code.consumed_at = timezone.now()
        code.save(update_fields=['consumed_at', 'updated_at'])

    logger.info(f'Agent 已注册: agent={agent.id}, project={agent.project_id}, '
                f'expires_at={expires_at}')
    return agent, raw_token


def verify_agent_token(raw_token: str):
    """验证明文令牌（哈希匹配 + 未过期）；无效/吊销返回 None。"""
    if not raw_token:
        return None
    try:
        return Agent.objects.get(
            token_hash=hash_secret(raw_token),
            token_expires_at__gt=timezone.now(),
        )
    except Agent.DoesNotExist:
        return None


def agent_status_payload(agent, status: str = None) -> dict:
    """agents.{project_id} 状态点事件载荷（F-5）。"""
    heartbeat_at = agent.last_heartbeat_at
    return {
        'agent_id': agent.id,
        'project_id': agent.project_id,
        'name': agent.name,
        'status': status or agent.status,
        'last_heartbeat_at': heartbeat_at.isoformat() if heartbeat_at else None,
    }


def broadcast_agent_status(agent, status: str = None):
    """同步广播状态点（REST/定时任务）；失败不影响主流程。"""
    return agent_channel.broadcast(
        agent_channel.agents_group(agent.project_id), 'agent_status',
        agent_status_payload(agent, status))


def touch_agent_heartbeat(agent, busy: bool = None) -> bool:
    """刷新心跳（DB last_heartbeat_at + Redis TTL）；返回状态是否发生变化。"""
    now = timezone.now()
    status = ('busy' if busy else 'online') if busy is not None else (agent.status or 'online')
    previous = agent.status
    Agent.objects.filter(pk=agent.pk).update(last_heartbeat_at=now, status=status)
    agent.last_heartbeat_at = now
    agent.status = status
    agent_channel.refresh_heartbeat(agent.id)
    return previous != status


def mark_agent_online(agent, notify: bool = True):
    """WS 认证成功：置 online + 刷新心跳（+ 同步广播，Consumer 侧传 notify=False）。"""
    touch_agent_heartbeat(agent, busy=False)
    if notify:
        broadcast_agent_status(agent)
    return agent


def revoke_agent(agent, notify: bool = True):
    """吊销：清令牌 + 置 offline + 释放映射 + 断开活跃 WS（4401）+ 广播。"""
    Agent.objects.filter(pk=agent.pk).update(
        token_hash=None, token_expires_at=None, status='offline')
    agent.token_hash = None
    agent.token_expires_at = None
    agent.status = 'offline'
    agent_channel.release_session_map(agent.id)
    agent_channel.clear_heartbeat(agent.id)
    agent_channel.close_agent(agent.id, code=4401)
    if notify:
        broadcast_agent_status(agent)
    logger.info(f'Agent 已吊销: agent={agent.id}, project={agent.project_id}')


def _set_agent_status(agent, status: str, notify: bool = True):
    Agent.objects.filter(pk=agent.pk).update(status=status)
    agent.status = status
    if notify:
        broadcast_agent_status(agent)


def occupying_session_name(agent_id: int):
    """占用该 Agent 的会话名（409 文案用）；无占用/已删除返回 None。"""
    session_id = agent_channel.occupied_session_id(agent_id)
    if session_id is None:
        return None
    return (RecordSession.objects.filter(pk=session_id)
            .values_list('name', flat=True).first())


def build_session_config(session) -> dict:
    """start_session.config：与平台本地录制同口径（host/viewport/HTTPS/登录态）。

    WP2：仅带前置的 Agent 会话附带 ``config.pre_chain``（当前 attempt 的不可变计划）；
    普通无前置会话保持原字段，不新增键。attempt 缺失/计划已变更一律拒绝下发，
    不静默跳过前置（入口 400 门禁未解除前该分支不可达，代码先行准备）。
    """
    from apps.ui_auto.services.recorder_service import (
        effective_ignore_https_errors, effective_viewport,
    )
    from apps.ui_auto.services.auth_resolve import resolve_session_auth_profile
    project = session.project
    host = session.host or (project.environments[0] if project.environments else '')
    auth_profile = resolve_session_auth_profile(session)
    config = {
        'host': host,
        'viewport': effective_viewport(session),
        'ignore_https_errors': effective_ignore_https_errors(session),
        # 登录态内存直传（不落盘、不写日志；BR-7 红线随 Agent 通道沿用）
        'auth_storage_state': auth_profile.storage_state if auth_profile else None,
    }
    if session.pre_cases:
        config['pre_chain'] = build_pre_chain_payload(session)
    return config


def _fresh_prep_state(session) -> dict:
    """从 DB 重读 prep_state（同一事实源，避免调用方持有旧对象判断阶段）。"""
    row = (RecordSession.objects.filter(pk=session.pk)
           .values('prep_state').first())
    if row is not None:
        session.prep_state = row['prep_state'] if isinstance(
            row['prep_state'], dict) else {}
    return prep_attempt.state_of(session)


def build_pre_chain_payload(session) -> dict:
    """当前 attempt 的 ``config.pre_chain`` 载荷（纯 JSON；秘密只在内存/通道）。

    指纹按无秘密规范化字段重算并与 attempt 记录比对：计划在创建后被改动、attempt
    不是 dispatched 阶段或不存在 → 抛 ``PrepAttemptConflict``（拒绝下发而非静默跳过）。
    """
    from apps.ui_auto.services import recorder_service

    state = _fresh_prep_state(session)
    attempt_id = state.get('attempt_id')
    if not attempt_id:
        raise PrepAttemptConflict('会话未创建可下发的 Agent 前置 attempt')
    if state.get('execution') != prep_attempt.EXECUTION_AGENT:
        raise PrepAttemptConflict('前置 attempt 执行位置不是 Agent')
    if state.get('internal_phase') != prep_attempt.PHASE_DISPATCHED:
        raise PrepAttemptConflict(
            f'前置 attempt 阶段为 {state.get("internal_phase")}，不重复下发计划')
    fingerprint = state.get('plan_fingerprint')
    plan = recorder_service.RecordSessionService().build_pre_chain_plan(
        session, attempt_id=attempt_id, deadline_at=state.get('deadline_at'))
    try:
        # 计划在创建后被改动（含 tag_html/定位/扩展字段）→ 指纹不符，拒绝下发
        prep_attempt.validate_plan(plan, fingerprint=fingerprint)
    except prep_attempt.PrepPlanInvalid as e:
        raise PrepAttemptConflict(
            f'前置计划已变更，拒绝下发（需以新 attempt 整链重试）: {e}') from e
    payload = {
        'attempt_id': attempt_id,
        'plan_fingerprint': fingerprint,
        'deadline_at': state.get('deadline_at'),
        'entries': plan['entries'],
        'host': plan['host'],
        'viewport': plan['viewport'],
        'ignore_https_errors': plan['ignore_https_errors'],
        'estimated_ms': plan['estimated_ms'],
        'timeout_seconds': plan['timeout_seconds'],
    }
    storage_state = (plan.get('auth') or {}).get('storage_state')
    if storage_state:
        payload['storage_state'] = storage_state
    # 多前置可对同名键配置不同真实值：同名冲突以「键#n」保留全部值，不静默覆盖
    # （步骤渲染以条目级 entries[*].secrets 为准，本键仅作汇总/脱敏参考）
    secrets = {}
    for entry in plan['entries']:
        for key, value in (entry.get('secrets') or {}).items():
            if key not in secrets:
                secrets[key] = value
                continue
            if secrets[key] == value:
                continue
            index = 1
            while f'{key}#{index}' in secrets:
                index += 1
            secrets[f'{key}#{index}'] = value
    if secrets:
        payload['secrets'] = secrets
    return payload


def ensure_agent_attempt(session) -> dict:
    """下发前创建/复用当前 Agent attempt（web 进程负责创建，DB 为事实源）。

    同一 attempt 已处于 dispatched 阶段时幂等返回（重复提交不重建计划、不重跑）；
    创建竞争失败或已有未收口 attempt → ``PrepAttemptConflict``。
    """
    from apps.ui_auto.services import recorder_service

    state = _fresh_prep_state(session)
    if (state.get('attempt_id')
            and state.get('execution') == prep_attempt.EXECUTION_AGENT
            and state.get('internal_phase') == prep_attempt.PHASE_DISPATCHED
            and not state.get('cancel_reason')):
        return build_pre_chain_payload(session)
    plan = recorder_service.RecordSessionService().build_pre_chain_plan(session)
    fingerprint = prep_attempt.plan_fingerprint(plan)
    prep_attempt.validate_plan(plan, fingerprint=fingerprint)
    attempt = prep_attempt.create_attempt(
        session.id, plan_fingerprint=fingerprint,
        deadline_at=timezone.now() + timedelta(seconds=plan['timeout_seconds']),
        total=len(plan['entries']), estimated_ms=plan['estimated_ms'],
        execution=prep_attempt.EXECUTION_AGENT, agent_id=session.agent_id,
        secrets=[entry.get('secrets') for entry in plan['entries']])
    if attempt is None:
        raise PrepAttemptConflict('前置 attempt 创建竞争失败或存在未收口 attempt')
    session.prep_state = attempt
    logger.info(f'Agent 前置 attempt 已创建: session={session.id}, '
                f'attempt={attempt["attempt_id"]}, entries={len(plan["entries"])}')
    return build_pre_chain_payload(session)


def retry_prep_attempt(session) -> dict:
    """显式整链重试数据服务（WP5 入口整合用）：清理与占用都释放后才建新 attempt。

    与 ``ensure_agent_attempt`` 的区别：只接受 ``prep_failed`` 且上一 attempt 已
    ``cleanup_state=cleaned/lost``、Agent 无残留映射；否则 ``PrepAttemptConflict``。
    新 attempt 用新 ID、清空旧链变量，旧回执/旧变量不得混入。
    """
    from apps.ui_auto.services import recorder_service

    if not session.pre_cases:
        raise PrepAttemptConflict('会话未声明前置用例，不可重试前置 attempt')
    state = _fresh_prep_state(session)
    if state.get('attempt_id') and not prep_attempt.attempt_released(state):
        raise PrepAttemptConflict('上一前置 attempt 清理未完成，暂不可重试')
    agent_id = state.get('agent_id') or session.agent_id
    if agent_id and agent_channel.occupied_session_id(agent_id) is not None:
        raise PrepAttemptConflict('Agent 仍被会话占用，暂不可重试')
    plan = recorder_service.RecordSessionService().build_pre_chain_plan(session)
    fingerprint = prep_attempt.plan_fingerprint(plan)
    prep_attempt.validate_plan(plan, fingerprint=fingerprint)
    attempt = prep_attempt.retry_attempt(
        session.id, plan_fingerprint=fingerprint,
        deadline_at=timezone.now() + timedelta(seconds=plan['timeout_seconds']),
        total=len(plan['entries']), estimated_ms=plan['estimated_ms'],
        execution=prep_attempt.EXECUTION_AGENT, agent_id=agent_id,
        secrets=[entry.get('secrets') for entry in plan['entries']])
    if attempt is None:
        raise PrepAttemptConflict('前置 attempt 重试竞争失败（状态/清理已变更）')
    session.prep_state = attempt
    logger.info(f'Agent 前置 attempt 已重试: session={session.id}, '
                f'attempt={attempt["attempt_id"]}')
    return build_pre_chain_payload(session)


def send_execute_action(agent, session_id, action, timeout=None) -> int:
    """统一下发 execute_action：upload/download 自动使用文件动作长超时。

    #96 偏差 4：批量拾取与未来 debug/Agent 执行共用同一入口，避免下发超时口径散落。
    返回 request_seq；通道不可用抛 ``agent_channel.ChannelUnavailable``。
    """
    if not isinstance(action, dict):
        raise ValueError('action 必须是 dict')
    if timeout is None:
        if action.get('action') in ('upload', 'download'):
            timeout = int(getattr(settings, 'AGENT_FILE_ACTION_TIMEOUT', 300))
        else:
            timeout = DEFAULT_ACTION_TIMEOUT
    return agent_channel.send_command(agent.id, 'execute_action', {
        'session_id': session_id,
        'action': action,
        'timeout': int(timeout),
    })


def start_agent_session(agent, session, dispatch: bool = True) -> dict:
    """API-7 会话下发：原子抢占映射 → 写 session.agent → 下发 start_session。

    返回 {session_id, agent_id, request_seq}；忙/离线/通道不可用分别抛
    AgentSessionBusy / AgentOffline / AgentChannelUnavailable。
    """
    if agent.status not in ('online', 'busy'):
        raise AgentOffline('Agent 当前离线，无法下发会话')
    existing = agent_channel.occupied_session_id(agent.id)
    if existing == session.id:
        # 重复提交幂等：映射已属本会话，直接返回既有分配（不重复下发指令）
        RecordSession.objects.filter(pk=session.pk).update(agent=agent)
        session.agent = agent
        _set_agent_status(agent, 'busy')
        logger.info(f'会话已由该 Agent 占用（幂等返回）: session={session.id}, agent={agent.id}')
        return {'session_id': session.id, 'agent_id': agent.id,
                'request_seq': None, 'reused': True}
    acquired = agent_channel.acquire_session_map(agent.id, session.id)
    if acquired is None:
        raise AgentChannelUnavailable('Redis 不可用，暂无法分配会话')
    if not acquired:
        name = occupying_session_name(agent.id)
        raise AgentSessionBusy(f'该设备正被 {name} 占用' if name else '该设备正被占用')

    request_seq = None
    if dispatch:
        # 派发未就绪看门狗：ready 到达（mark_session_ready）即清；超时由扫描收口
        agent_channel.mark_dispatch_pending(session.id)
        try:
            # WP2：带前置的 Agent 会话先建当前 attempt（web 创建、DB 为事实源），
            # 再按 attempt 的不可变计划组装 config.pre_chain
            if session.pre_cases:
                ensure_agent_attempt(session)
            config = build_session_config(session)
        except Exception:
            agent_channel.clear_dispatch_pending(session.id)
            agent_channel.release_session_map(agent.id, session.id)
            raise
        try:
            request_seq = agent_channel.send_command(
                agent.id, 'start_session', {
                    'session_id': session.id,
                    'config': config,
                })
        except agent_channel.ChannelUnavailable as e:
            agent_channel.clear_dispatch_pending(session.id)
            agent_channel.release_session_map(agent.id, session.id)
            raise AgentChannelUnavailable(str(e)) from e

    RecordSession.objects.filter(pk=session.pk).update(agent=agent)
    session.agent = agent
    _set_agent_status(agent, 'busy')
    logger.info(f'会话已下发 Agent: session={session.id}, agent={agent.id}, '
                f'request_seq={request_seq}')
    return {'session_id': session.id, 'agent_id': agent.id, 'request_seq': request_seq}


# 会话终止来源 → (cancel_reason, 错误分类, 脱敏文案)
_PREP_STOP_REASONS = {
    'stopped': ('cancelled', 'cancelled', '用户中止前置预备'),
    'user_stop': ('cancelled', 'cancelled', '用户中止前置预备'),
    'browser_crashed': ('failed', 'browser_lost', '浏览器会话中断，前置未完成'),
    'agent_refused': ('failed', 'protocol', 'Agent 未能启动前置会话'),
    'agent_offline': ('failed', 'browser_lost', 'Agent 离线，前置现场不可恢复'),
    'agent_no_ready': ('failed', 'browser_lost', 'Agent 派发未就绪'),
}


def has_live_agent_attempt(session_or_state) -> bool:
    """是否存在未收口的 Agent 前置 attempt（停止/崩溃不得直接释放）。"""
    state = prep_attempt.state_of(session_or_state)
    return bool(state.get('attempt_id')
                and state.get('execution') == prep_attempt.EXECUTION_AGENT
                and state.get('internal_phase') != prep_attempt.PHASE_FINISHED)


def _close_prep_attempt_for_stop(session, reason: str) -> dict | None:
    """停止/崩溃/拒绝收口：只做取消+失败留痕，不释放映射、不写 stopped。

    结果（是否成功执行）与清理（映射释放）分离：释放只能由 ``prep_ack`` 的
    cleaned/lost 或截止/丢失扫描完成，避免浏览器仍存活时被别的 kind 抢占。
    """
    state = prep_attempt.state_of(session)
    attempt_id = state.get('attempt_id')
    if not attempt_id:
        return None
    cancel_reason, category, message = _PREP_STOP_REASONS.get(
        reason, ('failed', 'protocol', '前置会话已终止'))
    error = {'code': f'prep_stop_{reason}', 'category': category,
             'message': message}
    marked = prep_attempt.record_failure(
        session.id, attempt_id=attempt_id,
        legacy={'error': prep_protocol.prepare_state_error(error)},
        cancel_reason=cancel_reason)
    if marked is None:
        logger.warning(f'前置 attempt 停止收口未生效（旧 attempt/已收口/状态不允许）: '
                       f'session={session.id}, attempt={attempt_id}, reason={reason}')
        return None
    agent_channel.clear_dispatch_pending(session.id)
    logger.warning(f'前置 attempt 进入清理协调（等待 prep_ack/丢失扫描）: '
                   f'session={session.id}, attempt={attempt_id}, reason={reason}')
    return marked


def _finalize_stop_after_prep_closed(session, status: str) -> bool:
    """前置已收口后的普通停止：条件写终态，仍无未收口 attempt 才算停止成立。

    停止与 ready 并发时，``_close_prep_attempt_for_stop`` 的条件写可能输给
    ``mark_recording``（attempt 已 finished 且会话已 recording），此时停止请求不能
    就此放弃，也不能无条件倒写。这里重读事实源，只把「status + attempt + version」
    仍与重读值一致的会话写成终态；并发整链重试新建 attempt、或另一路径把状态改成
    prep_failed 等（0 行）时返回 False，调用方不得释放占用、不得伪造 stopped。
    """
    for _ in range(2):
        row = (RecordSession.objects.filter(pk=session.pk)
               .values('status', 'prep_state').first())
        if row is None:
            return False
        state = prep_attempt.state_of(row['prep_state'])
        if has_live_agent_attempt(state):
            return False
        if not status or row['status'] == status:
            return True
        filters = {'id': session.pk, 'status': row['status']}
        attempt_id = state.get('attempt_id')
        if attempt_id:
            filters['prep_state__attempt_id'] = attempt_id
            if isinstance(state.get('version'), int):
                filters['prep_state__version'] = state['version']
        else:
            filters['prep_state__attempt_id__isnull'] = True
        if RecordSession.objects.filter(**filters).update(
                status=status, updated_at=timezone.now()):
            return True
    return False


def finish_agent_session(agent, session_id: int, status: str = 'stopped',
                         reset_agent_status: bool = True, reason: str = None,
                         outcome: dict = None):
    """会话终止 DB 收口（session_closed / browser_crashed / stop）：释放映射 + 置状态。

    返回被收口的会话 id；会话不存在或非本 Agent 返回 None。
    ``reset_agent_status=False`` 供离线/未就绪扫描使用：置状态会把刚判离线的 Agent
    翻回 online，此时只收口会话本身。
    ``outcome``（可选 dict）回填 ``deferred=True``：会话上有未收口的 Agent 前置
    attempt 时只做取消/失败收口（cleanup_pending），不释放映射、不写 stopped，须等
    ``prep_ack`` cleaned/lost 或截止/丢失扫描后才释放。
    「先判活再收口」与 ready 的 ``mark_recording`` 存在竞争：收口条件写输给 ready
    （attempt 已 finished）时重读事实源，已无未收口 attempt 就继续普通停止，
    仍有 live attempt 才 deferred。
    Channel 广播由调用方（异步 Consumer / 同步 REST）自行完成。
    """
    session = (RecordSession.objects
               .filter(id=session_id, agent_id=agent.id, project_id=agent.project_id)
               .first())
    if session is None:
        return None
    if has_live_agent_attempt(session):
        if _close_prep_attempt_for_stop(
                session, reason or status or 'stopped') is not None:
            if outcome is not None:
                outcome['deferred'] = True
            return session.id
        # 收口失败可能是 ready 抢先置 finished（或清理回执/推进竞争）：重读后无
        # 未收口 attempt 就按普通停止收口，不再把会话卡在 recording 且不释放映射。
        session.refresh_from_db()
        if has_live_agent_attempt(session):
            if outcome is not None:
                outcome['deferred'] = True
            return session.id
    if not _finalize_stop_after_prep_closed(session, status):
        # 停止期间已有新 attempt（整链重试）或状态被改写：保留映射让回执/扫描收口
        logger.warning(f'会话停止条件写未生效（attempt/状态已并发变更）: '
                       f'session={session.id}, status={status}')
        if outcome is not None:
            outcome['deferred'] = True
        return session.id
    agent_channel.release_session_map(agent.id, session_id)
    agent_channel.clear_dispatch_pending(session_id)
    if reset_agent_status:
        _set_agent_status(agent, 'online' if agent.token_hash else 'offline', notify=False)
    if outcome is not None:
        outcome['deferred'] = False
    return session.id


def stop_agent_session(session) -> bool:
    """停止 Agent 会话（REST 停止/删除路径）：前置走取消协调，recording 普通停止。

    未收口的 Agent 前置 attempt：只下发带 attempt 的 stop_session + 条件写取消
    （prep_failed/cleanup_pending），映射保留到 prep_ack 或丢失扫描；不得直接
    status=stopped 释放映射（否则浏览器现场仍存活却可被别的 kind 抢占）。
    取消与 ready 并发时取消条件写可能输给 ``mark_recording``：此时重读确认已无未收口
    attempt 后转为普通停止（补发不带 attempt 的 stop_session 再收口），不把会话卡在
    recording。
    """
    agent_id = session.agent_id
    if not agent_id:
        return False
    if has_live_agent_attempt(_fresh_prep_state(session)):
        out = cancel_agent_prep(session, reason='cancelled')
        if out is not None:
            logger.info(f'前置会话停止请求已受理（等待清理回执）: session={session.id}, '
                        f'cancelled={bool(out.get("cancelled"))}')
            return True
        if has_live_agent_attempt(_fresh_prep_state(session)):
            logger.warning(f'前置取消条件写未生效（attempt 仍存活）: session={session.id}')
            return True
        logger.info(f'前置 attempt 已并发收口，转为普通停止: session={session.id}')
    try:
        agent_channel.send_command(agent_id, 'stop_session', {'session_id': session.id})
    except agent_channel.ChannelUnavailable as e:
        logger.warning(f'stop_session 下发失败（仍按停止收口）: session={session.id}, error={e}')
    outcome = {}
    agent = Agent.objects.filter(pk=agent_id).first()
    if agent is not None:
        finish_agent_session(agent, session.id, status='stopped', outcome=outcome)
        broadcast_agent_status(agent)
    else:
        agent_channel.release_session_map(agent_id, session.id)
        RecordSession.objects.filter(pk=session.pk).update(status='stopped')
    session.refresh_from_db()
    if outcome.get('deferred'):
        # 停止期间 attempt 又被推进/清理协调中：不广播「会话已关闭」
        return True
    agent_channel.broadcast(
        agent_channel.record_group(session.id), 'session_closed',
        {'session_id': session.id, 'reason': 'stopped'})
    return True


def persist_agent_step(agent, session_id: int, step: dict):
    """session_step 落库：校验会话归属该 Agent（项目隔离）→ RecordSessionService 落库。

    返回广播载荷 dict（含 step_seq）；会话不存在/非本 Agent/步骤被去重丢弃时返回 None。
    """
    session = (RecordSession.objects
               .filter(id=session_id, agent_id=agent.id, project_id=agent.project_id)
               .first())
    if session is None:
        logger.warning(f'丢弃非本 Agent 的会话步骤: agent={agent.id}, session={session_id}')
        return None
    # 步骤活动同时续期双键，避免长会话先于 session:{sid} 过期 agent:{id}:session。
    agent_channel.touch_session_map(agent.id, session_id)
    created = _session_service().save_agent_step(session_id, step)
    if created is None:
        return None
    return {
        'session_id': session_id,
        'step_seq': created.seq,
        'step': {
            'id': created.id,
            'seq': created.seq,
            'action': created.action,
            'label': created.label,
            'method': created.method,
            'value': created.value,
            'input_value': created.input_value,
            'elem_index': created.elem_index,
            'extra': created.extra or {},
            'locators': created.locators or [],
        },
    }


def mark_session_ready(agent, session_id: int, notify: bool = True):
    """session_ready：续期映射 + 清派发标记 + Agent 置忙 + 刷新心跳；会话不存在返回 None。"""
    session = (RecordSession.objects
               .filter(id=session_id, agent_id=agent.id, project_id=agent.project_id)
               .first())
    if session is None:
        return None
    agent_channel.touch_session_map(agent.id, session_id)
    # session_ready 与断线重连（session_state active）同走此处：一处覆盖两条路径
    agent_channel.clear_dispatch_pending(session_id)
    touch_agent_heartbeat(agent, busy=True)
    if notify:
        broadcast_agent_status(agent)
    return session


def scan_offline_agents(now=None) -> list:
    """心跳超时扫描（L-2）：online/busy 且心跳超 AGENT_OFFLINE_AFTER 的 Agent 置 offline + 广播。

    由 APScheduler 每 30s 调用；返回本次置离线的 agent id 列表。
    """
    cutoff = (now or timezone.now()) - timedelta(
        seconds=int(getattr(settings, 'AGENT_OFFLINE_AFTER', 90)))
    stale = Agent.objects.filter(
        Q(status__in=['online', 'busy'])
        & (Q(last_heartbeat_at__isnull=True) | Q(last_heartbeat_at__lt=cutoff)))
    offline_ids = []
    for agent in stale:
        # 条件写：扫描到写库之间若刚收到心跳，不把在线 Agent 误置离线。
        updated = (Agent.objects
                   .filter(pk=agent.pk, status__in=['online', 'busy'])
                   .filter(Q(last_heartbeat_at__isnull=True)
                           | Q(last_heartbeat_at__lt=cutoff))
                   .update(status='offline'))
        if not updated:
            continue
        agent.status = 'offline'
        broadcast_agent_status(agent)
        # P1：占用会话随 Agent 离线一并收口；reset_agent_status=False 防止刚判离线的
        # Agent 被 finish_agent_session 置回 online。
        # WP2：只收口 recording；preparing 的前置 attempt 在截止前保留占用等待重连，
        # 由 scan_prep_attempts 按数据库 deadline 收口（离线不得误收为 stopped）。
        for session in RecordSession.objects.filter(agent_id=agent.id, status='recording'):
            outcome = {}
            closed = finish_agent_session(agent, session.id, status='stopped',
                                          reset_agent_status=False, outcome=outcome)
            if closed is None or outcome.get('deferred'):
                continue
            agent_channel.broadcast(
                agent_channel.record_group(session.id), 'session_closed',
                {'session_id': session.id, 'reason': 'agent_offline'})
            logger.warning(f'Agent 离线收口占用会话: agent={agent.id}, session={session.id}')
        # US-SUITE-03：批量拾取会话不落 RecordSession，离线时单独暂停（保留已拾取、可续跑）
        try:
            from apps.ui_auto.services import batch_pick_service
            batch_pick_service.on_agent_offline(agent)
        except Exception:  # noqa: BLE001 拾取收口失败不阻断离线扫描
            logger.exception(f'批量拾取任务离线收口失败: agent={agent.id}')
        # #100：repick/捕获的 Agent 人工会话同样不落 RecordSession，离线按各自口径收口
        try:
            from apps.ui_auto.repick_views import repick_service
            repick_service.on_agent_offline(agent)
        except Exception:  # noqa: BLE001 同上
            logger.exception(f'repick 会话离线收口失败: agent={agent.id}')
        try:
            from apps.ui_auto.auth_views import auth_service
            auth_service.on_agent_offline(agent)
        except Exception:  # noqa: BLE001 同上
            logger.exception(f'捕获会话离线收口失败: agent={agent.id}')
        offline_ids.append(agent.id)
    if offline_ids:
        logger.info(f'Agent 心跳超时置离线: {offline_ids}')
    return offline_ids


def scan_stuck_dispatches(now=None) -> list:
    """派发未就绪看门狗（P1）：派发后超 AGENT_READY_TIMEOUT 秒仍无 ready 的会话收口。

    仅看仍 recording 且已绑定 Agent 的会话；由 APScheduler 每轮离线扫描后调用，
    返回本次被收口的 session id 列表。收口时不重置 Agent 状态（离线判定以心跳为准）。

    WP3：带前置 attempt 且未收口（dispatched/running/succeeded_pending_arm/arming/
    cleanup_pending）的会话一律跳过——长前置的存活与收口由 attempt 截止时间负责，
    30s「派发未就绪」看门狗不得把合法执行中的前置误收口。
    """
    timeout = int(getattr(settings, 'AGENT_READY_TIMEOUT', 30))
    current = int((now or timezone.now()).timestamp())
    closed_ids = []
    sessions = (RecordSession.objects
                .filter(status='recording', agent__isnull=False)
                .select_related('agent'))
    for session in sessions:
        pending_at = agent_channel.read_dispatch_pending(session.id)
        if pending_at is None or current - pending_at < timeout:
            continue
        state = prep_attempt.state_of(session)
        if (state.get('attempt_id')
                and state.get('internal_phase') != prep_attempt.PHASE_FINISHED):
            continue
        agent = session.agent
        outcome = {}
        closed = finish_agent_session(agent, session.id, status='stopped',
                                      reset_agent_status=False, outcome=outcome)
        if closed is None or outcome.get('deferred'):
            continue
        agent_channel.broadcast(
            agent_channel.record_group(session.id), 'session_closed',
            {'session_id': session.id, 'reason': 'agent_no_ready'})
        logger.warning(f'Agent 派发未就绪超时，收口会话: agent={agent.id}, '
                       f'session={session.id}, pending_at={pending_at}')
        closed_ids.append(session.id)
    if closed_ids:
        logger.info(f'Agent 派发未就绪扫描完成: 收口 {len(closed_ids)} 个会话')
    return closed_ids


def _scan_resend_arm(session, attempt_id, phase) -> None:
    """截止前的 arm 补发（扫描兜底）：arm 指令丢失/通道抖动时不永久卡 preparing。

    只对在线 Agent 且仍处于 pending_arm/arming 的 attempt 补发；客户端 arm 幂等。
    任何失败只告警，不影响扫描主流程。
    """
    if phase not in (prep_attempt.PHASE_SUCCEEDED_PENDING_ARM,
                     prep_attempt.PHASE_ARMING):
        return
    agent = session.agent
    if agent is None or agent.status == 'offline':
        return
    if session.status != 'preparing':
        return
    try:
        arm = prepare_arm(session.id, attempt_id)
        if not arm.get('armed'):
            return
        agent_channel.send_command(agent.id, 'arm_recorder', arm['payload'])
        logger.warning(f'扫描补发 arm_recorder: session={session.id}, '
                       f'attempt={attempt_id}, resend={arm.get("resend")}')
    except agent_channel.ChannelUnavailable as e:
        logger.warning(f'扫描补发 arm 失败（仅告警）: session={session.id}, error={e}')
    except Exception as e:  # noqa: BLE001 扫描不因单个会话异常中断
        logger.warning(f'扫描补发 arm 异常（仅告警）: session={session.id}, error={e}')


def _scan_request_stop(agent, session, attempt_id, reason) -> None:
    """标 lost 前的在线清理要求；失败只告警（随后仍按 lost 释放）。"""
    try:
        agent_channel.send_command(agent.id, 'stop_session', {
            'session_id': session.id, 'attempt_id': attempt_id, 'reason': reason})
    except agent_channel.ChannelUnavailable as e:
        logger.warning(f'清理要求下发失败（仍按 lost 收口）: session={session.id}, error={e}')
    except Exception as e:  # noqa: BLE001 同上
        logger.warning(f'清理要求下发异常（仍按 lost 收口）: session={session.id}, error={e}')


def _release_prep_occupancy(session) -> None:
    """attempt 收口后释放活跃占用（映射/派发标记）；不伪造会话终态或广播关闭。

    只有「本会话确为当前占用」且释放后无其它占用时才把 Agent 恢复 online，避免把
    正在其它 kind 会话中忙碌的 Agent 误置在线，也避免每轮扫描重复写状态。
    """
    agent = session.agent
    if agent is not None:
        occupied = agent_channel.occupied_session_id(agent.id)
        agent_channel.release_session_map(agent.id, session.id)
        if (occupied == session.id and agent.token_hash
                and agent.status != 'offline'
                and agent_channel.occupied_session_id(agent.id) is None):
            _set_agent_status(agent, 'online', notify=False)
    agent_channel.clear_dispatch_pending(session.id)


def release_session_occupancy(session) -> None:
    """删除/收口前幂等释放本会话的活跃占用（幂等补释放，不写会话终态）。

    删除路径专用：会话行一旦删掉，后续 prep_ack/扫描都找不到归属，无法再释放映射。
    因此只有 attempt 已收口（cleaned/lost/已开录）才允许调用。
    """
    _release_prep_occupancy(session)


def request_prep_cleanup_stop(session) -> bool:
    """清理协调中的显式停止要求：重发带 attempt 的 ``stop_session``。

    只下发停止，不做条件写、不释放映射、不改会话状态；Agent 侧对已清理/旧 attempt
    的 stop 幂等忽略。通道不可用只告警（仍由截止/丢失扫描收口），返回是否送达。
    """
    state = prep_attempt.state_of(session)
    attempt_id = state.get('attempt_id')
    if not attempt_id or session.agent_id is None:
        return False
    try:
        agent_channel.send_command(session.agent_id, 'stop_session', {
            'session_id': session.id, 'attempt_id': attempt_id,
            'reason': state.get('cancel_reason') or 'cancelled'})
    except agent_channel.ChannelUnavailable as e:
        logger.warning(f'清理停止要求下发失败（等待截止/丢失扫描）: '
                       f'session={session.id}, error={e}')
        return False
    logger.info(f'已重发前置清理停止要求: session={session.id}, attempt={attempt_id}')
    return True


def scan_prep_attempts(now=None) -> list:
    """前置 attempt 截止/清理扫描（不永久等 prep_ack，也不因状态被改而漏扫）。

    - 覆盖 preparing/prep_failed/stopped：停止/崩溃路径先把状态改掉也不能让未清理
      attempt 永久遗留；
    - 截止前：保留 attempt 与同一 Agent 占用，等待重连（合法断线不得提前释放）；
    - 截止后：当前 attempt 条件写取消（reason=timeout）进入 cleanup_pending，会话
      ``prep_failed``，迟到成功/arm 失效；
    - 清理：在线 Agent 在「截止 + AGENT_PREP_CLEANUP_GRACE」内可回 ``prep_ack(cleaned)``；
      离线或宽限过期 → 扫描条件写 ``cleanup_state=lost`` 并释放映射。``lost`` 表示本机
      现场不可恢复，不表示浏览器已被正常关闭；
    - 本地 attempt：由 worker 自身在退出时标记 cleaned/lost，扫描只在「截止 + 宽限」
      之后兜底无主 attempt 为 lost（不抢写仍在执行的本地 worker）。

    返回本轮被收口（进入清理或标记 lost）的 session id；DB 是唯一事实源。
    """
    grace = int(getattr(settings, 'AGENT_PREP_CLEANUP_GRACE', 60))
    current = now or timezone.now()
    settled = []
    # 含 stopped：停止/崩溃路径可能先把会话置过 stopped，未清理 attempt 不得永久漏扫
    sessions = (RecordSession.objects
                .filter(status__in=('preparing', 'prep_failed', 'stopped'))
                .select_related('agent'))
    for session in sessions:
        state = prep_attempt.state_of(session)
        execution = state.get('execution')
        if execution not in (prep_attempt.EXECUTION_AGENT,
                             prep_attempt.EXECUTION_LOCAL):
            continue
        attempt_id = state.get('attempt_id')
        if not attempt_id:
            continue
        deadline = prep_attempt.deadline_of(state)
        if deadline is None:
            continue
        phase = state.get('internal_phase')
        if phase == prep_attempt.PHASE_FINISHED:
            if state.get('cleanup_state') in prep_attempt.CLEANUP_STATES:
                _release_prep_occupancy(session)  # 幂等补释放残留映射
            continue
        if current < deadline:
            if execution == prep_attempt.EXECUTION_AGENT:
                _scan_resend_arm(session, attempt_id, phase)
            continue  # 截止前保留 attempt 与占用，等待重连/继续执行
        if execution == prep_attempt.EXECUTION_LOCAL and \
                current < deadline + timedelta(seconds=grace):
            # 本地 worker 在截止点自行失败并标记 cleaned/lost：宽限内不抢写
            continue
        if phase != prep_attempt.PHASE_CLEANUP_PENDING:
            cancelled = prep_attempt.cancel_attempt(
                session.id, attempt_id, reason='timeout', require_expired=True,
                now=current)
            if cancelled is None:
                continue
            session.prep_state = cancelled
            phase = cancelled.get('internal_phase')
            settled.append(session.id)
            logger.warning(f'前置 attempt 超过截止时间，进入失败清理: '
                           f'session={session.id}, attempt={attempt_id}')
        if phase != prep_attempt.PHASE_CLEANUP_PENDING:
            continue
        agent = session.agent
        if execution == prep_attempt.EXECUTION_LOCAL:
            # 本地执行方由 worker 自身在退出时标记 cleaned/lost；扫描只兜底「无主」attempt
            offline = True
        else:
            offline = agent is None or agent.status == 'offline'
        cleanup_deadline = deadline + timedelta(seconds=grace)
        if not offline and current < cleanup_deadline:
            continue  # 在线 Agent 仍可在宽限内回报 prep_ack(cleaned)
        if not offline and agent is not None:
            # 标 lost 前要求本机清理；失败仍按 lost 释放，但不谎称浏览器已正常关闭
            _scan_request_stop(
                agent, session, attempt_id,
                prep_attempt.state_of(session).get('cancel_reason') or 'timeout')
        marked = prep_attempt.mark_cleanup(
            session.id, attempt_id, prep_attempt.CLEANUP_LOST)
        if marked is None:
            continue
        _release_prep_occupancy(session)
        if session.id not in settled:
            settled.append(session.id)
        logger.warning(f'前置 attempt 标记 lost 并释放映射: session={session.id}, '
                       f'attempt={attempt_id}, execution={execution}, offline={offline}')
    if settled:
        logger.info(f'前置 attempt 扫描完成: 收口 {len(settled)} 个会话')
    return settled


# ---------------- WP3：前置 WS 上行协议协调 ----------------
# 口径：上行消息先过 ``prep_protocol``（字段白名单/类型/脱敏），再按「会话 + 当前
# attempt + 阶段」在 DB 条件写；本模块只写状态与准备下行载荷，通道发送由 Consumer
# 在事件循环内完成（arm/stop 失败可回滚，不越过门禁直接 recording）。


def _prep_owned_session(agent, session_id):
    """前置消息的归属校验：跨项目/错误 Agent/不存在一律按权限拒绝（不回显细节）。"""
    session = (RecordSession.objects
               .filter(id=session_id, agent_id=agent.id,
                       project_id=agent.project_id)
               .select_related('agent')
               .first())
    if session is None:
        raise prep_protocol.PrepProtocolRejected(
            'session_not_found', '会话不存在或不属于该 Agent', 'permission')
    return session


def _prep_state_or_reject(session, payload, *, require_fingerprint=False) -> dict:
    """当前 attempt 身份校验：无 attempt/旧 attempt/指纹不符一律拒绝。"""
    state = prep_attempt.state_of(session)
    current = state.get('attempt_id')
    if not current or state.get('execution') != prep_attempt.EXECUTION_AGENT:
        raise prep_protocol.PrepProtocolRejected(
            'attempt_not_found', '该会话没有正在执行的前置 attempt', 'protocol')
    if prep_protocol.attempt_id_of(payload) != current:
        raise prep_protocol.PrepProtocolRejected(
            'attempt_mismatch', '前置 attempt 不是当前有效 attempt', 'protocol')
    if require_fingerprint:
        expected = state.get('plan_fingerprint')
        if (not isinstance(expected, str)
                or prep_protocol.plan_fingerprint_of(payload) != expected):
            raise prep_protocol.PrepProtocolRejected(
                'fingerprint_mismatch', '前置计划指纹与当前 attempt 不一致', 'protocol')
    return state


def has_live_prep_attempt(agent, session_id: int) -> bool:
    """会话是否存在未收口的 Agent 前置 attempt（ready/state 门禁用）。"""
    row = (RecordSession.objects
           .filter(id=session_id, agent_id=agent.id,
                   project_id=agent.project_id)
           .values('prep_state').first()) or {}
    state = prep_attempt.state_of(row.get('prep_state'))
    return bool(state.get('attempt_id')
                and state.get('execution') == prep_attempt.EXECUTION_AGENT
                and state.get('internal_phase') != prep_attempt.PHASE_FINISHED)


def trusted_pre_chain_materials(session, state) -> tuple:
    """可信敏感集合与脱敏值：只认 attempt 创建时保存的安全指纹材料。

    返回 ``(SecretMaterial | None, redaction_values)``。``None`` 表示无法证明「当前
    计划 secrets == 下发时 secrets」（来源被改、材料缺失）→ 调用方必须 fail-closed
    不提交变量。脱敏值在漂移时仍用当前计划的值（脱敏只会更严，不会放宽校验）。
    """
    from apps.ui_auto.services import recorder_service

    plan = recorder_service.RecordSessionService().build_pre_chain_plan(session)
    material = prep_attempt.SecretMaterial(
        [entry.get('secrets') for entry in plan.get('entries') or []])
    redaction = prep_protocol.redaction_values(
        [material.values, (plan.get('auth') or {}).get('storage_state')])
    stored_digests = prep_attempt.state_of(state).get('secret_digests')
    if not isinstance(stored_digests, list):
        logger.warning(f'前置 attempt 缺少敏感材料摘要，变量不提交: session={session.id}')
        return None, redaction
    if sorted(material.digests()) != sorted(str(item) for item in stored_digests):
        logger.warning(f'前置计划 secrets 与下发时不一致，变量不提交: '
                       f'session={session.id}, attempt={prep_attempt.state_of(state).get("attempt_id")}')
        return None, redaction
    return material, redaction


def prepare_arm(session_id: int, attempt_id: str) -> dict:
    """arm 门禁：当前 attempt + 成功待 arm（或已 arming）+ 未取消 + 截止前。

    返回 ``{'armed': True, 'payload': {...}, 'resend': bool}`` 或
    ``{'armed': False, 'reason': code}``；通道下发由调用方完成，失败用 ``revert_arm``。
    ``arming`` 阶段允许幂等补发（arm 指令丢失/断线重连后补发，不重复执行前置）。
    """
    session = RecordSession.objects.filter(id=session_id).first()
    if session is None:
        return {'armed': False, 'reason': 'session_not_found'}
    state = prep_attempt.state_of(session)
    if state.get('attempt_id') != attempt_id:
        return {'armed': False, 'reason': 'attempt_mismatch'}
    if state.get('execution') != prep_attempt.EXECUTION_AGENT:
        return {'armed': False, 'reason': 'execution_mismatch'}
    if state.get('cancel_reason'):
        return {'armed': False, 'reason': 'cancelled'}
    if session.status not in prep_attempt.ACTIVE_STATUSES:
        return {'armed': False, 'reason': 'phase_conflict'}
    phase = state.get('internal_phase')
    if phase not in (prep_attempt.PHASE_SUCCEEDED_PENDING_ARM,
                     prep_attempt.PHASE_ARMING):
        return {'armed': False, 'reason': 'phase_conflict'}
    deadline = prep_attempt.deadline_of(state)
    if deadline is None or timezone.now() >= deadline:
        return {'armed': False, 'reason': 'deadline_expired'}
    payload = {'session_id': session_id, 'attempt_id': attempt_id}
    if phase == prep_attempt.PHASE_ARMING:
        return {'armed': True, 'payload': payload, 'resend': True}
    if prep_attempt.mark_arming(session_id, attempt_id) is None:
        return {'armed': False, 'reason': 'phase_conflict'}
    return {'armed': True, 'payload': payload, 'resend': False}


def revert_arm(session_id: int, attempt_id: str) -> bool:
    """arm 通道失败：arming 回滚为待 arm，允许后续结果/对账重试。"""
    return prep_attempt.revert_arming(session_id, attempt_id) is not None


def _prep_stop_payload(session_id, attempt_id, reason) -> dict:
    return {'session_id': session_id, 'attempt_id': attempt_id, 'reason': reason}


def _fail_prep_attempt(session, attempt_id, *, error, cancel_reason,
                       redaction=None) -> dict | None:
    """失败收口（cleanup_pending，不释放映射）：已 finished 的迟到失败不倒写。"""
    state = prep_attempt.state_of(session)
    if state.get('attempt_id') != attempt_id:
        return None
    phase = state.get('internal_phase')
    if phase == prep_attempt.PHASE_FINISHED:
        return None
    if phase == prep_attempt.PHASE_CLEANUP_PENDING:
        # 重复失败回执：不重写状态、不重复下发 stop，保留首次失败留痕
        return {'duplicate': True, 'state': state}
    marked = prep_attempt.record_failure(
        session.id, attempt_id=attempt_id,
        legacy={'error': prep_protocol.prepare_state_error(
            error, secrets=redaction)},
        cancel_reason=cancel_reason)
    if marked is None:
        return None
    return {'duplicate': False, 'state': marked}


def accept_prep_started(agent, payload) -> dict:
    """prep_started：只证明本机浏览器就绪（不开录）+ 撤销 30s ready 看门狗。"""
    prep_protocol.check_message('prep_started', payload)
    prep_protocol.request_seq_of(payload)
    session_id = prep_protocol.session_id_of(payload)
    if session_id is None:
        raise prep_protocol.PrepProtocolRejected(
            'invalid_payload', 'session_id 不合法', 'protocol')
    session = _prep_owned_session(agent, session_id)
    state = _prep_state_or_reject(session, payload, require_fingerprint=True)
    attempt_id = state['attempt_id']
    started = prep_attempt.mark_started(session.id, attempt_id)
    if started is None:
        raise prep_protocol.PrepProtocolRejected(
            'phase_conflict', '前置 attempt 当前阶段不接受 started', 'protocol')
    # 浏览器已就绪：长前置不得被 30s ready 看门狗误收口，改由 attempt 截止时间收口
    agent_channel.clear_dispatch_pending(session.id)
    agent_channel.touch_session_map(agent.id, session.id)
    touch_agent_heartbeat(agent, busy=True)
    return {'session_id': session.id, 'attempt_id': attempt_id,
            'phase': started.get('internal_phase')}


def accept_prep_progress(agent, payload) -> dict:
    """prep_progress：只接受当前 attempt 的递增序号（旧/重复/越界不倒退）。"""
    prep_protocol.check_message('prep_progress', payload)
    prep_protocol.request_seq_of(payload)
    session_id = prep_protocol.session_id_of(payload)
    if session_id is None:
        raise prep_protocol.PrepProtocolRejected(
            'invalid_payload', 'session_id 不合法', 'protocol')
    session = _prep_owned_session(agent, session_id)
    state = _prep_state_or_reject(session, payload)
    fields = prep_protocol.progress_of(payload)
    updated = prep_attempt.record_progress(
        session.id, state['attempt_id'], **fields)
    if updated is None:
        # 旧序号/重复/越界：保持现状（不回退、不报错），只记调试
        logger.debug(f'前置进度被忽略（序号未递增或越界）: session={session.id}, '
                     f'attempt={state["attempt_id"]}, seq={fields["progress_seq"]}')
        return {'session_id': session.id, 'attempt_id': state['attempt_id'],
                'changed': False}
    agent_channel.touch_session_map(agent.id, session.id)
    return {'session_id': session.id, 'attempt_id': state['attempt_id'],
            'changed': True, 'progress_seq': fields['progress_seq']}


def accept_prep_result(agent, payload) -> dict:
    """prep_result：成功暂存待 arm 并提交变量；失败进入清理协调；重复幂等。"""
    prep_protocol.check_message('prep_result', payload)
    prep_protocol.request_seq_of(payload)
    session_id = prep_protocol.session_id_of(payload)
    if session_id is None:
        raise prep_protocol.PrepProtocolRejected(
            'invalid_payload', 'session_id 不合法', 'protocol')
    session = _prep_owned_session(agent, session_id)
    state = _prep_state_or_reject(session, payload, require_fingerprint=True)
    attempt_id = state['attempt_id']
    ok = prep_protocol.ok_of(payload)

    if not ok:
        _, redaction = trusted_pre_chain_materials(session, state)
        error = prep_protocol.sanitize_prep_error(payload.get('error'),
                                                  secrets=redaction)
        cancel_reason = error['category'] if error['category'] in (
            'cancelled', 'timeout') else 'failed'
        failed = _fail_prep_attempt(session, attempt_id, error=error,
                                    cancel_reason=cancel_reason,
                                    redaction=redaction)
        if failed is None:
            logger.info(f'前置失败回执已失效（attempt 已收口或已切换）: '
                        f'session={session.id}, attempt={attempt_id}')
            return {'session_id': session.id, 'attempt_id': attempt_id,
                    'action': 'ignored'}
        if failed['duplicate']:
            return {'session_id': session.id, 'attempt_id': attempt_id,
                    'action': 'duplicate'}
        logger.warning(f'前置执行失败，等待本机清理回执: session={session.id}, '
                       f'attempt={attempt_id}, category={error["category"]}')
        return {'session_id': session.id, 'attempt_id': attempt_id,
                'action': 'failed',
                'stop': _prep_stop_payload(session.id, attempt_id, cancel_reason)}

    chain_vars = prep_protocol.chain_vars_of(payload)
    chain_secrets, redaction = trusted_pre_chain_materials(session, state)
    if chain_secrets is None:
        error = {'code': 'prep_secrets_unverified', 'category': 'sensitive_data',
                 'message': '无法核对本次下发计划的敏感值集合，变量不提交'}
        failed = _fail_prep_attempt(session, attempt_id, error=error,
                                    cancel_reason='sensitive_data',
                                    redaction=redaction)
        return {'session_id': session.id, 'attempt_id': attempt_id,
                'action': 'failed' if failed else 'ignored',
                'stop': (_prep_stop_payload(session.id, attempt_id, 'sensitive_data')
                         if failed and not failed['duplicate'] else None)}
    try:
        accepted = prep_attempt.accept_success(
            session.id, attempt_id, fingerprint=state['plan_fingerprint'],
            chain_vars=chain_vars, secrets=chain_secrets)
    except prep_attempt.PrepVariablesRejected as e:
        error = {'code': 'prep_variables_rejected', 'category': 'sensitive_data',
                 'message': f'前置变量未通过安全校验，未提交：{e}'}
        failed = _fail_prep_attempt(session, attempt_id, error=error,
                                    cancel_reason='sensitive_data',
                                    redaction=redaction)
        logger.warning(f'前置变量未通过安全校验，按失败收口: session={session.id}, '
                       f'attempt={attempt_id}')
        return {'session_id': session.id, 'attempt_id': attempt_id,
                'action': 'failed' if failed else 'ignored',
                'stop': (_prep_stop_payload(session.id, attempt_id, 'sensitive_data')
                         if failed and not failed['duplicate'] else None)}

    if accepted is None:
        return _prep_result_conflict(session, attempt_id)

    arm = prepare_arm(session.id, attempt_id)
    if not arm.get('armed'):
        logger.warning(f'前置成功但未下发 arm: session={session.id}, '
                       f'attempt={attempt_id}, reason={arm.get("reason")}')
        return {'session_id': session.id, 'attempt_id': attempt_id,
                'action': 'not_armed', 'reason': arm.get('reason')}
    logger.info(f'前置成功结果已接受，下发 arm: session={session.id}, '
                f'attempt={attempt_id}, vars={len(chain_vars)}')
    return {'session_id': session.id, 'attempt_id': attempt_id,
            'action': 'accepted', 'arm': arm['payload']}


def _prep_result_conflict(session, attempt_id) -> dict:
    """accept_success 未接受时的分流：重复结果幂等 / 已 arm / 截止与取消拒绝。"""
    row = (RecordSession.objects.filter(pk=session.pk)
           .values('status', 'prep_state').first()) or {}
    fresh = prep_attempt.state_of(row.get('prep_state'))
    status = row.get('status')
    if fresh.get('attempt_id') != attempt_id:
        raise prep_protocol.PrepProtocolRejected(
            'attempt_mismatch', '前置 attempt 不是当前有效 attempt', 'protocol')
    phase = fresh.get('internal_phase')
    if fresh.get('cancel_reason') and phase != prep_attempt.PHASE_FINISHED:
        raise prep_protocol.PrepProtocolRejected(
            'attempt_cancelled', '前置 attempt 已取消，成功结果不再接受', 'cancelled')
    if phase in (prep_attempt.PHASE_SUCCEEDED_PENDING_ARM,
                 prep_attempt.PHASE_ARMING):
        # 重复的成功结果：结果已接受但 arm 可能未送达 → 补发 arm（不重复写变量）
        arm = prepare_arm(session.id, attempt_id)
        logger.info(f'重复前置成功结果（幂等）: session={session.id}, '
                    f'attempt={attempt_id}, rearm={arm.get("armed")}, '
                    f'resend={arm.get("resend")}')
        return {'session_id': session.id, 'attempt_id': attempt_id,
                'action': 'duplicate', 'arm': arm.get('payload')}
    if phase == prep_attempt.PHASE_FINISHED:
        if status == 'recording':
            return {'session_id': session.id, 'attempt_id': attempt_id,
                    'action': 'duplicate'}
        raise prep_protocol.PrepProtocolRejected(
            'attempt_finished', '前置 attempt 已收口，结果不再接受', 'cancelled')
    deadline = prep_attempt.deadline_of(fresh)
    if deadline is None or timezone.now() < deadline:
        # 未过截止且阶段仍可接受 → 只可能是并发 CAS 竞争：不误判为超时
        logger.warning(f'前置成功结果写竞争失败（并发已改状态）: session={session.id}, '
                       f'attempt={attempt_id}, phase={phase}, status={status}')
        return {'session_id': session.id, 'attempt_id': attempt_id,
                'action': 'conflict'}
    raise prep_protocol.PrepProtocolRejected(
        'deadline_expired', '前置 attempt 已超过截止时间，成功结果不再接受', 'timeout')


def accept_prep_ack(agent, payload) -> dict:
    """prep_ack：清理回执（cleaned/lost）→ finished + 释放映射；与执行结果分离。"""
    prep_protocol.check_message('prep_ack', payload)
    prep_protocol.request_seq_of(payload)
    session_id = prep_protocol.session_id_of(payload)
    if session_id is None:
        raise prep_protocol.PrepProtocolRejected(
            'invalid_payload', 'session_id 不合法', 'protocol')
    session = _prep_owned_session(agent, session_id)
    state = _prep_state_or_reject(session, payload)
    attempt_id = state['attempt_id']
    cleanup_state = prep_protocol.cleanup_state_of(payload)
    phase = state.get('internal_phase')

    if phase == prep_attempt.PHASE_FINISHED:
        recorded = state.get('cleanup_state')
        if recorded is None and session.status == 'recording':
            # 已进入 recording（recorder 现场保留）：迟到的清理回执不改权威状态
            logger.warning(f'recording 会话收到前置清理回执，忽略: session={session.id}, '
                           f'attempt={attempt_id}, cleanup={cleanup_state}')
            return {'session_id': session.id, 'attempt_id': attempt_id,
                    'action': 'ignored', 'cleanup_state': cleanup_state}
        if recorded != cleanup_state:
            raise prep_protocol.PrepProtocolRejected(
                'cleanup_conflict', '清理回执与已记录清理状态不一致', 'protocol')
        _release_prep_occupancy(session)  # 重复回执：只补释放，不转变状态
        return {'session_id': session.id, 'attempt_id': attempt_id,
                'action': 'duplicate', 'cleanup_state': cleanup_state}

    if phase != prep_attempt.PHASE_CLEANUP_PENDING:
        # 执行中就上报清理回执（本机现场已销毁）：按失败收口，不当作成功
        error = {'code': f'prep_cleanup_{cleanup_state}',
                 'category': 'browser_lost' if cleanup_state == 'lost' else 'cancelled',
                 'message': ('前置未完成，本机现场已丢失' if cleanup_state == 'lost'
                             else '前置未完成，本机现场已清理')}
        marked = prep_attempt.record_failure(
            session.id, attempt_id=attempt_id,
            legacy={'error': prep_protocol.prepare_state_error(error)},
            cancel_reason=('cancelled' if state.get('cancel_reason') == 'cancelled'
                           else 'failed'),
            cleanup_state=cleanup_state)
        if marked is None:
            raise prep_protocol.PrepProtocolRejected(
                'phase_conflict', '前置 attempt 阶段已变更，清理回执未接受', 'protocol')
        _release_prep_occupancy(session)
        logger.warning(f'前置执行中收到清理回执，按失败收口: session={session.id}, '
                       f'attempt={attempt_id}, cleanup={cleanup_state}')
        return {'session_id': session.id, 'attempt_id': attempt_id,
                'action': 'failed', 'cleanup_state': cleanup_state}

    marked = prep_attempt.mark_cleanup(session.id, attempt_id, cleanup_state)
    if marked is None:
        raise prep_protocol.PrepProtocolRejected(
            'phase_conflict', '前置 attempt 阶段已变更，清理回执未接受', 'protocol')
    _release_prep_occupancy(session)
    logger.info(f'前置清理完成并释放占用: session={session.id}, '
                f'attempt={attempt_id}, cleanup={cleanup_state}')
    return {'session_id': session.id, 'attempt_id': attempt_id,
            'action': 'cleaned', 'cleanup_state': cleanup_state}


def accept_prep_session_ready(agent, payload) -> dict:
    """带前置的 session_ready：attempt 匹配 + 未取消/未超时后 CAS 进入 recording。"""
    session_id = prep_protocol.session_id_of(payload)
    if session_id is None:
        raise prep_protocol.PrepProtocolRejected(
            'invalid_payload', 'session_id 不合法', 'protocol')
    session = _prep_owned_session(agent, session_id)
    state = prep_attempt.state_of(session)
    current = state.get('attempt_id')
    if not current or state.get('execution') != prep_attempt.EXECUTION_AGENT:
        raise prep_protocol.PrepProtocolRejected(
            'attempt_not_found', '该会话没有正在执行的前置 attempt', 'protocol')
    attempt_id = prep_protocol.attempt_id_of(payload)
    if attempt_id != current:
        raise prep_protocol.PrepProtocolRejected(
            'attempt_mismatch', 'ready 的 attempt 不是当前有效 attempt', 'protocol')
    phase = state.get('internal_phase')
    if phase == prep_attempt.PHASE_FINISHED:
        if session.status == 'recording':
            # 重复 ready：已进入 recording，幂等返回（不重复广播/清缓冲）
            return {'session_id': session.id, 'attempt_id': current,
                    'accepted': False, 'duplicate': True}
        raise prep_protocol.PrepProtocolRejected(
            'attempt_finished', '前置 attempt 已收口，ready 不再接受', 'cancelled')
    if state.get('cancel_reason'):
        raise prep_protocol.PrepProtocolRejected(
            'attempt_cancelled', '前置 attempt 已取消，ready 不再接受', 'cancelled')
    if phase not in (prep_attempt.PHASE_SUCCEEDED_PENDING_ARM,
                     prep_attempt.PHASE_ARMING):
        raise prep_protocol.PrepProtocolRejected(
            'phase_conflict', '前置尚未成功，不得进入录制', 'protocol')
    deadline = prep_attempt.deadline_of(state)
    if deadline is None or timezone.now() >= deadline:
        prep_attempt.cancel_attempt(session.id, current, reason='timeout',
                                    require_expired=True)
        raise prep_protocol.PrepProtocolRejected(
            'deadline_expired', '前置 attempt 已超过截止时间，ready 不再接受', 'timeout')
    # 先撤看门狗再 CAS：长前置结束后不能被 30s ready 看门狗补刀
    agent_channel.clear_dispatch_pending(session.id)
    marked = prep_attempt.mark_recording(session.id, current)
    if marked is None:
        raise prep_protocol.PrepProtocolRejected(
            'phase_conflict', '前置 attempt 阶段已变更，未进入录制', 'protocol')
    agent_channel.touch_session_map(agent.id, session.id)
    touch_agent_heartbeat(agent, busy=True)
    return {'session_id': session.id, 'attempt_id': current, 'accepted': True,
            'duplicate': False, 'phase': marked.get('internal_phase')}


def reconcile_agent_session_state(agent, payload) -> dict | None:
    """断线重连对账：只核对 attempt/指纹并补发未接受结果，不重跑前置。

    非本 Agent 会话返回 None（沿用旧告警口径）；返回 ``{'ready': bool, ...}``，
    ``arm``/``stop`` 为调用方需要补发的下行载荷。
    """
    prep_protocol.request_seq_of(payload)
    preparation = prep_protocol.preparation_of(payload)
    session_id = prep_protocol.session_id_of(payload)
    if session_id is None:
        return None
    session = (RecordSession.objects.filter(id=session_id)
               .select_related('agent', 'project').first())
    if (session is None or session.agent_id != agent.id
            or session.project_id != agent.project_id):
        return None
    state = prep_attempt.state_of(session)
    current = state.get('attempt_id')
    live = bool(current and state.get('execution') == prep_attempt.EXECUTION_AGENT
                and state.get('internal_phase') != prep_attempt.PHASE_FINISHED)

    if preparation is not None:
        if not live:
            raise prep_protocol.PrepProtocolRejected(
                'attempt_not_found', '该会话没有正在执行的前置 attempt', 'protocol')
        if preparation['attempt_id'] != current:
            raise prep_protocol.PrepProtocolRejected(
                'attempt_mismatch', '对账 attempt 不是当前有效 attempt', 'protocol')
        if preparation['plan_fingerprint'] != state.get('plan_fingerprint'):
            raise prep_protocol.PrepProtocolRejected(
                'fingerprint_mismatch', '前置计划指纹与当前 attempt 不一致', 'protocol')
        result = {'ready': False, 'attempt_id': current,
                  'phase': state.get('internal_phase')}
        agent_channel.touch_session_map(agent.id, session.id)
        touch_agent_heartbeat(agent, busy=True)
        phase = state.get('internal_phase')
        if phase in (prep_attempt.PHASE_SUCCEEDED_PENDING_ARM,
                     prep_attempt.PHASE_ARMING):
            arm = prepare_arm(session.id, current)
            if arm.get('armed'):
                result.update({'action': 'rearm', 'arm': arm['payload']})
            else:
                result['action'] = 'preparing'
        elif phase == prep_attempt.PHASE_CLEANUP_PENDING:
            result.update({
                'action': 'cleanup',
                'stop': _prep_stop_payload(session.id, current,
                                           state.get('cancel_reason') or 'cancelled')})
        else:
            result['action'] = 'preparing'
        return result

    if current and live:
        # 前置仍在执行：重连不得把 preparing 当 ready，也不重新下发计划；
        # 已 arm（pending_arm/arming）时 Agent 可能不带 preparation 上报，
        # 必须按当前阶段补发 arm，否则会话会永久停在 preparing（缓冲溢出）。
        agent_channel.touch_session_map(agent.id, session.id)
        touch_agent_heartbeat(agent, busy=True)
        phase = state.get('internal_phase')
        result = {'ready': False, 'action': 'preparing', 'attempt_id': current,
                  'phase': phase}
        if phase in (prep_attempt.PHASE_SUCCEEDED_PENDING_ARM,
                     prep_attempt.PHASE_ARMING):
            arm = prepare_arm(session.id, current)
            if arm.get('armed'):
                result.update({'action': 'rearm', 'arm': arm['payload']})
            else:
                logger.warning(f'重连补发 arm 未放行: session={session.id}, '
                               f'attempt={current}, reason={arm.get("reason")}')
        return result
    session = mark_session_ready(agent, session.id, notify=False)
    if session is None:
        return None
    return {'ready': True, 'action': 'ready'}


def reconcile_idle_agent_sessions(agent, now=None) -> list:
    """空现场对账（D2）：Agent 上报「没有活动会话」时收口其遗留的 recording/preparing。

    进程重启后旧会话的浏览器已随进程消失，而新进程心跳正常——离线看门狗不会触发，
    会话会永久停在 recording 且继续占着映射（后续下发 409）。这里只处理「本 Agent
    绑定 + 仍 recording/preparing + 不在派发看门狗窗口 + 已过创建宽限」的会话：

    - 有未收口前置 attempt：按 ``cleanup_state=lost`` 收口（现场不可恢复，不伪称
      ``cleaned``）并释放占用；
    - 无前置 attempt（或已开录）：普通停止条件写 + ``session_closed(reason=browser_lost)``，
      不广播「用户停止」，也不改写 Agent 状态（心跳才是在线权威）。

    返回被收口的 session id 列表。刚创建（删除/派发窗口）或看门狗在跑的会话跳过，
    交给 ready / ``scan_stuck_dispatches`` 处理，避免误杀在场会话。
    """
    current = now or timezone.now()
    cutoff = current - timedelta(seconds=IDLE_RECONCILE_GRACE_SECONDS)
    closed = []
    sessions = (RecordSession.objects
                .filter(agent_id=agent.id, status__in=('recording', 'preparing'))
                .select_related('agent', 'project'))
    for session in sessions:
        if session.created_at and session.created_at > cutoff:
            continue  # 刚创建/可能正在派发：留给 ready 或派发未就绪看门狗
        if agent_channel.read_dispatch_pending(session.id) is not None:
            continue
        state = prep_attempt.state_of(session)
        if prep_attempt.attempt_needs_cleanup(state):
            error = {'code': 'agent_restarted', 'category': 'browser_lost',
                     'message': 'Agent 进程已重启，前置现场不可恢复'}
            marked = prep_attempt.record_failure(
                session.id, attempt_id=state.get('attempt_id'),
                legacy={'error': prep_protocol.prepare_state_error(error)},
                cancel_reason='failed',
                cleanup_state=prep_attempt.CLEANUP_LOST)
            if marked is None:
                logger.warning(f'空现场对账未生效（attempt/状态不允许）: '
                               f'session={session.id}, attempt={state.get("attempt_id")}')
                continue
            session.prep_state = marked
            _release_prep_occupancy(session)
            agent_channel.broadcast(
                agent_channel.record_group(session.id), 'session_closed',
                {'session_id': session.id, 'reason': 'browser_lost'})
            closed.append(session.id)
            logger.warning(f'Agent 空现场对账：前置 attempt 标记 lost 并释放占用: '
                           f'session={session.id}, attempt={state.get("attempt_id")}')
            continue
        outcome = {}
        if finish_agent_session(agent, session.id, status='stopped',
                                reset_agent_status=False, reason='browser_lost',
                                outcome=outcome) is None or outcome.get('deferred'):
            continue
        agent_channel.broadcast(
            agent_channel.record_group(session.id), 'session_closed',
            {'session_id': session.id, 'reason': 'browser_lost'})
        closed.append(session.id)
        logger.warning(f'Agent 空现场对账：旧会话按 browser_lost 收口: '
                       f'session={session.id}, agent={agent.id}')
    if closed:
        # 空现场声明已证明本机不忙：仅在确实没有其它占用时恢复 online（心跳仍是权威，
        # 先判离线/其它 kind 占用，避免把刚判离线或拾取中的 Agent 误置在线）
        if (agent.token_hash
                and agent_channel.occupied_session_id(agent.id) is None):
            if Agent.objects.filter(pk=agent.pk, status__in=['online', 'busy']).update(
                    status='online'):
                agent.status = 'online'
        logger.info(f'Agent 空现场对账完成: 收口 {len(closed)} 个会话')
    return closed


def cancel_agent_prep(session, reason='cancelled') -> dict | None:
    """取消当前前置 attempt（用户中止/超时）：先条件写收口，再下发 stop_session。

    只取消、不释放映射：释放由 ``prep_ack`` 或截止扫描完成；返回 ``None`` 表示无
    可取消的 attempt（旧会话/已收口/阶段不允许），调用方不得伪造成功。
    """
    state = _fresh_prep_state(session)
    attempt_id = state.get('attempt_id')
    if not attempt_id or state.get('execution') != prep_attempt.EXECUTION_AGENT:
        return None
    phase = state.get('internal_phase')
    if phase == prep_attempt.PHASE_CLEANUP_PENDING:
        # 已取消/超时并进入清理：不重复下发，等待 prep_ack 或丢失扫描
        return {'attempt_id': attempt_id, 'request_seq': None,
                'cancel_reason': state.get('cancel_reason') or reason,
                'cancelled': False}
    if phase == prep_attempt.PHASE_FINISHED:
        return None
    cancelled = prep_attempt.cancel_attempt(session.id, attempt_id, reason=reason)
    if cancelled is None:
        return None
    session.prep_state = cancelled
    request_seq = None
    try:
        request_seq = agent_channel.send_command(session.agent_id, 'stop_session', {
            'session_id': session.id, 'attempt_id': attempt_id, 'reason': reason})
    except agent_channel.ChannelUnavailable as e:
        logger.warning(f'stop_session 下发失败（等待截止扫描标记 lost）: '
                       f'session={session.id}, error={e}')
    logger.info(f'前置 attempt 已取消: session={session.id}, attempt={attempt_id}, '
                f'reason={reason}')
    return {'attempt_id': attempt_id, 'request_seq': request_seq,
            'cancel_reason': reason, 'cancelled': True}


# ---------------- 批量拾取会话（US-SUITE-03） ----------------
# pick 会话不落 RecordSession（避免污染录制会话列表）：session_id 走负数命名空间，
# 只复用 Agent 通道的映射/派发标记/指令下发，状态机由 batch_pick_service 持有。


def _start_kind_session(agent, session_id: int, config: dict, kind: str, desc: str) -> None:
    """人工交互会话族统一下发：原子抢占映射 → 标派发待 ready → start_session(config.kind)。

    忙/离线/通道不可用分别抛 AgentSessionBusy / AgentOffline / AgentChannelUnavailable。
    """
    if agent.status not in ('online', 'busy'):
        raise AgentOffline(f'Agent 当前离线，无法下发{desc}会话')
    acquired = agent_channel.acquire_session_map(agent.id, session_id)
    if acquired is None:
        raise AgentChannelUnavailable('Redis 不可用，暂无法分配会话')
    if not acquired:
        name = occupying_session_name(agent.id)
        raise AgentSessionBusy(f'该设备正被 {name} 占用' if name else '该设备正被占用')
    agent_channel.mark_dispatch_pending(session_id)
    try:
        request_seq = agent_channel.send_command(agent.id, 'start_session', {
            'session_id': session_id,
            'config': {**(config or {}), 'kind': kind},
        })
    except agent_channel.ChannelUnavailable as e:
        agent_channel.clear_dispatch_pending(session_id)
        agent_channel.release_session_map(agent.id, session_id)
        raise AgentChannelUnavailable(str(e)) from e
    _set_agent_status(agent, 'busy')
    logger.info(f'{desc}会话已下发 Agent: session={session_id}, agent={agent.id}, '
                f'request_seq={request_seq}')


def start_pick_session(agent, session_id: int, config: dict) -> None:
    """下发拾取会话（kind=pick；批量拾取与 #100 单目标 repick 共用）。"""
    _start_kind_session(agent, session_id, config, 'pick', '拾取')


def start_capture_session(agent, session_id: int, config: dict) -> None:
    """下发登录态捕获会话（#100，kind=capture）：干净 context 导航，等用户本机登录。"""
    _start_kind_session(agent, session_id, config, 'capture', '捕获')


def send_capture_command(agent, session_id: int, action: str) -> int:
    """capture_command 下行（complete/cancel）：复用既有信封/seq 幂等，返回 request_seq。"""
    return agent_channel.send_command(agent.id, 'capture_command', {
        'session_id': session_id,
        'action': action,
    })


def finish_pick_session(agent, session_id: int) -> None:
    """人工交互会话收口（pick/capture/repick 共用）：下发 stop_session + 释放映射/派发标记（异常只告警）。"""
    try:
        agent_channel.send_command(agent.id, 'stop_session', {'session_id': session_id})
    except agent_channel.ChannelUnavailable as e:
        logger.warning(f'stop_session 下发失败（仍按收口处理）: session={session_id}, error={e}')
    except Exception as e:  # 通道异常不阻断映射释放
        logger.warning(f'stop_session 下发异常: session={session_id}, error={e}')
    agent_channel.release_session_map(agent.id, session_id)
    agent_channel.clear_dispatch_pending(session_id)
    # 离线扫描先于批末收口的竞态：不把已判离线的 Agent 翻回 online（心跳会自行恢复）
    if Agent.objects.filter(pk=agent.pk).exclude(status='offline').exists():
        _set_agent_status(agent, 'online' if agent.token_hash else 'offline', notify=False)
