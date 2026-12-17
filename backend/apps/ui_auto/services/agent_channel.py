"""Agent WS 通道服务（US-AGENT-03）：Channel group 广播、指令下发、Redis 运行态键。

运行态键（复用 US-AGENT-01 redis_runtime 客户端，禁止直连 redis-py）：
- ``agent:{id}:heartbeat``  心跳存活标记，TTL=AGENT_OFFLINE_AFTER（收到心跳即刷新）
- ``agent:{id}:session``    该 Agent 当前占用的会话（SET NX EX AGENT_SESSION_MAP_TTL）
- ``session:{sid}``         会话→Agent 映射（与 agent 键同事务抢占，防跨端重复分配）
- ``session:{sid}:dispatching`` 已下发待 ready 标记（派发未就绪看门狗依据，EX 300）
- ``agent:{id}:command_seq`` 指令序号（INCR，request_seq 与信封 seq 来源）

Channel group（拍板 D-1 冻结命名）：
- ``agent.{id}``          Agent 双向指令通道
- ``record.{sid}``        录制步骤流（前端只读）
- ``debug.{sid}``         调试高亮/动作结果（前端只读）
- ``agents.{project_id}`` Agent 状态点（前端只读，按项目分组）
"""
import asyncio
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor

from asgiref.sync import async_to_sync, sync_to_async
from channels.layers import get_channel_layer

from apps.ui_auto.services import redis_runtime

logger = logging.getLogger(__name__)

DEFAULT_SESSION_MAP_TTL = 3 * 60 * 60
DEFAULT_HEARTBEAT_TTL = 90
# 派发未就绪标记 TTL：看门狗判超时只需 read，键仅防永久残留
DISPATCH_PENDING_TTL = 300

# Channel layer 组消息的内层 type（Consumer 方法名映射）；事件语义走 event 字段，
# 避免与 WS 信封 {type,seq,ts,payload} 的 type 冲突。
STREAM_EVENT = 'stream.event'
AGENT_COMMAND = 'agent.command'
AGENT_CONTROL = 'agent.control'

# 广播发送线程（#127）：Playwright 同步 API 会在调用线程内自建事件循环，此时同线程
# async_to_sync 触发 asgiref 保护性报错（dev 双进程下 debug 高亮广播失败）。检测到线程
# 内已有运行中事件循环时改投本线程执行；单线程保证同进程内事件顺序不被打乱。
_BROADCAST_TIMEOUT = 5
_broadcast_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='channel-broadcast')


