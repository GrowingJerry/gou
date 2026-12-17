"""项目概览指标聚合（US-NAV-01 B1）：B2 多项目复用同一内核。

口径：单项目概览 = 近 7 个自然日（含今日）的 TestReport 状态计数 + 全量最新一条活动 +
按日 trend（0 值补齐）。每项目固定 3 条查询（状态分组 / 最新行 / 按日分组）。
B2 追加集合模式 ``aggregate_collection``：整批项目固定 3 条聚合，不随项目数增长。
"""

import json
from collections import defaultdict
from datetime import datetime, time as dt_time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Count, OuterRef, Q, Subquery
from django.db.models.functions import TruncDate
from django.utils import timezone

from apps.core.models import Project
from apps.ui_auto.models import TestReport

WINDOW_DAYS = 7
TERMINAL_STATUSES = ('success', 'failed', 'timeout', 'blocked')
# B2 大屏降级阈值：项目数超限或序列化体积超限时省略逐项 trend（KPI 不受影响）
TREND_MAX_PROJECTS = 800
TREND_PAYLOAD_LIMIT = 512 * 1024


def _tz():
    return ZoneInfo(settings.TIME_ZONE)


def _window(today):
    """近 7 个自然日窗口：[today-6 00:00, 明日 00:00)，按 settings.TIME_ZONE。"""
    tz = _tz()
    since = datetime.combine(today - timedelta(days=WINDOW_DAYS - 1), dt_time.min, tzinfo=tz)
    until = datetime.combine(today + timedelta(days=1), dt_time.min, tzinfo=tz)
    return since, until


def _window_reports(project_id, since, until):
    return TestReport.objects.filter(
        project_id=project_id, case__is_temp=False,
        started_at__gte=since, started_at__lt=until)


def _status_counts(project_id, since, until):
    rows = (_window_reports(project_id, since, until)
            .values('status')
            .annotate(count=Count('id')))
    return {row['status']: row['count'] for row in rows}


def _latest_activity(project_id):
    """全量最新一条（不限窗口、含 queued/running）；按 id 倒序取最后创建的一条。

    注意与列表接口 `last_run_status` 注解的差异：后者未过滤 `is_temp`，试跑报告可能成为
    「最近运行」；本函数按 C2-A 口径排除试跑，两者在存在试跑时会给出不同结论（B2 统一时对齐）。
    """
    row = (TestReport.objects
           .filter(project_id=project_id, case__is_temp=False)
           .order_by('-id')
           .values('started_at', 'status')
           .first())
    if row is None:
        return None, None
    return row['started_at'], row['status']


def _trend(project_id, today, since, until):
    rows = (_window_reports(project_id, since, until)
            .annotate(day=TruncDate('started_at', tzinfo=_tz()))
            .values('day')
            .annotate(
                pass_count=Count('id', filter=Q(status='success')),
                total_count=Count('id', filter=Q(status__in=TERMINAL_STATUSES)),
                activity_count=Count('id')))
    by_day = {row['day']: row for row in rows if row['day']}
    trend = []
    for offset in range(WINDOW_DAYS):
        day = today - timedelta(days=WINDOW_DAYS - 1 - offset)
        row = by_day.get(day) or {}
        trend.append({
            'date': day.isoformat(),
            'pass_count': row.get('pass_count') or 0,
            'total_count': row.get('total_count') or 0,
            'activity_count': row.get('activity_count') or 0,
        })
    return trend


def _project_payload(project_id, today, since, until):
    counts = _status_counts(project_id, since, until)
    pass_count = counts.get('success', 0)
    fail_count = counts.get('failed', 0) + counts.get('timeout', 0)
    blocked_count = counts.get('blocked', 0)
    total_count = sum(counts.get(status, 0) for status in TERMINAL_STATUSES)
    last_activity_at, last_activity_status = _latest_activity(project_id)
    return {
        'has_runs': total_count > 0,
        'pass_count': pass_count,
        'total_count': total_count,
        'fail_count': fail_count,
        'blocked_count': blocked_count,
        'activity_count': sum(counts.values()),
        'last_activity_at': last_activity_at,
        'last_activity_status': last_activity_status,
        'trend': _trend(project_id, today, since, until),
    }


def aggregate_overview(project_ids, now=None):
    """多项目概览聚合：{as_of, timezone, window:{since,until}, projects:{id: {...}}}。"""
    now = now or timezone.now()
    today = timezone.localtime(now, _tz()).date() if timezone.is_aware(now) else now.date()
    since, until = _window(today)
    return {
        'as_of': now.isoformat(),
        'timezone': settings.TIME_ZONE,
        'window': {'since': since.isoformat(), 'until': until.isoformat()},
        'projects': {pid: _project_payload(pid, today, since, until) for pid in project_ids},
    }


def accessible_project_ids(user):
    """可访问项目 id 集（staff=全集；否则 owner∪members 去重），概览与最近执行共用。"""
    from apps.core.utils.platform import accessible_projects
    from apps.test_mgmt.project_policy import business_projects

    qs = business_projects(accessible_projects(user))
    return list(qs.order_by('id').values_list('id', flat=True))


