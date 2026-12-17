"""debug 步骤解释器（US-VERIFY-03 BR-8 拍板）：ORM 适配薄层，执行语义委托共享核。

动作分派、变量渲染、断言、受限提取、对话框、标签页和 deadline／取消只在
`client_runtime.public.step_executor` 实现一次；本模块只保留服务端专属部分：

- `DebugPlatformClient`：debug 内联 client（healed_* 族最小契约 get_element/self_heal，
  读取直连 ORM、回写复用 element_channel 共享服务，无 HTTP/Token——debug 进程内闭环）；
- `StepContext`：debug/auth 回放上下文（element_provider 直连 ORM，不渲染变量）；
- `step_payload`：ORM `RecordStep` → 共享核纯 JSON 步骤；
- 上传取件目录按 `settings.CLIENT_ROOT` 解析（服务端路径知识不上移共享核）。

调试保真口径：不做 unique_input 唯一化（调试=验证真实录制值）；掩码 input 用创建时
提交的 secrets 首键值替换（BR-5 内存态，不落库）；key_press focus 形态同生成端。
"""
import logging
from pathlib import Path

from django.conf import settings

from apps.ui_auto.models import Element, RecordStep
from apps.ui_auto.services.element_channel import SelfHealRejected, apply_self_heal

from client_runtime.public import step_executor
from client_runtime.public.step_executor import (
    ActionContext, DialogPolicy, UploadDirFileProvider,
)

logger = logging.getLogger(__name__)

# 兼容别名：既有调用方/测试按 debug_interpreter 导入的等待实现与对话框期望提取
_paced_wait = step_executor.paced_wait
dialog_expectations_of = step_executor.dialog_expectations_of


class DebugPlatformClient:
    """debug 内联 client：healed_* 族最小契约（get_element/self_heal），无 HTTP/Token。

    与 HTTP PlatformClient 返回同字段（method/value/elem_index/tag_html/frame_chain）；
    自愈回写复用 ``element_channel.apply_self_heal``（与 Client/Agent 通道同口径：审计 +
    ``locators_version`` 自增 + tag_html 基准刷新），run_id=None 表示 debug/前置非正式执行。
    """

    def get_element(self, element_id: int) -> dict:
        el = Element.objects.get(id=element_id)
        # US-ELEM-04：停用元素执行前阻断（debug/auth 回放同脚本通路文案），
        # 抛错由 worker 层按步骤失败收口（游标不进位）
        if el.disabled:
            raise RuntimeError(f'元素『{el.name}』已停用，请改绑')
        return {
            'method': el.method, 'value': el.value, 'elem_index': el.elem_index or 0,
            'name': el.name or '',  # 报告人话描述（与 HTTP PlatformClient 同字段）
            'tag_html': el.tag_html or '',
            'frame_chain': (el.extra or {}).get('frame_chain') or [],
            'locators': el.locators or [],  # US-REPAIR-01：备用定位候选
        }

    def self_heal(self, element_id: int, method: str, value: str,
                  confidence: float, run_id=None, tag_html: str = ''):
        # 契约与 HTTP PlatformClient.self_heal 对齐（#42：tag_html 随行刷新基准快照，
        # 空串/缺省不动旧值）；回写口径不在本层重写一遍，统一走共享服务
        project_id = (Element.objects.filter(id=element_id)
                      .values_list('project_id', flat=True).first())
        if project_id is None:
            return {'updated': 0}
        payload = {'method': method, 'value': value, 'confidence': confidence}
        if run_id:
            payload['run_id'] = run_id
        if tag_html:
            payload['tag_html'] = tag_html
        try:
            apply_self_heal(project_id, element_id, payload)
        except SelfHealRejected as exc:
            # 动作已执行成功：回写被拒不按步骤失败收口，也绝不静默——冲突随结果带出
            logger.warning(f'debug 自愈回写未生效: element={element_id}, '
                           f'code={exc.code}, message={exc.message}')
            return {'updated': False, 'code': exc.code, 'conflict': exc.message}
        logger.info(f'debug 自愈回写: element={element_id}, {method}={value}, confidence={confidence}')
        return {'updated': 1}


class StepContext(ActionContext):
    """单步执行上下文：worker 持有并随 switch_tab 更新。

    deadline/stop_event（US-RECORD-05）：前置链总预算与中止信号；debug 等调用方
    不传时均为 None，等待步行为不变。debug/auth 回放不传 render_context → 不渲染变量。
    """

    def __init__(self, page, secrets: dict = None, run_id=None, case_id=None,
                 deadline=None, stop_event=None):
        client = DebugPlatformClient()
        super().__init__(page, element_provider=client, secrets=secrets,
                         deadline=deadline, stop_event=stop_event,
                         dialog_policy=DialogPolicy(), run_id=run_id,
                         case_id=case_id)
        self.client = client


def upload_dir_provider(project_id) -> UploadDirFileProvider:
    """上传取件目录（项目 files/；服务端 CLIENT_ROOT 口径只在本层出现）。"""
    return UploadDirFileProvider(
        Path(settings.CLIENT_ROOT) / f'client_{project_id}' / 'files')


def step_payload(step: RecordStep) -> dict:
    """ORM 步骤 → 共享核归一化步骤（字段白名单见 step_executor.STEP_FIELDS）。"""
    return step_executor.normalize_step(step)


def execute_step(page, step: RecordStep, ctx: StepContext) -> dict:
    """执行单个步骤（BR-1：定位→动作；语义与生成端 _render_step 同口径）。

    返回 {'ok': bool, 'note'?: str, 'extracted'?: dict}；switch_tab 会更新 ctx.page
    （调用方须读回）。动作自身异常由调用方捕获（worker 层统一收口+截图）。
    """
    if page is not None:
        ctx.page = page
    payload = step_payload(step)
    if payload['action'] == 'upload':
        ctx.file_provider = upload_dir_provider(step.session.project_id)
    return step_executor.execute_step(ctx, payload)
