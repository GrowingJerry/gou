"""debug 会话端点（US-VERIFY-03）：创建/轮询/单步/连续/暂停/重跑/继续/从头重跑/结束。

鉴权/校验复用 recorder_views 既有惯例（_get_session_or_err 平台登录态 + 会话归属）；
secrets 仅随创建一次提交（sanitize 后 worker 内存持有，BR-5 不落库不出响应）。
"""
import logging
import re

from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from apps.core.utils.response import api_response
from apps.ui_auto.recorder_views import _get_session_or_err, recorder_service  # noqa: F401（单例共享进程）
from apps.ui_auto.services.debug_service import DebugSessionService
from apps.ui_auto.services.secrets import sanitize_secrets

logger = logging.getLogger(__name__)

# 模块级单例：debug 登记表需跨请求共享（同 recorder_service 模式）
debug_service = DebugSessionService()

_ACTIVE_ERR_RE = re.compile(r'debug_id=(\d+)')


def _get_debug_or_err(request, debug_id):
    entry = debug_service.get(debug_id)
    if not entry:
        return None, Response(api_response(code=404, message='debug 会话不存在或已回收'),
                              status=status.HTTP_404_NOT_FOUND)
    # 权限：经 debug 会话关联的 record session 校验（与 recorder_views 同口径）
    record_sid = entry['state'].get('record_session_id')
    _, err = _get_session_or_err(request, record_sid)
    if err:
        return None, err
    return entry, None


def _command_or_err(request, debug_id, action, payload=None):
    entry, err = _get_debug_or_err(request, debug_id)
    if err:
        return err
    try:
        result = debug_service.command(debug_id, action, payload or {})
    except RuntimeError as e:
        msg = str(e)
        code = 409 if ('已结束' in msg or '连续执行中' in msg or '不存在' in msg) else 400
        return Response(api_response(code=code, message=msg),
                        status=status.HTTP_409_CONFLICT if code == 409
                        else status.HTTP_400_BAD_REQUEST)
    return Response(api_response(data=result))


@api_view(['GET', 'POST'])
def record_session_debug(request, session_id):
    """GET 查进行中 debug（刷新接管）；POST 创建 debug 会话（{secrets?}，幂等 409 带 debug_id）。"""
    session, err = _get_session_or_err(request, session_id)
    if err:
        return err

    if request.method == 'GET':
        entry = debug_service.get_by_record(session.id)
        if not entry:
            return Response(api_response(data={'debug_id': None}))
        did = next(d for d, e in debug_service._sessions.items() if e is entry)
        return Response(api_response(data={'debug_id': did, 'status': entry['state']['status']}))

    # POST 创建
    if session.status == 'recording':
        return Response(api_response(code=400, message='录制中不可 debug，请先停止录制'),
                        status=status.HTTP_400_BAD_REQUEST)
    if not session.steps.exists():
        return Response(api_response(code=400, message='会话无步骤，无法 debug'),
                        status=status.HTTP_400_BAD_REQUEST)
    if not (session.host or '').strip():
        return Response(api_response(code=400, message='会话未配置目标环境，无法 debug'),
                        status=status.HTTP_400_BAD_REQUEST)

    # 幂等（AC-边界 9 恢复范式同 VERIFY-01：进行中 → 409 带 debug_id 供接管）
    existing = debug_service.get_by_record(session.id)
    if existing:
        did = next(d for d, e in debug_service._sessions.items() if e is existing)
        return Response(api_response(code=409, message='该会话已有进行中的 debug',
                                     data={'debug_id': did}),
                        status=status.HTTP_409_CONFLICT)

    secrets = sanitize_secrets(request.data.get('secrets'))
    try:
        debug_id = debug_service.create(session, secrets)
    except RuntimeError as e:
        msg = str(e)
        m = _ACTIVE_ERR_RE.search(msg)
        if m:  # 竞态重复创建兜底
            return Response(api_response(code=409, message='该会话已有进行中的 debug',
                                         data={'debug_id': int(m.group(1))}),
                            status=status.HTTP_409_CONFLICT)
        return Response(api_response(code=502, message=msg),
                        status=status.HTTP_502_BAD_GATEWAY)
    return Response(api_response(message='debug 会话已创建', data={'debug_id': debug_id}))


@api_view(['GET'])
def debug_session_status(request, debug_id):
    """A-2 轮询：状态/游标/步骤结果流（失败步带截图；stale 服务端算好；secrets 不出响应）。"""
    entry, err = _get_debug_or_err(request, debug_id)
    if err:
        return err
    snap = debug_service.snapshot(debug_id)
    if snap is None:
        return Response(api_response(code=404, message='debug 会话不存在或已回收'),
                        status=status.HTTP_404_NOT_FOUND)
    return Response(api_response(data=snap))


@api_view(['POST'])
def debug_session_step(request, debug_id):
    """A-3 单步前进（执行当前步，停在下步等待）。"""
    return _command_or_err(request, debug_id, 'step')


@api_view(['POST'])
def debug_session_run(request, debug_id):
    """A-4 连续执行到失败或结束。"""
    return _command_or_err(request, debug_id, 'run')


@api_view(['POST'])
def debug_session_pause(request, debug_id):
    """A-5 暂停连续执行（当前步执行完即停；非连续模式 no-op）。"""
    return _command_or_err(request, debug_id, 'pause')


@api_view(['POST'])
def debug_step_rerun(request, debug_id, step_id):
    """A-6 重跑该步（当前页面状态上重新执行指定步）。"""
    return _command_or_err(request, debug_id, 'rerun', {'step_id': step_id})


@api_view(['POST'])
def debug_resume_from(request, debug_id, step_id):
    """A-7 从该步继续（以指定步为起点连续执行到失败/结束）。"""
    return _command_or_err(request, debug_id, 'resume_from', {'step_id': step_id})


@api_view(['POST'])
def debug_session_restart(request, debug_id):
    """A-8 从头重跑（回起始页重新导航 + 步骤状态清零，BR-9 操作③）。"""
    return _command_or_err(request, debug_id, 'restart')


@api_view(['POST'])
def debug_session_stop(request, debug_id):
    """A-9 结束 debug：浏览器回收 + secrets 即弃（幂等）。"""
    entry, err = _get_debug_or_err(request, debug_id)
    if err:
        # 已回收重复 stop 为 no-op（A-9 幂等口径）
        return Response(api_response(data={'stopped': True, 'already': True}))
    debug_service.stop(debug_id)
    return Response(api_response(data={'stopped': True}))


@api_view(['POST'])
def debug_session_command(request, debug_id):
    """统一命令入口（US-SESSION-01 PBI-01）：body {action, ...payload}。

    enter_pick（携 step_id）/cancel_pick 与 step/run/pause/rerun/resume_from/restart/stop
    并列，走同一命令队列与幂等口径；既有专用端点语义零改动（BR-3 锚）。
    """
    action = str(request.data.get('action') or '').strip()
    if not action:
        return Response(api_response(code=400, message='action 必填'),
                        status=status.HTTP_400_BAD_REQUEST)
    payload = {k: v for k, v in request.data.items() if k != 'action'}
    return _command_or_err(request, debug_id, action, payload)