def _collection_status_counts(ids, since, until):
    """查询 (a)：整批项目的窗口状态分组，按 (project_id, status) 一网打尽。"""
    rows = (TestReport.objects
            .filter(project_id__in=ids, case__is_temp=False,
                    started_at__gte=since, started_at__lt=until)
            .values('project_id', 'status')
            .annotate(count=Count('id')))
    counts = defaultdict(dict)
    for row in rows:
        counts[row['project_id']][row['status']] = row['count']
    return counts


def _collection_trends(ids, days, since, until):
    """查询 (b)：按 (project_id, day) 分组的 trend，缺日补 0（7 个自然日对齐）。"""
    rows = (TestReport.objects
            .filter(project_id__in=ids, case__is_temp=False,
                    started_at__gte=since, started_at__lt=until)
            .annotate(day=TruncDate('started_at', tzinfo=_tz()))
            .values('project_id', 'day')
            .annotate(
                pass_count=Count('id', filter=Q(status='success')),
                total_count=Count('id', filter=Q(status__in=TERMINAL_STATUSES)),
                activity_count=Count('id')))
    by_project = defaultdict(dict)
    for row in rows:
        if row['day']:
            by_project[row['project_id']][row['day']] = row
    trends = {}
    for pid in ids:
        trend = []
        for day in days:
            row = by_project.get(pid, {}).get(day) or {}
            trend.append({
                'date': day.isoformat(),
                'pass_count': row.get('pass_count') or 0,
                'total_count': row.get('total_count') or 0,
                'activity_count': row.get('activity_count') or 0,
            })
        trends[pid] = trend
    return trends


def _collection_projects(ids):
    """查询 (c)：项目名称 + 最近活动（不限窗口、按 id 倒序、排除试跑）一次取齐。"""
    latest = TestReport.objects.filter(
        project=OuterRef('pk'), case__is_temp=False).order_by('-id')
    return list(Project.objects
                .filter(id__in=ids)
                .order_by('id')
                .annotate(
                    last_status=Subquery(latest.values('status')[:1]),
                    last_started_at=Subquery(latest.values('started_at')[:1])))


def _drop_trends(payload):
    """降级：省略逐项 trend 并标记 trend_omitted（二次序列化判定后调用）。"""
    for row in payload['projects']:
        row.pop('trend', None)
        row['trend_omitted'] = True


def aggregate_collection(project_ids, keyword=None, now=None):
    """集合概览（B2 大屏）：固定 3 条聚合查询，kpi 恒全量，keyword 只过滤 projects。

    降级：项目数超过 ``TREND_MAX_PROJECTS`` 或序列化体积超过 ``TREND_PAYLOAD_LIMIT``
    时省略 trend（kpi.today_activity_count 仍由同一批 trend 聚合得出，不受降级影响）。
    """
    now = now or timezone.now()
    today = timezone.localtime(now, _tz()).date() if timezone.is_aware(now) else now.date()
    since, until = _window(today)
    ids = list(dict.fromkeys(int(pid) for pid in project_ids))
    days = [today - timedelta(days=WINDOW_DAYS - 1 - offset)
            for offset in range(WINDOW_DAYS)]
    counts = _collection_status_counts(ids, since, until)
    trends = _collection_trends(ids, days, since, until)

    kpi = {'project_count': len(ids), 'pass_count': 0, 'total_count': 0,
           'failing_projects': 0, 'today_activity_count': 0}
    keyword = (keyword or '').strip().casefold()
    projects = []
    for project in _collection_projects(ids):
        project_counts = counts.get(project.id, {})
        pass_count = project_counts.get('success', 0)
        total_count = sum(project_counts.get(status, 0) for status in TERMINAL_STATUSES)
        trend = trends.get(project.id) or []
        kpi['pass_count'] += pass_count
        kpi['total_count'] += total_count
        kpi['today_activity_count'] += trend[-1]['activity_count'] if trend else 0
        if total_count and pass_count < total_count:
            kpi['failing_projects'] += 1
        if keyword and keyword not in (project.name or '').casefold():
            continue
        projects.append({
            'id': project.id,
            'pass_count': pass_count,
            'total_count': total_count,
            'fail_count': project_counts.get('failed', 0) + project_counts.get('timeout', 0),
            'blocked_count': project_counts.get('blocked', 0),
            'activity_count': sum(project_counts.values()),
            'last_activity_at': project.last_started_at,
            'last_activity_status': project.last_status,
            'trend': trend,
        })

    payload = {
        'as_of': now.isoformat(),
        'timezone': settings.TIME_ZONE,
        'window': {'since': since.isoformat(), 'until': until.isoformat()},
        'kpi': kpi,
        'projects': projects,
    }
    if (len(ids) > TREND_MAX_PROJECTS
            or len(json.dumps(payload, cls=DjangoJSONEncoder, ensure_ascii=False))
            > TREND_PAYLOAD_LIMIT):
        _drop_trends(payload)
    return payload
