import json
import logging
import tarfile
import zipfile
from pathlib import Path

from django.conf import settings
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from apps.core.models import Project
from apps.core.permissions import project_request_allowed
from apps.core.utils.response import api_response

logger = logging.getLogger(__name__)

PACKAGE_PLATFORMS = {
    'windows-x64': {
        'label': 'Windows x64（预研版）',
        'description': '免 Python、pip 依赖和浏览器安装；已在 Windows 11 验证，Windows 10 仍待干净桌面验收。',
        'filename': 'agent-windows-x64.zip',
        'archive_format': 'zip',
        'content_type': 'application/zip',
        'release_status': 'preview',
    },
    'kylin-v10-arm64': {
        'label': '麒麟 V10 ARM64（预研版）',
        'description': '免 Python、pip 依赖和浏览器安装；已在麒麟 V10 ARM64 真实桌面及断网环境验证。',
        'filename': 'agent-kylin-v10-arm64.tar.gz',
        'archive_format': 'tar.gz',
        'content_type': 'application/gzip',
        'release_status': 'preview',
    },
}


def _project_or_error(request, project_id):
    project = get_object_or_404(Project, id=project_id)
    if not project_request_allowed(request, project):
        return None, Response(api_response(code=403, message='无权限下载'),
                              status=status.HTTP_403_FORBIDDEN)
    return project, None


def _read_manifest(path, archive_format):
    if archive_format == 'tar.gz':
        with tarfile.open(path, 'r:gz') as package:
            members = {member.name: member for member in package.getmembers()}
            member = members.get('manifest.json') or members.get('agent-kylin/manifest.json')
            if member is None:
                raise KeyError('manifest.json')
            return json.load(package.extractfile(member))
    with zipfile.ZipFile(path) as package:
        return json.loads(package.read('manifest.json'))


def _package_info(platform):
    definition = PACKAGE_PLATFORMS[platform]
    result = {
        'platform': platform,
        'label': definition['label'],
        'description': definition['description'],
        'filename': definition['filename'],
        'release_status': definition['release_status'],
        'available': False,
        'size': None,
        'build_id': None,
        'agent_version': None,
    }
    if definition['release_status'] == 'pending':
        return result, None

    path = Path(settings.AGENT_PACKAGE_ROOT) / definition['filename']
    if not path.is_file():
        return result, path
    try:
        manifest = _read_manifest(path, definition['archive_format'])
        if manifest.get('platform') != platform or manifest.get('release_status') != 'preview':
            raise ValueError('Agent 包平台或发布状态不匹配')
    except (OSError, ValueError, KeyError, json.JSONDecodeError,
            zipfile.BadZipFile, tarfile.TarError, EOFError):
        logger.warning('Agent 包校验失败: platform=%s', platform, exc_info=True)
        return result, path

    result.update({
        'available': True,
        'size': path.stat().st_size,
        'build_id': manifest.get('build_id'),
        'agent_version': manifest.get('agent_version'),
    })
    return result, path


@api_view(['GET'])
def agent_package_list(request, project_id):
    _, error = _project_or_error(request, project_id)
    if error:
        return error
    return Response(api_response(data={
        'platforms': [_package_info(platform)[0] for platform in PACKAGE_PLATFORMS],
    }))


@api_view(['GET'])
def agent_package_download(request, project_id, platform):
    _, error = _project_or_error(request, project_id)
    if error:
        return error
    if platform not in PACKAGE_PLATFORMS:
        return Response(api_response(code=400, message='不支持的平台或架构'),
                        status=status.HTTP_400_BAD_REQUEST)
    info, path = _package_info(platform)
    if not info['available']:
        return Response(api_response(code=503, message='该平台 Agent 包尚未发布或校验失败'),
                        status=status.HTTP_503_SERVICE_UNAVAILABLE)
    response = FileResponse(path.open('rb'), content_type=PACKAGE_PLATFORMS[platform]['content_type'],
                            as_attachment=True, filename=path.name)
    response['X-Accel-Buffering'] = 'no'
    return response
