"""内部文件服务 API（#96 PR-1）：项目素材区 + 产物下载 + 会话产物元数据。

鉴权：登录 session + ``user_can_access_project``（项目不存在 404 / 非成员 403）。
"""
import logging

from django.http import FileResponse
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from apps.core.models import Project
from apps.core.permissions import project_request_allowed
from apps.core.utils.response import api_response
from apps.ui_auto.models import AgentFileArtifact, RecordSession
from apps.ui_auto.services import file_service

logger = logging.getLogger(__name__)


def _project_or_err(request, project_id):
    project = Project.objects.filter(id=project_id).first()
    if project is None:
        return None, Response(api_response(code=404, message='项目不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, project):
        return None, Response(api_response(code=403, message='无权访问该项目'),
                              status=status.HTTP_403_FORBIDDEN)
    return project, None


def _too_large(message, code='file_too_large'):
    return Response(api_response(code=413, message=message, data={'code': code}),
                    status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)


@api_view(['GET', 'POST'])
def project_files(request, project_id):
    """GET 列表（name/size/mtime + usage/quota）；POST multipart ``file``（支持多文件）。"""
    project, err = _project_or_err(request, project_id)
    if err:
        return err

    if request.method == 'GET':
        return Response(api_response(data={
            'files': file_service.list_files(project.id),
            'usage': file_service.files_usage_bytes(project.id),
            'quota': file_service.quota_bytes(),
        }))

    uploads = request.FILES.getlist('file')
    if not uploads:
        return Response(api_response(code=400, message='未找到上传文件'),
                        status=status.HTTP_400_BAD_REQUEST)

    saved = []
    for uploaded in uploads:
        try:
            saved.append(file_service.save_upload(project.id, uploaded))
        except file_service.InvalidFilename as e:
            return Response(api_response(code=400, message=str(e)),
                            status=status.HTTP_400_BAD_REQUEST)
        except file_service.FileTooLarge as e:
            return _too_large(str(e))
        except file_service.QuotaExceeded as e:
            return _too_large(str(e), code='quota_exceeded')
        except file_service.QuotaBusy as e:
            return Response(api_response(code=503, message=str(e),
                                         data={'code': 'quota_busy'}),
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)

    logger.info(f'项目文件上传: project={project.id}, 操作人={request.user.username}, '
                f'文件={[item["name"] for item in saved]}')
    return Response(api_response(message='上传成功', data={'files': saved}))


@api_view(['DELETE'])
def project_file_delete(request, project_id, name):
    """删除素材文件；文件名非法 400，不存在 404。"""
    project, err = _project_or_err(request, project_id)
    if err:
        return err
    try:
        file_service.delete_file(project.id, name)
    except file_service.InvalidFilename as e:
        return Response(api_response(code=400, message=str(e)),
                        status=status.HTTP_400_BAD_REQUEST)
    except FileNotFoundError:
        return Response(api_response(code=404, message='文件不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    return Response(api_response(message='删除成功', data={'deleted': name}))


@api_view(['GET'])
def project_artifact(request, project_id, ref):
    """产物下载：ref 必须是 ``downloads/<sid>/<file>`` 且 session 属本项目。

    文件已被 7 天清理任务删除 → 410 ``artifact_expired``（不是裸 404）。
    """
    project, err = _project_or_err(request, project_id)
    if err:
        return err
    try:
        session_id, path = file_service.artifact_path(project.id, ref)
    except (ValueError, FileNotFoundError, file_service.InvalidFilename):
        return Response(api_response(code=400, message='产物引用不合法'),
                        status=status.HTTP_400_BAD_REQUEST)
    if not RecordSession.objects.filter(
            id=session_id, project_id=project.id).exists():
        return Response(api_response(code=404, message='产物所属会话不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not path.is_file():
        return Response(
            api_response(code=410, message='产物已过期清理',
                         data={'code': 'artifact_expired'}),
            status=status.HTTP_410_GONE)

    response = FileResponse(
        open(path, 'rb'), content_type='application/octet-stream',
        as_attachment=True, filename=path.name)
    response['X-Content-Type-Options'] = 'nosniff'
    response['X-Accel-Buffering'] = 'no'
    return response


@api_view(['GET'])
def record_session_file_artifacts(request, session_id):
    """会话产物元数据列表（PR-3 会话详情「文件产物」抽屉数据源）。"""
    session = (RecordSession.objects.select_related('project')
               .filter(id=session_id).first())
    if session is None:
        return Response(api_response(code=404, message='录制会话不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, session.project):
        return Response(api_response(code=403, message='无权访问该会话'),
                        status=status.HTTP_403_FORBIDDEN)

    rows = AgentFileArtifact.objects.filter(session=session).order_by('-id')
    results = [{
        'id': row.id,
        'name': row.filename,
        'size': row.size,
        'sha256': row.sha256,
        'ref': row.artifact_ref,
        'action': row.action,
        'skipped': row.skipped,
        'reason': row.reason,
        'created_at': row.created_at.isoformat(),
    } for row in rows]
    return Response(api_response(data={'results': results, 'count': len(results)}))
