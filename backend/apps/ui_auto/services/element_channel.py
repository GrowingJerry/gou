"""元素定位读取与自愈回写的共享口径（ZIP 客户端 / Agent 元素通道共用一份）。

两套通道鉴权不同（客户端 ``X-Client-Token`` / Agent 长期令牌），但**数据口径必须同源**：
载荷字段（候选权重、frame 链、停用态）与自愈回写（审计、``locators_version`` 自增、
``tag_html`` 基准刷新、唯一约束冲突拒绝、候选统计信号）只能在这里实现一次，避免各通道
各自演进。本地 debug/前置通道也调用本模块，不再单独直改 ORM。

项目隔离由调用方按各自令牌定域后传入 ``project``，本模块不做任何凭证/HTTP 处理。
"""
import logging

from django.db import IntegrityError, transaction

from apps.ui_auto.models import Element, ElementChangeLog, TestReport
from apps.ui_auto.services.candidate_stats import (
    norm_value, record_signal, stats_map_for_element,
)

logger = logging.getLogger(__name__)

# 项目内 method+value 唯一（uq_element_project_locator）冲突时的统一文案：
# 自愈定位与其它元素重复，写进去只会让定位语义变歧义，因此整笔不回写
LOCATOR_CONFLICT_MESSAGE = '该定位已存在对应元素（同一项目内 method+value 唯一），自愈回写未采纳'


class SelfHealRejected(Exception):
    """自愈回写被拒（已脱敏）：code/message 直接进 api_response。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _project_id(project):
    """项目作用域归一：Client/Agent 传 ``Project``，本地 debug/前置通道直连 ORM 传 id。"""
    return getattr(project, 'id', project)


def element_locator_payload(element) -> dict:
    """元素定位载荷（客户端 get_element 与 Agent 元素通道同形）。

    US-REPAIR-04：备用候选附历史权重（无记录=1.0）+ 全量统计透出；
    US-SELECTOR-03：frame 内元素的 frame 链（主文档为空数组）；
    US-ELEM-04：停用态透出（执行侧据此阻断报错）。
    """
    locator_stats = stats_map_for_element(element)
    locators = []
    for loc in (element.locators or []):
        if isinstance(loc, dict):
            loc = dict(loc)
            payload = locator_stats.get(
                f"{loc.get('method') or ''}|{norm_value(loc.get('value'))}")
            loc['weight'] = payload['weight'] if payload else 1.0
        locators.append(loc)
    return {
        'id': element.id,
        'name': element.name,
        'page': element.page,
        'method': element.method,
        'value': element.value,
        'tag_html': element.tag_html,
        'elem_index': element.elem_index,
        'locators': locators,
        'locator_stats': locator_stats,
        'frame_chain': (element.extra or {}).get('frame_chain') or [],
        'disabled': element.disabled,
    }


def apply_self_heal(project, element_id, data) -> dict:
    """自愈回写内核：行锁 → 审计 → 主定位/基准快照 → 版本自增 → 统计信号。

    ``project`` 可传 ``Project`` 实例或项目 id（本地 debug/前置通道直连 ORM）。
    错误按 ``SelfHealRejected(code, message)`` 抛出，由视图映射为 400/403/404/409。
    ``run_id`` 缺省（前置链、debug 直跑）只落审计、不计历史统计；D4：新定位与项目内
    其它元素的 method+value 相同时整笔不回写，按 409 明确报冲突（不留半套审计）。
    """
    with transaction.atomic():
        # 事务内加锁读取（select_for_update 必须在 atomic 内才生效）
        try:
            element = Element.objects.select_for_update().get(id=element_id)
        except Element.DoesNotExist:
            raise SelfHealRejected(404, '元素不存在') from None

        if _project_id(project) != element.project_id:
            raise SelfHealRejected(403, '无权修改此元素')
        if element.merged_into_id is not None:
            raise SelfHealRejected(409, '退役元素不可改库')

        new_method = data.get('method')
        new_value = data.get('value')
        confidence = float(data.get('confidence') or 0.0)
        run_id = data.get('run_id')
        # #42：命中节点快照随行回写（Element.tag_html 上限 500，截断防越界）
        new_tag_html = str(data.get('tag_html') or '')[:500]

        if not new_method or not new_value:
            raise SelfHealRejected(400, 'method 和 value 必填')

        # D4：唯一约束冲突不得静默——写进重复定位会让同项目内两个元素互相顶替，
        # 因此整笔放弃（不写审计、不涨版本、不动基准快照），由调用方呈现冲突
        if Element.objects.filter(project_id=element.project_id, method=new_method,
                                  value=new_value, merged_into__isnull=True).exclude(id=element.id).exists():
            raise SelfHealRejected(409, LOCATOR_CONFLICT_MESSAGE)

        # 审计日志（客户端/Agent 回写无用户，created_by 为空）
        ElementChangeLog.objects.create(
            element=element,
            element_name=element.name,
            project_id=element.project_id,
            action='update',
            operator=None,
            old_method=element.method,
            old_value=element.value,
            new_method=new_method,
            new_value=new_value,
            confidence=confidence,
            run_id=run_id,
            created_by=None,
        )
        element.method = new_method
        element.value = new_value
        # US-SUITE-03 R-1：执行期自愈同属定位写入口，版本随行自增
        element.locators_version = (element.locators_version or 0) + 1
        update_fields = ['method', 'value', 'locators_version', 'updated_at']
        if new_tag_html:
            # #42：基准 DOM 快照与当前页面版本保持一致，防自愈置信度代际衰减
            element.tag_html = new_tag_html
            update_fields.append('tag_html')
        try:
            element.save(update_fields=update_fields)
        except IntegrityError:
            # 并发竞态兜底：另一笔写入抢先占住同一定位 → 整笔回滚（审计一并不留）
            raise SelfHealRejected(409, LOCATOR_CONFLICT_MESSAGE) from None

    # US-REPAIR-04：自愈成功信号回流（失败静默，不影响回写主流程）。
    # #8③ 口径：只认正式执行通道——无 run_id（录制 debug/前置直跑）或试跑临时用例
    # （is_temp）的回写不计入历史统计
    try:
        heal_run = None
        if run_id:
            heal_run = TestReport.objects.filter(id=run_id).select_related('case').first()
        if heal_run and not (heal_run.case_id and heal_run.case and heal_run.case.is_temp):
            record_signal(element, new_method, new_value, 'success')
    except Exception:  # noqa: BLE001
        logger.exception(f'候选统计信号记录失败: element={element_id}')

    logger.info(f'元素 {element_id} 自愈回写成功: {new_method}:{new_value}, '
                f'confidence={confidence}')
    return {'updated': True}
