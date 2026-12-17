"""AI 能力 API（挂 /api/v1/core/ai/ 前缀）。

端点：
- GET  /api/v1/core/ai/providers/          Provider 列表与当前配置
- PUT  /api/v1/core/ai/provider/           切换 Provider（仅管理员）
- POST /api/v1/core/ai/tasks/              提交生成任务（202）
- GET  /api/v1/core/ai/tasks/{id}/         轮询任务状态

权限：
- tasks：项目成员可提交与查询（user_can_access_project）
- providers 列表：登录用户
- provider 切换：仅 is_staff 管理员
"""
import logging

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.core.models import Project
from apps.core.permissions import user_can_access_project
from apps.core.utils.response import api_response

from apps.core.ai_service.models import AIGenerationTask, AIProviderConfig
from apps.core.ai_service.providers import get_provider_class, list_providers
from apps.core.ai_service.serializers import (
    AIGenerationTaskSerializer, AIProviderConfigSerializer,
    SubmitTaskSerializer, SwitchProviderSerializer,
)
from apps.core.ai_service.tasks import ConcurrencyLimitError, submit_generation_task

logger = logging.getLogger(__name__)


# ============ Provider 相关 ============

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def provider_list(request):
    """GET /api/v1/core/ai/providers/ — 可用 Provider 列表 + 当前配置。"""
    conf = AIProviderConfig.get_solo()
    return Response(api_response(data={
        'providers': list_providers(),
        'current': AIProviderConfigSerializer(conf).data,
    }))


@api_view(['PUT'])
@permission_classes([IsAuthenticated])
def provider_switch(request):
    """PUT /api/v1/core/ai/provider/ — 切换 Provider（仅管理员）。

    请求体：{current_provider, model?, base_url?, extra?}
    """
    if not request.user.is_staff:
        return Response(
            api_response(code=403, message='仅管理员可切换 Provider'),
            status=status.HTTP_403_FORBIDDEN,
        )

    serializer = SwitchProviderSerializer(data=request.data)
    if not serializer.is_valid():
        return Response(
            api_response(code=400, message='参数错误', data=serializer.errors),
            status=status.HTTP_400_BAD_REQUEST,
        )

    data = serializer.validated_data
    provider_name = data['current_provider']

    try:
        get_provider_class(provider_name)
    except KeyError:
        return Response(
            api_response(code=400, message=f'Provider "{provider_name}" 未注册'),
            status=status.HTTP_400_BAD_REQUEST,
        )

    conf = AIProviderConfig.get_solo()
    conf.current_provider = provider_name
    conf.model = data.get('model', '')
    conf.base_url = data.get('base_url', '')
    conf.extra = data.get('extra', {})
    conf.save()

    logger.info(
        f'Provider 已切换: provider={provider_name}, model={conf.model}, '
        f'by user={request.user.username}'
    )
    return Response(api_response(
        message='Provider 已切换',
        data=AIProviderConfigSerializer(conf).data,
    ))


# ============ 任务相关 ============

@api_view(['POST'])
@permission_classes([IsAuthenticated])
def task_submit(request):
    """POST /api/v1/core/ai/tasks/ — 提交 AI 生成任务。

    请求体：{project_id, input_payload, task_type?, provider_name?}
    返回：202 + {task_id, status}
    """
    serializer = SubmitTaskSerializer(data=request.data)
    if not serializer.is_valid():
        return Response(
            api_response(code=400, message='参数错误', data=serializer.errors),
            status=status.HTTP_400_BAD_REQUEST,
        )

    data = serializer.validated_data
    project = get_object_or_404(Project, id=data['project_id'])

    if not user_can_access_project(request.user, project):
        return Response(
            api_response(code=403, message='无权访问该项目'),
            status=status.HTTP_403_FORBIDDEN,
        )

    if data['task_type'] == 'intent_to_steps':
        intent = data['input_payload'].get('intent')
        intent = intent.strip() if isinstance(intent, str) else ''
        if not intent:
            return Response(
                api_response(code=400, message='测试意图（input_payload.intent）必填'),
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(intent) > 2000:
            return Response(
                api_response(code=400, message='测试意图过长（不超过 2000 字符）'),
                status=status.HTTP_400_BAD_REQUEST,
            )

    try:
        task = submit_generation_task(
            project=project,
            user=request.user,
            input_payload=data['input_payload'],
            task_type=data['task_type'],
            provider_name=data.get('provider_name') or None,
        )
    except ConcurrencyLimitError:
        return Response(
            api_response(code=429, message='生成任务排队中，请稍后再试'),
            status=status.HTTP_429_TOO_MANY_REQUESTS,
        )
    return Response(
        api_response(
            message='任务已提交',
            data={'task_id': task.id, 'status': task.status},
        ),
        status=status.HTTP_202_ACCEPTED,
    )


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def task_detail(request, task_id):
    """GET /api/v1/core/ai/tasks/{id}/ — 查询任务状态与结果。"""
    task = get_object_or_404(AIGenerationTask, id=task_id)

    if not user_can_access_project(request.user, task.project):
        return Response(
            api_response(code=403, message='无权访问该任务'),
            status=status.HTTP_403_FORBIDDEN,
        )

    return Response(api_response(data=AIGenerationTaskSerializer(task).data))


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def task_by_session(request):
    """GET /api/v1/core/ai/tasks/by-session/?session_id=<id> — 按录制会话查最近 AI 任务。

    任务与会话无外键：payload 步骤含 RecordStep 的 session 字段（录制会话 id），
    据此在项目最近任务中回查（Python 侧匹配，量级小无需 JSON 查询）。
    重新进入会话页时前端用它恢复 AI 任务卡（此前任务态只存页面内存，重进即丢）。
    """
    try:
        session_id = int(request.query_params.get('session_id') or 0)
    except (TypeError, ValueError):
        session_id = 0
    if not session_id:
        return Response(
            api_response(code=400, message='session_id 必填'),
            status=status.HTTP_400_BAD_REQUEST,
        )

    from apps.ui_auto.models import RecordSession
    session = get_object_or_404(RecordSession, id=session_id)
    if not user_can_access_project(request.user, session.project):
        return Response(
            api_response(code=403, message='无权访问该会话'),
            status=status.HTTP_403_FORBIDDEN,
        )

    for task in AIGenerationTask.objects.filter(project=session.project).order_by('-id')[:50]:
        payload = task.input_payload or {}
        # 主关联键：payload.session_id（提交时落）；兼容键：payload.steps[0].session（如有）
        steps = payload.get('steps') or []
        if (str(payload.get('session_id')) == str(session_id)
                or (steps and str(steps[0].get('session')) == str(session_id))):
            return Response(api_response(data=AIGenerationTaskSerializer(task).data))
    return Response(api_response(data=None))
