"""Agent 文件通道外部 API（#96 PR-1）：换一次性 URL / 一次性取件 / 产物回传。

鉴权：``AgentTokenAuthentication``（``Authorization: Bearer <client_token>``）；project
一律由令牌反查 agent→project，不接受 body/query 中的 project_id。

日志红线：三端点只记 agent_id/project_id/filename/状态码，禁止记录 URL/sig/token。
"""
import logging

from django.http import FileResponse
from rest_framework import status
from rest_framework.decorators import (
    api_view, authentication_classes, permission_classes,
)
from rest_framework.response import Response

from apps.core.permissions import AgentTokenAuthentication
from apps.core.utils.response import api_response
from apps.ui_auto.models import AgentFileArtifact, RecordSession
from apps.ui_auto.services import file_service

logger = logging.getLogger(__name__)


def _agent_or_401(request):
    agent = getattr(request, 'agent', None)
    if agent is None:
        return None, Response(api_response(code=401, message='未提供有效令牌'),
                              status=status.HTTP_401_UNAUTHORIZED)
    return agent, None


def _int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _truthy(value) -> bool:
    return str(value).strip().lower() in ('1', 'true', 'yes', 'on')


@api_view(['POST'])
@authentication_classes([AgentTokenAuthentication])
@permission_classes([])
def agent_download_urls(request):
    """按文件名批量换取一次性下载 URL；任一文件缺失时不签发任何 URL。"""
    agent, err = _agent_or_401(request)
    if err:
        return err

    filenames = request.data.get('filenames')
    if isinstance(filenames, str):
        filenames = [part.strip() for part in filenames.split(',') if part.strip()]
    if not isinstance(filenames, list) or not filenames:
        return Response(api_response(code=400, message='filenames 必填且不能为空'),
                        status=status.HTTP_400_BAD_REQUEST)

    names = []
    for raw in filenames:
        try:
            names.append(file_service.validate_filename(raw))
        except file_service.InvalidFilename as e:
            logger.warning(f'下载 URL 文件名不合法: agent={agent.id}, '
                           f'project={agent.project_id}, status=400')
            return Response(api_response(code=400, message=str(e)),
                            status=status.HTTP_400_BAD_REQUEST)

    base = file_service.project_files_dir(agent.project_id)
    missing = []
    for name in names:
        try:
            exists = file_service.safe_join(base, name).is_file()
        except FileNotFoundError:
            exists = False
        if not exists:
            missing.append(name)
    if missing:
        results = [{'filename': name, 'ok': False, 'code': 'file_not_found'}
                   for name in names]
        logger.info(f'下载 URL 申请存在缺失文件: agent={agent.id}, '
                    f'project={agent.project_id}, missing={missing}, status=200')
        return Response(api_response(
            message='部分文件不存在',
            data={'results': results, 'missing': missing}))

    results = []
    try:
        for name in names:
            grant = file_service.sign_download(agent.project, agent, name)
            results.append({'filename': name, 'ok': True, **grant})
    except file_service.ServiceUnavailable as e:
        logger.warning(f'下载 URL 签发不可用: agent={agent.id}, '
                       f'project={agent.project_id}, status=503')
        return Response(api_response(code=503, message=str(e)),
                        status=status.HTTP_503_SERVICE_UNAVAILABLE)
    except file_service.InvalidFilename as e:
        return Response(api_response(code=400, message=str(e)),
                        status=status.HTTP_400_BAD_REQUEST)

    logger.info(f'下载 URL 已签发: agent={agent.id}, project={agent.project_id}, '
                f'status=200')
    return Response(api_response(data={'results': results, 'missing': []}))


