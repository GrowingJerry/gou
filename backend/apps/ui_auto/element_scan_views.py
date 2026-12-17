"""扫描建库接口（US-ELEM-03）：启动 / 轮询 / 暂存编辑 / 确认入库 / 取消。

项目作用域与鉴权完全复用 ``views._project_for_request``（404 项目不存在 / 403 非成员）；
scan_id 含项目 id 组键，跨项目访问按不存在处理（404，不泄漏他项目扫描存在性）。
日志只记项目与数量，不记 storage_state 与 URL query 敏感值（服务层统一脱敏）。
"""
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from apps.core.utils.response import api_response
from apps.ui_auto.services import element_scan
from apps.ui_auto.views import _project_for_request


def _scan_or_404(project, scan_id):
    scan = element_scan.get_scan(project.id, scan_id)
    if scan is None:
        return None, Response(api_response(code=404, message='扫描任务不存在或已过期'),
                              status=status.HTTP_404_NOT_FOUND)
    return scan, None


def _body(request):
    """请求体按 dict 取（非对象 JSON 视为空对象，避免 .get 抛 500）。"""
    return request.data if isinstance(request.data, dict) else {}


@api_view(['POST'])
def element_scan_create(request, project_id):
    """启动扫描：202 {scan_id,status}；URL/登录态不匹配 400；同项目并发或全局繁忙 409。"""
    project, err = _project_for_request(request, project_id)
    if err:
        return err
    body = _body(request)
    try:
        scan = element_scan.start_scan(
            project, request.user, body.get('url'), body.get('auth_profile_id'))
    except element_scan.ScanConflict as e:
        return Response(api_response(code=409, message=str(e)),
                        status=status.HTTP_409_CONFLICT)
    except ValueError as e:
        return Response(api_response(code=400, message=str(e)),
                        status=status.HTTP_400_BAD_REQUEST)
    return Response(
        api_response(message='扫描已开始',
                     data={'scan_id': scan['scan_id'], 'status': scan['status']}),
        status=status.HTTP_202_ACCEPTED)


@api_view(['GET', 'PATCH'])
def element_scan_detail(request, project_id, scan_id):
    """GET 轮询扫描状态/暂存区；PATCH 更新勾选、改名、删除（仅 ready 可改）。"""
    project, err = _project_for_request(request, project_id)
    if err:
        return err
    scan, err = _scan_or_404(project, scan_id)
    if err:
        return err

    if request.method == 'GET':
        return Response(api_response(data=element_scan.scan_payload(scan)))

    try:
        scan = element_scan.update_scan_items(scan, _body(request).get('items'))
    except ValueError as e:
        return Response(api_response(code=400, message=str(e)),
                        status=status.HTTP_400_BAD_REQUEST)
    return Response(api_response(message='暂存区已更新', data=element_scan.scan_payload(scan)))


@api_view(['POST'])
def element_scan_confirm(request, project_id, scan_id):
    """确认入库：未选中跳过 / 严格撞库 skipped / 逐条独立事务；重复确认返回首次结果。"""
    project, err = _project_for_request(request, project_id)
    if err:
        return err
    scan, err = _scan_or_404(project, scan_id)
    if err:
        return err
    try:
        result = element_scan.confirm_scan(scan, request.user)
    except ValueError as e:
        return Response(api_response(code=400, message=str(e)),
                        status=status.HTTP_400_BAD_REQUEST)
    return Response(api_response(
        message=f'入库完成：新建 {len(result["created"])} 个，'
                f'已存在 {len(result["skipped"])} 个，失败 {len(result["failed"])} 个',
        data=result))


@api_view(['POST'])
def element_scan_cancel(request, project_id, scan_id):
    """取消扫描/丢弃暂存：scanning 置标志由线程写回时丢弃，其余直接删除；重复取消幂等。"""
    project, err = _project_for_request(request, project_id)
    if err:
        return err
    element_scan.cancel_scan(project.id, scan_id)
    return Response(api_response(message='已取消', data={'cancelled': True}))
