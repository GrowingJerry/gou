"""测试集删除保护（US-SUITE-03 BR-4 + US-PLAN-01）：归档感知阻断。

US-PLAN-01 建表后已转为真实实现：
- 未被引用或仅被 archived 计划引用 → 放行（archived 阶段 suite 置空，卡片显示
  「测试集已删除」）；
- 被 active/draft 计划引用 → 阻断并回传计划清单（含归档入口）。

新增计划引用来源时只需扩展 ``find_blocking_plans`` 的查询体，视图与前端无需再改。
"""

BLOCKING_PLAN_STATUSES = ('draft', 'active')


def find_blocking_plans(suite_id):
    """返回阻断删除的计划清单：[{plan_id, plan_name, status}]。

    US-PLAN-01 起为真实检查：draft/active 计划引用阻断；archived 引用放行
    （阶段 suite 置空，卡片显示「测试集已删除」）。
    """
    from apps.ui_auto.models import PlanStage  # 延迟 import：guard 先于 Plan 模型被引用

    rows = (PlanStage.objects
            .filter(suite_id=suite_id, plan__status__in=BLOCKING_PLAN_STATUSES)
            .values('plan_id', 'plan__name', 'plan__status')
            .order_by('plan_id')
            .distinct())
    return [{'plan_id': row['plan_id'], 'plan_name': row['plan__name'],
             'status': row['plan__status']} for row in rows]


def blocking_payload(suite_id, plans):
    """409 响应体：阻断清单 + 归档快捷入口（计划列表页）。"""
    from apps.ui_auto.models import TestSuite

    project_id = (TestSuite.objects.filter(id=suite_id)
                  .values_list('project_id', flat=True).first())
    archive_url = f'/ui-auto/projects/{project_id}/plans' if project_id else ''
    return {
        'blocking_plans': plans,
        'archive_url': archive_url,
    }