@api_view(['GET'])
@authentication_classes([AgentTokenAuthentication])
@permission_classes([])
def agent_download_file(request):
    """一次性取件：先校验 URL 绑定当前 agent/project，再消费 nonce 并流式返回。"""
    agent, err = _agent_or_401(request)
    if err:
        return err

    params = request.query_params
    project_id = _int_or_none(params.get('p'))
    agent_id = _int_or_none(params.get('a'))
    if agent_id != agent.id or project_id != agent.project_id:
        logger.warning(f'取件链接与当前 Agent/项目不匹配: agent={agent.id}, '
                       f'project={agent.project_id}, status=403')
        return Response(api_response(code=403, message='下载链接与当前 Agent 不匹配'),
                        status=status.HTTP_403_FORBIDDEN)

    try:
        info = file_service.consume_download(params)
    except file_service.InvalidSignature:
        logger.warning(f'取件签名无效: agent={agent.id}, project={agent.project_id}, '
                       f'status=403')
        return Response(api_response(code=403, message='下载链接无效'),
                        status=status.HTTP_403_FORBIDDEN)
    except file_service.ReplayedLink:
        logger.warning(f'取件链接重放: agent={agent.id}, project={agent.project_id}, '
                       f'status=403')
        return Response(api_response(code=403, message='下载链接已被使用'),
                        status=status.HTTP_403_FORBIDDEN)
    except file_service.ExpiredLink:
        logger.info(f'取件链接已过期: agent={agent.id}, project={agent.project_id}, '
                    f'status=410')
        return Response(api_response(code=410, message='下载链接已过期'),
                        status=status.HTTP_410_GONE)

    try:
        path = file_service.safe_join(
            file_service.project_files_dir(agent.project_id), info['filename'])
    except FileNotFoundError:
        path = None
    if path is None or not path.is_file():
        logger.info(f'取件文件不存在: agent={agent.id}, project={agent.project_id}, '
                    f'filename={info["filename"]}, status=404')
        return Response(api_response(code=404, message='文件不存在',
                                     data={'code': 'file_not_found'}),
                        status=status.HTTP_404_NOT_FOUND)

    logger.info(f'Agent 取件: agent={agent.id}, project={agent.project_id}, '
                f'filename={info["filename"]}, status=200')
    response = FileResponse(
        open(path, 'rb'), content_type='application/octet-stream',
        as_attachment=True, filename=path.name)
    response['X-Content-Type-Options'] = 'nosniff'
    response['X-Accel-Buffering'] = 'no'
    return response


@api_view(['POST'])
@authentication_classes([AgentTokenAuthentication])
@permission_classes([])
def agent_artifact_upload(request):
    """产物回传（multipart）：session 必须属当前 Agent 项目；skipped 只落元数据。"""
    agent, err = _agent_or_401(request)
    if err:
        return err

    session_id = _int_or_none(request.data.get('session_id'))
    if session_id is None:
        return Response(api_response(code=400, message='session_id 必填且为整数'),
                        status=status.HTTP_400_BAD_REQUEST)
    session = RecordSession.objects.filter(
        id=session_id, project_id=agent.project_id).first()
    if session is None:
        logger.warning(f'产物回传会话越权/不存在: agent={agent.id}, '
                       f'project={agent.project_id}, session={session_id}, status=403')
        return Response(api_response(code=403, message='会话不存在或不属于当前 Agent 项目'),
                        status=status.HTTP_403_FORBIDDEN)

    filename = str(request.data.get('filename') or '')
    size = _int_or_none(request.data.get('size')) or 0
    sha256 = str(request.data.get('sha256') or '')[:64]
    skipped = _truthy(request.data.get('skipped'))
    reason = str(request.data.get('reason') or '')[:50]
    upload = request.FILES.get('file')
    if not skipped and upload is None:
        return Response(api_response(code=400, message='缺少产物文件'),
                        status=status.HTTP_400_BAD_REQUEST)

    try:
        meta = file_service.save_artifact(
            agent.project_id, session.id, filename, upload,
            expected_size=size, sha256=sha256, skipped=skipped, reason=reason)
    except file_service.FileTooLarge as e:
        logger.warning(f'产物回传超限: agent={agent.id}, project={agent.project_id}, '
                       f'filename={filename}, status=413')
        return Response(
            api_response(code=413, message=str(e), data={'code': 'size_exceeded'}),
            status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
    except (ValueError, file_service.InvalidFilename) as e:
        return Response(api_response(code=400, message=str(e)),
                        status=status.HTTP_400_BAD_REQUEST)

    artifact_ref = meta['artifact_ref']
    AgentFileArtifact.objects.create(
        session=session,
        step_id=_int_or_none(request.data.get('step_id')),
        action='download',
        filename=meta['filename'] or artifact_ref.rsplit('/', 1)[-1],
        size=meta['size'],
        sha256=meta['sha256'],
        artifact_ref=artifact_ref,
        skipped=meta['skipped'],
        reason=meta['reason'],
    )
    logger.info(f'产物已回传: agent={agent.id}, project={agent.project_id}, '
                f'session={session.id}, filename={filename}, status=200')
    return Response(api_response(data={
        'accepted': True,
        'artifact_ref': artifact_ref,
    }))
