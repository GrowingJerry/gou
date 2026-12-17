"""点选式元素拾取端点（US-REPAIR-02）：发起/轮询/确认回填/取消。

双落点（拍板 a）：步骤已关联元素（step.element，发起时快照入拾取 state）→ 改库
（Element 主定位 + elem_index + tag_html（#55）+ locators + frame_chain 入 extra +
locators_version 自增 + ElementChangeLog(source='repick', confidence=1.0)），
返回影响摘要「该元素被 N 个步骤引用」；
未关联 → 回填步骤本身（method/value/elem_index + extra.frame_chain + locators 沉淀）。
US-SUITE-03：元素级入口（元素库/报告页）不依赖步骤，step_id 为 None 时直接走元素落点。
幂等：新值与现状完全相同 → 提示「已更新为相同定位」不写审计/不涨版本；确认后浏览器收口。
"""
import logging

from django.db import transaction
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from apps.core.permissions import project_request_allowed
from apps.core.utils.response import api_response
from apps.ui_auto.models import Element, ElementChangeLog, RecordStep
from apps.ui_auto.recorder_views import (
    _get_project_or_err, _get_step_or_err, _parse_agent,
)
from apps.ui_auto.services import agent_service
from apps.ui_auto.services.repick_service import (
    TERMINAL_STATUSES, RepickConflictError, RepickService,
)

logger = logging.getLogger(__name__)

# 模块级单例：拾取登记表需跨请求共享
repick_service = RepickService()

PICKED_KEYS = ('method', 'value', 'elem_index', 'locators',
               'tag_html', 'text', 'frame_chain', 'page_url')


def _agent_error_response(exc):
    """#100：Agent 通道错误映射——离线/忙 409（离线显式引导，不静默回退）、通道 503。"""
    if isinstance(exc, agent_service.AgentOffline):
        return Response(api_response(code=409, message='无可用 Agent，请本机安装或回服务机操作'),
                        status=status.HTTP_409_CONFLICT)
    if isinstance(exc, agent_service.AgentSessionBusy):
        return Response(api_response(code=409, message=str(exc)),
                        status=status.HTTP_409_CONFLICT)
    return Response(api_response(code=503, message=str(exc)),
                    status=status.HTTP_503_SERVICE_UNAVAILABLE)


@api_view(['POST'])
def record_step_repick(request, step_id):
    """发起重新拾取：门禁（停录/互斥/并发预算/项目成员）→ 干净浏览器等待点选。

    #100：body 增可选 agent——携带时下发到用户本机 Agent（远程形态）；
    不带 = 服务端本机 headed（单机形态，零回归锚）。
    """
    step, err = _get_step_or_err(request, step_id)
    if err:
        return err
    if step.session.status == 'recording':
        return Response(api_response(code=400, message='录制中不可重新拾取，请先停止录制'),
                        status=status.HTTP_400_BAD_REQUEST)
    if not (step.session.host or '').strip():
        return Response(api_response(code=400, message='会话未配置目标环境，无法拾取'),
                        status=status.HTTP_400_BAD_REQUEST)
    agent, err = _parse_agent(request, step.session.project)
    if err:
        return err
    try:
        repick_id = repick_service.start_repick(step, agent=agent)
    except RepickConflictError as e:
        return Response(api_response(code=409, message=str(e)),
                        status=status.HTTP_409_CONFLICT)
    except (agent_service.AgentOffline, agent_service.AgentSessionBusy,
            agent_service.AgentChannelUnavailable) as e:
        return _agent_error_response(e)
    except RuntimeError as e:
        msg = str(e)
        if '录制中' in msg:
            code, http = 400, status.HTTP_400_BAD_REQUEST
        elif '未部署' in msg:
            code, http = 500, status.HTTP_500_INTERNAL_SERVER_ERROR
        else:  # 目标环境不可达/浏览器启动失败
            code, http = 502, status.HTTP_502_BAD_GATEWAY
        return Response(api_response(code=code, message=msg), status=http)
    logger.info(f'重新拾取已发起: step={step_id}, repick={repick_id}, '
                f'agent={agent.id if agent else "local"}')
    message = ('拾取浏览器已在 Agent 设备打开，请在其中点选目标元素' if agent is not None
               else '拾取浏览器已打开，请在其中点选目标元素')
    return Response(api_response(message=message, data={'repick_id': repick_id}))