def _running_loop_in_thread() -> bool:
    """当前线程是否有运行中的事件循环（Playwright 同步 API 的线程即属此类）。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


class ChannelUnavailable(Exception):
    """Redis 运行态或 Channel layer 不可用（调用方按 503 明确提示，不静默降级）。"""


def _setting(name, default):
    from django.conf import settings
    return getattr(settings, name, default)


def session_ttl() -> int:
    return int(_setting('AGENT_SESSION_MAP_TTL', DEFAULT_SESSION_MAP_TTL))


def heartbeat_ttl() -> int:
    return int(_setting('AGENT_OFFLINE_AFTER', DEFAULT_HEARTBEAT_TTL))


def agent_group(agent_id) -> str:
    return f'agent.{int(agent_id)}'


def record_group(session_id) -> str:
    return f'record.{int(session_id)}'


def debug_group(session_id) -> str:
    return f'debug.{int(session_id)}'


def agents_group(project_id) -> str:
    return f'agents.{int(project_id)}'


def heartbeat_key(agent_id) -> str:
    return f'agent:{int(agent_id)}:heartbeat'


def agent_session_key(agent_id) -> str:
    return f'agent:{int(agent_id)}:session'


def session_key(session_id) -> str:
    return f'session:{int(session_id)}'


def dispatch_key(session_id) -> str:
    return f'session:{int(session_id)}:dispatching'


def command_seq_key(agent_id) -> str:
    return f'agent:{int(agent_id)}:command_seq'


def _client_or_raise():
    if not redis_runtime.is_available():
        raise ChannelUnavailable('Redis 不可用')
    return redis_runtime.get_client()


def refresh_heartbeat(agent_id: int, ttl: int = None) -> bool:
    """刷新 Redis 心跳存活标记（TTL 默认 90s）；Redis 不可用返回 False 不抛。"""
    try:
        client = _client_or_raise()
        client.set(heartbeat_key(agent_id), str(int(time.time())), ex=ttl or heartbeat_ttl())
        return True
    except Exception as e:
        logger.warning(f'Agent 心跳标记写入失败（不影响主流程）: agent={agent_id}, error={e}')
        return False


def clear_heartbeat(agent_id: int) -> None:
    """删除心跳标记（吊销用）；失败仅告警。"""
    try:
        _client_or_raise().delete(heartbeat_key(agent_id))
    except Exception as e:
        logger.warning(f'Agent 心跳标记删除失败: agent={agent_id}, error={e}')


def acquire_session_map(agent_id: int, session_id: int):
    """原子抢占 ``agent:{id}:session`` 与 ``session:{sid}``（同事务 NX + 补偿回滚）。

    返回 True=抢占成功；False=已被占用（忙）；None=Redis 不可用（调用方按 503 处理）。
    """
    if not redis_runtime.is_available():
        return None
    client = redis_runtime.get_client()
    ttl = session_ttl()
    try:
        pipe = client.pipeline(transaction=True)
        pipe.set(agent_session_key(agent_id), str(session_id), nx=True, ex=ttl)
        pipe.set(session_key(session_id), str(agent_id), nx=True, ex=ttl)
        agent_ok, session_ok = pipe.execute()
    except Exception as e:
        redis_runtime.mark_unavailable()
        logger.warning(f'会话映射抢占异常（按 Redis 不可用处理）: agent={agent_id}, error={e}')
        return None
    if agent_ok and session_ok:
        return True
    # 只抢到一半：释放刚拿到的那个键，避免半占用（映射以双键齐备为有效）
    if agent_ok:
        _delete_keys(agent_session_key(agent_id))
    elif session_ok:
        _delete_keys(session_key(session_id))
    return False


def _delete_keys(*keys) -> bool:
    try:
        _client_or_raise().delete(*keys)
        return True
    except Exception as e:
        logger.warning(f'Redis 键删除失败: keys={keys}, error={e}')
        return False


def occupied_session_id(agent_id: int):
    """当前占用该 Agent 的会话 id；空闲/Redis 不可用返回 None。"""
    try:
        value = _client_or_raise().get(agent_session_key(agent_id))
    except Exception:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def touch_session_map(agent_id: int, session_id: int, ttl: int = None) -> None:
    """续期会话映射（会话活动/ready 时）；键不存在时不重建（交由 NX 分配）。"""
    try:
        client = _client_or_raise()
    except Exception:
        return
    seconds = ttl or session_ttl()
    try:
        pipe = client.pipeline(transaction=False)
        pipe.expire(agent_session_key(agent_id), seconds)
        pipe.expire(session_key(session_id), seconds)
        pipe.execute()
    except Exception as e:
        logger.warning(f'会话映射续期失败: agent={agent_id}, session={session_id}, error={e}')


def release_session_map(agent_id: int, session_id: int = None) -> None:
    """释放会话映射：仅在键值确属本次占用时删除，避免误放其它会话/Agent 的映射。"""
    try:
        client = _client_or_raise()
    except Exception:
        return
    keys = []
    try:
        current = client.get(agent_session_key(agent_id))
        if current is not None and (session_id is None or str(current) == str(session_id)):
            keys.append(agent_session_key(agent_id))
            if session_id is None:
                session_id = int(current)
    except Exception as e:
        logger.warning(f'会话映射读取失败: agent={agent_id}, error={e}')
    if session_id is not None:
        try:
            owner = client.get(session_key(session_id))
            if owner is not None and str(owner) == str(agent_id):
                keys.append(session_key(session_id))
        except Exception as e:
            logger.warning(f'会话映射读取失败: session={session_id}, error={e}')
    if keys:
        _delete_keys(*keys)


def mark_dispatch_pending(session_id: int) -> bool:
    """标记会话「已下发、待 ready」窗口（看门狗依据）；失败仅告警返回 False。"""
    try:
        client = _client_or_raise()
        client.set(dispatch_key(session_id), str(int(time.time())), ex=DISPATCH_PENDING_TTL)
        return True
    except Exception as e:
        logger.warning(f'派发标记写入失败（不影响主流程）: session={session_id}, error={e}')
        return False


def clear_dispatch_pending(session_id: int) -> None:
    """删除派发标记（ready 到达/收口）；失败仅告警。"""
    try:
        _client_or_raise().delete(dispatch_key(session_id))
    except Exception as e:
        logger.warning(f'派发标记删除失败: session={session_id}, error={e}')


def read_dispatch_pending(session_id: int):
    """读取派发标记的 epoch；无标记/Redis 不可用返回 None。"""
    try:
        value = _client_or_raise().get(dispatch_key(session_id))
    except Exception:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# ---------------- #100 P1：Agent 人工会话跨进程状态标记 ----------------
# web（API）与 asgi（WS 消费）分进程部署时，auth_service/repick_service 的内存
# 登记表互不可见——「认领状态」改落 Redis 标记（轻量状态词 + 归属/在途元数据）：
# - ``capture:{id}:state``   捕获会话状态（starting/waiting_login/completed/
#                            cancelled/timeout/failed），TTL=CAPTURE_STATE_TTL
# - ``repick:{id}:state``    repick 会话状态（starting/waiting/picked/终态）
# - ``repick:{id}:picked``   点选定位载荷（非凭证，收口路径即取即删）
# 红线：storage_state 永不写入标记——capture_result 由 asgi 侧直写 AuthProfile
# 落库，标记只回传 result_profile_id。标记读取失败一律返回 None（调用方按
# 「无标记不认领」处理），写入失败仅告警返回 False（发起方据此映射 503）。

CAPTURE_STATE_TTL = 300
REPICK_STATE_TTL = 300
REPICK_PICKED_TTL = 300


def capture_state_key(capture_id) -> str:
    return f'capture:{int(capture_id)}:state'


def repick_state_key(repick_id) -> str:
    return f'repick:{int(repick_id)}:state'


def repick_picked_key(repick_id) -> str:
    return f'repick:{int(repick_id)}:picked'


def _read_json(key: str):
    try:
        raw = _client_or_raise().get(key)
    except Exception:
        return None
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_json(key: str, data: dict, ttl: int) -> bool:
    try:
        _client_or_raise().set(key, json.dumps(data, ensure_ascii=False), ex=int(ttl))
        return True
    except Exception as e:
        logger.warning(f'会话状态标记写入失败: key={key}, error={e}')
        return False


def write_capture_state(capture_id: int, state: dict, ttl: int = CAPTURE_STATE_TTL) -> bool:
    """整写捕获状态标记（发起登记 / 管理线程续 TTL）；失败仅告警返回 False。"""
    return _write_json(capture_state_key(capture_id), state, ttl)


def read_capture_state(capture_id: int):
    """读捕获状态标记；无标记/Redis 不可用/脏数据返回 None（不认领）。"""
    return _read_json(capture_state_key(capture_id))


def update_capture_state(capture_id: int, ttl: int = CAPTURE_STATE_TTL, **fields):
    """读—改—写翻转捕获标记字段并续 TTL；标记不存在返回 None（不重建）。"""
    data = read_capture_state(capture_id)
    if data is None:
        return None
    data.update(fields)
    data['ts'] = int(time.time())
    _write_json(capture_state_key(capture_id), data, ttl)
    return data


def scan_capture_states() -> list:
    """扫描全部捕获状态标记（离线收口用）；Redis 不可用返回空列表。"""
    return _scan_states('capture:*:state', 'capture')


def write_repick_state(repick_id: int, state: dict, ttl: int = REPICK_STATE_TTL) -> bool:
    """整写 repick 状态标记（发起登记 / 看守线程续 TTL）；失败仅告警返回 False。"""
    return _write_json(repick_state_key(repick_id), state, ttl)


def read_repick_state(repick_id: int):
    """读 repick 状态标记；无标记/Redis 不可用/脏数据返回 None（不认领）。"""
    return _read_json(repick_state_key(repick_id))


def update_repick_state(repick_id: int, ttl: int = REPICK_STATE_TTL, **fields):
    """读—改—写翻转 repick 标记字段并续 TTL；标记不存在返回 None（不重建）。"""
    data = read_repick_state(repick_id)
    if data is None:
        return None
    data.update(fields)
    data['ts'] = int(time.time())
    _write_json(repick_state_key(repick_id), data, ttl)
    return data


def scan_repick_states(*, strict=False) -> list:
    """扫描全部 repick 状态标记；strict 时 Redis/扫描失败显式抛出。"""
    return _scan_states('repick:*:state', 'repick', strict=strict)


def write_repick_picked(repick_id: int, payload: dict, ttl: int = REPICK_PICKED_TTL) -> bool:
    """暂存点选定位载荷（非凭证）；失败仅告警返回 False。"""
    return _write_json(repick_picked_key(repick_id), payload, ttl)


def read_repick_picked(repick_id: int):
    """读点选定位载荷；无标记/Redis 不可用返回 None。"""
    return _read_json(repick_picked_key(repick_id))


def clear_repick_picked(repick_id: int) -> None:
    """删除点选载荷（confirm 后/终态收口即取即删）；失败仅告警。"""
    try:
        _client_or_raise().delete(repick_picked_key(repick_id))
    except Exception as e:
        logger.warning(f'拾取载荷标记删除失败: repick={repick_id}, error={e}')


def _scan_states(pattern: str, family: str, *, strict=False) -> list:
    """按模式扫描状态标记，返回 [{id, ...state}]；strict 时失败显式抛出。"""
    try:
        client = _client_or_raise()
    except ChannelUnavailable:
        if strict:
            raise
        return []
    states = []
    try:
        keys = list(client.scan_iter(match=pattern, count=100))
    except Exception as e:
        logger.warning(f'会话状态标记扫描失败: family={family}, error={e}')
        if strict:
            raise
        return []
    for key in keys:
        key_text = key.decode() if isinstance(key, bytes) else str(key)
        try:
            item_id = int(key_text.split(':')[1])
        except (IndexError, TypeError, ValueError):
            continue
        data = _read_json(key_text)
        if data is None:
            continue
        data['id'] = item_id
        states.append(data)
    return states


def next_request_seq(agent_id: int) -> int:
    """指令 request_seq（同时用作信封 seq）：Redis INCR，跨进程单调。"""
    client = _client_or_raise()
    try:
        return int(client.incr(command_seq_key(agent_id)))
    except Exception as e:
        redis_runtime.mark_unavailable()
        raise ChannelUnavailable(f'指令序号分配失败: {e}') from e


async def abroadcast(group: str, event: str, payload: dict) -> bool:
    """异步组广播（Consumer 内调用，同一事件循环内投递）。"""
    layer = get_channel_layer()
    if layer is None:
        logger.warning(f'Channel layer 未配置，事件丢弃: group={group}, event={event}')
        return False
    try:
        await layer.group_send(group, {'type': STREAM_EVENT, 'event': event, 'payload': payload})
        return True
    except Exception as e:
        logger.warning(f'Channel layer 广播失败: group={group}, event={event}, error={e}')
        return False


def broadcast(group: str, event: str, payload: dict) -> bool:
    """同步组广播（REST/定时任务/Playwright 工作线程调用）；失败仅告警，不影响主流程。"""
    layer = get_channel_layer()
    if layer is None:
        logger.warning(f'Channel layer 未配置，事件丢弃: group={group}, event={event}')
        return False

    def _send():
        async_to_sync(layer.group_send)(
            group, {'type': STREAM_EVENT, 'event': event, 'payload': payload})

    try:
        if _running_loop_in_thread():
            # #127：本线程已有事件循环（Playwright 同步 API），同线程 async_to_sync 会报
            # 「You cannot use AsyncToSync in the same thread as an async event loop」，
            # 改由无事件循环的发送线程执行，调用方仍同步等待投递结果与顺序
            _broadcast_pool.submit(_send).result(timeout=_BROADCAST_TIMEOUT)
        else:
            _send()
        return True
    except Exception as e:
        logger.warning(f'Channel layer 广播失败: group={group}, event={event}, error={e}')
        return False


async def asend_command(agent_id: int, message_type: str, payload: dict) -> int:
    """send_command 的异步内核（Consumer/测试在同一事件循环内调用）。"""
    seq = await sync_to_async(next_request_seq, thread_sensitive=False)(agent_id)
    layer = get_channel_layer()
    if layer is None:
        raise ChannelUnavailable('Channel layer 未配置')
    body = dict(payload or {})
    body['request_seq'] = seq
    try:
        await layer.group_send(
            agent_group(agent_id),
            {'type': AGENT_COMMAND, 'event': message_type, 'seq': seq, 'payload': body},
        )
    except Exception as e:
        raise ChannelUnavailable(f'指令下发失败: {e}') from e
    return seq


def send_command(agent_id: int, message_type: str, payload: dict) -> int:
    """经 WS-1 下发指令：分配 request_seq（Redis INCR）并投递到 agent.{id} 组。

    返回 request_seq（信封 seq 与 payload.request_seq 同值，Agent 回执原样带回）。
    Redis 或 Channel layer 不可用抛 ChannelUnavailable。
    """
    return async_to_sync(asend_command)(agent_id, message_type, payload)


async def aclose_agent(agent_id: int, code: int = 4401) -> bool:
    """close_agent 的异步内核（同一事件循环内投递）。"""
    layer = get_channel_layer()
    if layer is None:
        return False
    try:
        await layer.group_send(
            agent_group(agent_id), {'type': AGENT_CONTROL, 'op': 'close', 'code': int(code)})
        return True
    except Exception as e:
        logger.warning(f'Agent 连接关闭指令下发失败: agent={agent_id}, error={e}')
        return False


def close_agent(agent_id: int, code: int = 4401) -> bool:
    """要求 Agent 侧活跃 WS 主动关闭（吊销/凭证失效）；连接不存在时静默。"""
    return async_to_sync(aclose_agent)(agent_id, code)
