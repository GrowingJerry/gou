"""最近执行时间线（US-NAV-02 API-2）：单用户三源归并。

口径：PlanRun + plan_run_id 为空的 SuiteRun + 单跑报告（suite_run 为空、case 有效且
trigger_type∈manual/batch）各取最近 30 条，归并后按 occurred_at（=created_at）倒序
→ 同刻 plan>suite>case → id 倒序取前 limit 条；url 由后端生成，与前端路由一一对应。
"""

from apps.ui_auto.models import PlanRun, SuiteRun, TestReport
from apps.ui_auto.services.nav_overview import accessible_project_ids

SOURCE_LIMIT = 30
TYPE_WEIGHTS = {'plan': 0, 'suite': 1, 'case': 2}
ACTIVE_PLAN_STATUSES = ('running', 'paused')
NOTE_HINT = '含手动单跑、批量执行与历史集运行/前置产生的报告'


def _plan_row(run):
    plan, project = run.plan, run.plan.project
    url = f'/ui-auto/projects/{project.id}/plans/{plan.id}/runs/{run.id}'
    if run.status not in ACTIVE_PLAN_STATUSES:
        url += '/report'
    return {
        'type': 'plan',
        'title': f'{plan.name or "计划"} 第{run.run_no}轮',
        'status': run.status,
        'occurred_at': run.created_at,
        'url': url,
        'project': {'id': project.id, 'name': project.name},
    }


def _suite_row(run):
    suite, project = run.suite, run.suite.project
    return {
        'type': 'suite',
        'title': f'{suite.name} 第{run.run_no}轮',
        'status': run.status,
        'occurred_at': run.created_at,
        'url': f'/ui-auto/projects/{project.id}/suites/{suite.id}/runs/{run.id}',
        'project': {'id': project.id, 'name': project.name},
    }


def _case_row(report):
    project = report.project
    row = {
        'type': 'case',
        'title': report.case.name,
        'status': report.status,
        'occurred_at': report.created_at,
        'url': f'/ui-auto/projects/{project.id}/reports/{report.id}/detail',
        'project': {'id': project.id, 'name': project.name},
    }
    if report.trigger_type == 'batch':
        row['batch'] = True
    return row


def recent_runs(user, limit=20):
    """当前用户可访问项目内的最近执行（三源混排，SQL 固定 4 条）。"""
    ids = accessible_project_ids(user)
    plan_runs = (PlanRun.objects
                 .filter(created_by=user, plan__isnull=False, plan__project_id__in=ids)
                 .select_related('plan', 'plan__project')
                 .order_by('-created_at', '-id')[:SOURCE_LIMIT])
    suite_runs = (SuiteRun.objects
                  .filter(created_by=user, plan_run_id__isnull=True,
                          suite__project_id__in=ids)
                  .select_related('suite', 'suite__project')
                  .order_by('-created_at', '-id')[:SOURCE_LIMIT])
    # 试跑临时用例与孤儿报告（用例已物理删除、case 置空）在库层先排除，既与报告中心
    # 隔离规则一致，也保证截取 30 条候选前就只留有效行，孤儿不会占满候选窗口
    reports = (TestReport.objects
               .filter(created_by=user, suite_run__isnull=True,
                       trigger_type__in=('manual', 'batch'), project_id__in=ids,
                       case__isnull=False, case__is_temp=False)
               .select_related('case', 'project')
               .order_by('-created_at', '-id')[:SOURCE_LIMIT])

    entries = [(run.created_at, 'plan', run.id, _plan_row(run)) for run in plan_runs]
    entries += [(run.created_at, 'suite', run.id, _suite_row(run)) for run in suite_runs]
    entries += [(report.created_at, 'case', report.id, _case_row(report))
                for report in reports if report.case is not None]
    entries.sort(key=lambda entry: (entry[0], -TYPE_WEIGHTS[entry[1]], entry[2]),
                 reverse=True)
    return {'note_hint': NOTE_HINT,
            'results': [entry[3] for entry in entries[:limit]]}