@api_view(['POST'])
def element_repick(request, element_id):
    """元素级重新拾取（US-SUITE-03）：元素库/报告页发起，不依赖录制步骤。

    body：{url?, agent?}——url 不传时回退元素首个绑定步骤的会话 host，全空 400；
    agent（#100）携带时下发到用户本机 Agent，不带 = 服务端本机 headed。
    """
    element = Element.objects.select_related('project').filter(id=element_id).first()
    if element is None:
        return Response(api_response(code=400, message='元素不存在或已删除'),
                        status=status.HTTP_400_BAD_REQUEST)
    if not project_request_allowed(request, element.project):
        return Response(api_response(code=403, message='无权访问该项目'),
                        status=status.HTTP_403_FORBIDDEN)
    url = str(request.data.get('url') or '').strip()
    agent, err = _parse_agent(request, element.project)
    if err:
        return err
    try:
        repick_id = repick_service.start_repick(element=element, url=url, agent=agent)
    except ValueError as e:
        return Response(api_response(code=400, message=str(e)),
                        status=status.HTTP_400_BAD_REQUEST)
    except RepickConflictError as e:
        return Response(api_response(code=409, message=str(e)),
                        status=status.HTTP_409_CONFLICT)
    except (agent_service.AgentOffline, agent_service.AgentSessionBusy,
            agent_service.AgentChannelUnavailable) as e:
        return _agent_error_response(e)
    except RuntimeError as e:
        msg = str(e)
        if '未部署' in msg:
            code, http = 500, status.HTTP_500_INTERNAL_SERVER_ERROR
        else:  # 目标环境不可达/浏览器启动失败
            code, http = 502, status.HTTP_502_BAD_GATEWAY
        return Response(api_response(code=code, message=msg), status=http)
    logger.info(f'元素级拾取已发起: element={element_id}, repick={repick_id}, '
                f'agent={agent.id if agent else "local"}')
    message = ('拾取浏览器已在 Agent 设备打开，请在其中点选目标元素' if agent is not None
               else '拾取浏览器已打开，请在其中点选目标元素')
    return Response(api_response(message=message, data={'repick_id': repick_id}))


@api_view(['GET'])
def repick_status(request, repick_id):
    """轮询拾取状态（waiting/picked/completed/cancelled/timeout/failed + picked 载荷）。"""
    entry = repick_service.get_picking(repick_id)
    if not entry:
        return Response(api_response(code=404, message='拾取会话不存在或已结束'),
                        status=status.HTTP_404_NOT_FOUND)
    _, err = _get_project_or_err(request, entry['state']['project_id'])  # 仅项目成员+staff
    if err:
        return err
    state = entry['state']
    data = {'status': state['status'], 'step_id': state['step_id']}
    if state['status'] == 'picked' and isinstance(state.get('picked'), dict):
        picked = state['picked']
        data['picked'] = {k: picked[k] for k in PICKED_KEYS if k in picked}
    return Response(api_response(data=data))


@api_view(['POST'])
def repick_confirm(request, repick_id):
    """两段式确认回填（双落点拍板 a）：picked 载荷落库 → 浏览器收口 completed。"""
    entry = repick_service.get_picking(repick_id)
    if not entry:
        return Response(api_response(code=400, message='拾取会话不存在或已结束（浏览器可能已被关闭/超时回收）'),
                        status=status.HTTP_400_BAD_REQUEST)
    _, err = _get_project_or_err(request, entry['state']['project_id'])
    if err:
        return err
    state = entry['state']
    if state['status'] in TERMINAL_STATUSES:
        return Response(api_response(code=400, message=f"拾取会话已结束（{state['status']}），请重新发起拾取"),
                        status=status.HTTP_400_BAD_REQUEST)
    if state['status'] != 'picked' or not isinstance(state.get('picked'), dict):
        return Response(api_response(code=400, message='尚未拾取到新元素，请先在浏览器中点选'),
                        status=status.HTTP_400_BAD_REQUEST)

    # US-SUITE-03：元素级拾取无步骤上下文（step_id=None），直接走元素落点
    step = None
    if state.get('step_id'):
        step = RecordStep.objects.select_related('session').filter(id=state['step_id']).first()
        if step is None:
            return Response(api_response(code=400, message='步骤不存在或已删除，请刷新后重试'),
                            status=status.HTTP_400_BAD_REQUEST)

    picked = state['picked']
    method = str(picked.get('method') or '').strip()
    value = str(picked.get('value') or '').strip()
    if not method or not value:
        return Response(api_response(code=400, message='拾取载荷缺少定位（method/value），请重新拾取'),
                        status=status.HTTP_400_BAD_REQUEST)
    try:
        elem_index = max(0, int(picked.get('elem_index') or 0))
    except (TypeError, ValueError):
        elem_index = 0
    locators = picked.get('locators') if isinstance(picked.get('locators'), list) else []
    frame_chain = picked.get('frame_chain') if isinstance(picked.get('frame_chain'), list) else []

    if state.get('element_id'):
        return _confirm_to_element(repick_id, state, method, value, elem_index, locators,
                                   frame_chain, tag_html=str(picked.get('tag_html') or ''),
                                   user=request.user)
    return _confirm_to_step(repick_id, step, method, value, elem_index, locators, frame_chain)


