"""批量拾取端点（US-SUITE-03 A-4~A-7）：发起/进度/确认回填/续跑/取消。

口径：项目成员鉴权与既有 suite 端点同族（不存在 404 / 无权限 403），统一 api_response；
业务规则全部委托 batch_pick_service（视图只做参数与权限）。
"""
from django.core.exceptions import ValidationError
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from apps.core.permissions import project_request_allowed
from apps.core.utils.response import api_response
from apps.ui_auto.models import BatchPickTask, SuiteRun
from apps.ui_auto.services import batch_pick_service
from apps.ui_auto.services.batch_pick_service import BatchPickConflict


def _suite_run_or_err(request, suite_run_id):
    try:
        suite_run = (SuiteRun.objects.select_related('suite', 'suite__project')
                     .get(id=suite_run_id))
    except SuiteRun.DoesNotExist:
        return None, Response(api_response(code=404, message='运行记录不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, suite_run.suite.project):
        return None, Response(api_response(code=403, message='无权访问该运行记录'),
                              status=status.HTTP_403_FORBIDDEN)
    return suite_run, None


def _task_or_err(request, task_id):
    try:
        task = (BatchPickTask.objects.select_related('project', 'agent', 'suite_run')
                .get(id=task_id))
    except BatchPickTask.DoesNotExist:
        return None, Response(api_response(code=404, message='批量拾取任务不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, task.project):
        return None, Response(api_response(code=403, message='无权访问该批量拾取任务'),
                              status=status.HTTP_403_FORBIDDEN)
    return task, None


def _validation_error_response(exc):
    """服务层 ValidationError → 400，多条消息用分号合并。"""
    messages = getattr(exc, 'messages', None) or [str(exc)]
    return Response(api_response(code=400, message='；'.join(str(m) for m in messages)),
                    status=status.HTTP_400_BAD_REQUEST)


@api_view(['POST'])
def batch_pick_create(request, suite_run_id):
    """A-4：勾选失败步骤 → 按登录态拆批 → 下发 Agent（空勾选 400，Agent 忙 409）。"""
    suite_run, err = _suite_run_or_err(request, suite_run_id)
    if err:
        return err
    data = request.data if hasattr(request.data, 'get') else {}
    items = data.get('items')
    if not isinstance(items, list) or not items:
        return Response(api_response(code=400, message='请选择要拾取的失败步骤'),
                        status=status.HTTP_400_BAD_REQUEST)
    try:
        task = batch_pick_service.create_task(
            suite_run, items, request.user,
            agent_id=data.get('agent_id'), url=data.get('url'))
    except ValidationError as exc:
        return _validation_error_response(exc)
    except BatchPickConflict as exc:
        return Response(api_response(code=409, message=str(exc)),
                        status=status.HTTP_409_CONFLICT)
    return Response(api_response(message='批量拾取已发起',
                                 data=batch_pick_service.serialize_task(task)),
                    status=status.HTTP_202_ACCEPTED)


@api_view(['GET'])
def batch_pick_detail(request, task_id):
    """A-5：任务进度（批次汇总 + 项列表，前端轮询/WS 推送后刷新）。"""
    task, err = _task_or_err(request, task_id)
    if err:
        return err
    return Response(api_response(data=batch_pick_service.serialize_task(task)))


@api_view(['POST'])
def batch_pick_confirm(request, task_id):
    """A-6：拾取结果确认回填（幂等）：定位入库 + 步骤绑元素 + 留痕。"""
    task, err = _task_or_err(request, task_id)
    if err:
        return err
    counts = batch_pick_service.confirm_task(task, request.user)
    return Response(api_response(message='回填完成', data=counts))


@api_view(['POST'])
def batch_pick_resume(request, task_id):
    """续跑（仅 paused/partial/failed）：保留已拾取结果，失败/超时项重新下发。"""
    task, err = _task_or_err(request, task_id)
    if err:
        return err
    try:
        batch_pick_service.resume_task(task)
    except BatchPickConflict as exc:
        return Response(api_response(code=409, message=str(exc)),
                        status=status.HTTP_409_CONFLICT)
    task.refresh_from_db()
    return Response(api_response(message='已续跑', data=batch_pick_service.serialize_task(task)))


@api_view(['POST'])
def batch_pick_cancel(request, task_id):
    """取消：停派发线程与当前 pick 会话（幂等）。"""
    task, err = _task_or_err(request, task_id)
    if err:
        return err
    batch_pick_service.cancel_task(task)
    task.refresh_from_db()
    return Response(api_response(message='已取消', data=batch_pick_service.serialize_task(task)))