def _confirm_to_element(repick_id, state, method, value, elem_index, locators, frame_chain,
                        tag_html='', user=None):
    """落点一：步骤已关联元素 → 改库（全部引用步骤实时生效），写 repick 审计。

    #55：tag_html/elem_index 随行回填——tag_html 停留在远古快照会让 L3 自愈置信度
    代际衰减；elem_index 不落库则多同名节点场景回放恒取第 0 个错节点。
    幂等比较含 elem_index（定位语义字段）；tag_html 是快照元数据，仅其漂移不触发写审计。
    US-SUITE-03：真实改库分支 locators_version 自增（同值幂等分支不涨）。
    """
    element = Element.objects.filter(id=state['element_id']).first()
    if element is None:
        return Response(api_response(code=400, message='关联元素已被删除：请先在步骤上解除关联或重新入库，再发起拾取'),
                        status=status.HTTP_400_BAD_REQUEST)
    new_extra = dict(element.extra or {})
    if frame_chain:
        new_extra['frame_chain'] = frame_chain
    else:
        new_extra.pop('frame_chain', None)  # 重选为主文档元素时清掉过期 frame 链
    if (element.method == method and element.value == value
            and element.elem_index == elem_index
            and (element.locators or []) == locators and new_extra == (element.extra or {})):
        repick_service.complete_repick(repick_id)
        return Response(api_response(message='已更新为相同定位', data={
            'updated': 'element', 'element_id': element.id, 'same': True,
            'affected_steps': RecordStep.objects.filter(element_id=element.id).count(),
        }))
    with transaction.atomic():
        old_method, old_value = element.method, element.value
        element.method = method
        element.value = value
        element.elem_index = elem_index
        element.tag_html = tag_html[:500]  # Element.tag_html 上限 500（repicker.js 同口径截断）
        element.locators = locators
        element.extra = new_extra
        element.locators_version = (element.locators_version or 0) + 1  # 并发改库乐观锁版本
        element.save(update_fields=['method', 'value', 'elem_index', 'tag_html',
                                    'locators', 'extra', 'locators_version', 'updated_at'])
        ElementChangeLog.objects.create(
            element=element, element_name=element.name, project_id=element.project_id,
            action='update', operator=user,
            old_method=old_method, old_value=old_value,
            new_method=method, new_value=value, confidence=1.0, source='repick',
            created_by=user)
        affected = RecordStep.objects.filter(element_id=element.id).count()
    repick_service.complete_repick(repick_id)
    logger.info(f'拾取回填元素库: repick={repick_id}, element={element.id}, 引用步骤 {affected} 个')
    return Response(api_response(message=f'元素定位已更新，该元素被 {affected} 个步骤引用', data={
        'updated': 'element', 'element_id': element.id, 'affected_steps': affected,
    }))


def _confirm_to_step(repick_id, step, method, value, elem_index, locators, frame_chain):
    """落点二：未关联元素 → 回填步骤本身（locators/frame_chain 随行沉淀）。"""
    new_extra = dict(step.extra or {})
    if frame_chain:
        new_extra['frame_chain'] = frame_chain
    else:
        new_extra.pop('frame_chain', None)
    if (step.method == method and step.value == value and step.elem_index == elem_index
            and (step.locators or []) == locators and new_extra == (step.extra or {})):
        repick_service.complete_repick(repick_id)
        return Response(api_response(message='已更新为相同定位', data={
            'updated': 'step', 'step_id': step.id, 'same': True,
        }))
    with transaction.atomic():
        step.method = method
        step.value = value
        step.elem_index = elem_index
        step.locators = locators
        step.extra = new_extra
        step.save(update_fields=['method', 'value', 'elem_index', 'locators', 'extra', 'updated_at'])
    repick_service.complete_repick(repick_id)
    logger.info(f'拾取回填步骤: repick={repick_id}, step={step.id}, {method}={value[:80]}')
    return Response(api_response(message='步骤定位已回填', data={
        'updated': 'step', 'step_id': step.id,
    }))


@api_view(['POST'])
def repick_cancel(request, repick_id):
    """取消拾取：关浏览器不落库（幂等）。"""
    entry = repick_service.get_picking(repick_id)
    if entry:
        _, err = _get_project_or_err(request, entry['state']['project_id'])
        if err:
            return err
    repick_service.cancel_repick(repick_id)
    return Response(api_response(data={'cancelled': True}))
