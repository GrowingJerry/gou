"""指标预聚合服务（US-METRICS-01）：Redis 键族 + 聚合内核 + 冷启动回源。

口径（tech-plan db-spec/flow-spec）：
- 键族全部以 ``metrics:proj:{pid}:`` 开头（项目隔离）：日聚合 Hash、测试集日聚合 Hash、
  趋势 Hash、健康榜 SortedSet、稳定性榜 Hash（按 7/30/90 三档各一键）、meta Hash；
- 幂等（BR-8）：聚合源始终是 DB 全量 group by，写入前删同键再覆盖，不做增量累加；
- 回源（AC 边界 1）：meta/稳定性榜缺失时在 per-project 进程锁内重建一次，查询路径不直扫明细表
  （健康榜无失效元素时 Redis 不保留空 ZSet，键缺失属正常态，不触发回源）；
- Redis 不可用（BR-9）：任何 Redis 异常抛 ``MetricsUnavailable``，视图统一 503，不做降级直查；
- 日桶按 ``settings.TIME_ZONE`` 本地日期（``timezone.localdate``）。
"""
import json
import logging
import threading
import time
from datetime import date, datetime, time as dt_time, timedelta

import redis
from django.conf import settings
from django.db.models import Avg, Count, Max, Q, Sum
from django.utils import timezone

from apps.ui_auto.models import (
    ElementCandidateStat, HealCandidate, SuiteRun, TestReport, TestSuite,
)
from apps.ui_auto.services import redis_runtime

logger = logging.getLogger(__name__)

RANGE_CHOICES = (7, 30, 90)      # BR-1：固定三档
DEFAULT_RANGE = 30
TERMINAL_STATUSES = ('success', 'failed', 'timeout', 'blocked')
SUITE_TERMINAL_STATUSES = ('success', 'failed', 'partial')
TREND_SUITE_LIMIT = 200          # 矩阵页下拉上限（防超大项目响应膨胀）
ROLLUP_TTL_SECONDS = 7 * 24 * 3600  # 榜/健康键 TTL：小时任务周期覆写刷新（db-spec §2）


class MetricsUnavailable(Exception):
    """Redis 不可用（BR-9：拒绝服务，不降级直查 DB）。"""


def _setting(name, default):
    return getattr(settings, name, default)


# ---------------- 键族 ----------------

def _daily_key(project_id, day: date) -> str:
    return f'metrics:proj:{project_id}:daily:{day.isoformat()}'


def _suite_daily_key(project_id, suite_id, day: date) -> str:
    return f'metrics:proj:{project_id}:suite:{suite_id}:daily:{day.isoformat()}'


def _trend_key(project_id) -> str:
    return f'metrics:proj:{project_id}:trend'


def _health_key(project_id) -> str:
    return f'metrics:proj:{project_id}:health:top'


def _stability_key(project_id, days: int) -> str:
    return f'metrics:proj:{project_id}:stability:top:{days}'


def _meta_key(project_id) -> str:
    return f'metrics:proj:{project_id}:meta'


def _date_text(day: date) -> str:
    return day.isoformat()


def _window(days: int, today: date | None = None):
    """近 days 天窗口（含今天），返回 (since, until)。"""
    today = today or timezone.localdate()
    return today - timedelta(days=days - 1), today


def _range_bounds(since: date, until: date):
    """本地日期区间 → 半开时间戳区间 [since 00:00, until+1 00:00)。

    用 ``started_at__gte/__lt`` 而非 ``started_at__date__range``：后者在 PostgreSQL
    会编译成 ``django_datetime_cast_date(started_at)``，索引失效（全表扫描）。
    """
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(since, dt_time.min), tz)
    end = timezone.make_aware(datetime.combine(until + timedelta(days=1), dt_time.min), tz)
    return start, end


def _in_range(queryset, since: date, until: date):
    start, end = _range_bounds(since, until)
    return queryset.filter(started_at__gte=start, started_at__lt=end)


def _iso_z(value) -> str:
    """时间戳统一 UTC ``Z`` 后缀（api-spec 冻结示例格式）。"""
    if not value:
        return ''
    text = value.isoformat() if hasattr(value, 'isoformat') else str(value)
    return text.replace('+00:00', 'Z')


# ---------------- Redis 访问（统一异常口径） ----------------

def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except redis.exceptions.RedisError as e:  # 连接/超时/协议错误一律视为缓存不可用
        redis_runtime.mark_unavailable()
        raise MetricsUnavailable(str(e)) from e


def _client():
    return redis_runtime.get_client()


def _pipeline(client):
    return _call(client.pipeline)


def _execute(pipe):
    return _call(pipe.execute)


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _float(value):
    if value in (None, ''):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# ---------------- 聚合（任务与回源共用） ----------------

def _daily_rows(project_id, since: date, until: date):
    queryset = _in_range(
        TestReport.objects.filter(project_id=project_id, status__in=TERMINAL_STATUSES),
        since, until)
    return list(
        queryset
        .values('started_at__date')
        .annotate(
            exec_count=Count('id'),
            pass_count=Count('id', filter=Q(status='success')),
            fail_count=Count('id', filter=Q(status='failed')),
            block_count=Count('id', filter=Q(status='blocked')),
            timeout_count=Count('id', filter=Q(status='timeout')),
            avg_duration_ms=Avg('duration_ms'),
            duration_samples=Count('duration_ms'),
        )
        .order_by('started_at__date'))


def _payload(row) -> dict:
    avg = row.get('avg_duration_ms')
    return {
        'exec_count': _int(row.get('exec_count')),
        'pass_count': _int(row.get('pass_count')),
        'fail_count': _int(row.get('fail_count')),
        'block_count': _int(row.get('block_count')),
        'timeout_count': _int(row.get('timeout_count')),
        'avg_duration_ms': '' if avg is None else f'{float(avg):.2f}',
        'duration_samples': _int(row.get('duration_samples')),
    }


def _track_row(row) -> dict:
    """趋势 Hash 的完整日载荷：卡片/趋势都只读这一份，避免日键被逐出后静默归零。"""
    return {
        'pass': _int(row.get('pass_count')),
        'total': _int(row.get('exec_count')),
        'block': _int(row.get('block_count')),
        'avg_duration_ms': '' if row.get('avg_duration_ms') is None
        else f'{float(row["avg_duration_ms"]):.2f}',
        'duration_samples': _int(row.get('duration_samples')),
    }


def _clear_window_keys(project_id, since: date, until: date):
    """重建前清空窗口内日键：报告被删除/集被移除后不残留上一轮计数。"""
    client = _client()
    removed = 0
    for pattern in (f'metrics:proj:{project_id}:daily:*',
                    f'metrics:proj:{project_id}:suite:*:daily:*'):
        for key in _call(client.scan_iter, match=pattern, count=500):
            try:
                day = date.fromisoformat(key.rsplit(':', 1)[-1])
            except ValueError:
                continue
            if since <= day <= until:
                _call(client.delete, key)
                removed += 1
    return removed


def _write_daily(project_id, rows):
    client = _client()
    pipe = _pipeline(client)
    for row in rows:
        key = _daily_key(project_id, row['started_at__date'])
        _call(pipe.delete, key)
        _call(pipe.hset, key, mapping=_payload(row))
    _execute(pipe)
    return len(rows)


def _write_suite_daily(project_id, since: date, until: date):
    queryset = _in_range(
        TestReport.objects.filter(project_id=project_id, suite_run__isnull=False,
                                  status__in=TERMINAL_STATUSES),
        since, until)
    rows = (queryset
            .values('suite_run__suite_id', 'started_at__date')
            .annotate(
                exec_count=Count('id'),
                pass_count=Count('id', filter=Q(status='success')),
                fail_count=Count('id', filter=Q(status='failed')),
                block_count=Count('id', filter=Q(status='blocked')),
                timeout_count=Count('id', filter=Q(status='timeout')),
                avg_duration_ms=Avg('duration_ms'),
                duration_samples=Count('duration_ms'),
            ))
    client = _client()
    pipe = _pipeline(client)
    count = 0
    for row in rows:
        key = _suite_daily_key(project_id, row['suite_run__suite_id'],
                               row['started_at__date'])
        _call(pipe.delete, key)
        _call(pipe.hset, key, mapping=_payload(row))
        count += 1
    _execute(pipe)
    return count


def _write_trend(project_id, rows):
    """趋势 Hash（field=日期，value=完整日载荷 json）：只存有数据的天，查询侧补零点。"""
    client = _client()
    key = _trend_key(project_id)
    # Redis 会删除空 Hash。保留完成标记，让只有历史报告的项目也能区分空窗口和缓存丢失。
    pipe = _pipeline(client)
    _call(pipe.delete, key)
    _call(pipe.hset, key, '_initialized', '1')
    for row in rows:
        payload = json.dumps(_track_row(row), ensure_ascii=False)
        _call(pipe.hset, key, _date_text(row['started_at__date']), payload)
    _execute(pipe)
    return len(rows)


def _write_track_day(project_id, day: date, row=None):
    """只刷新某一天（当日增量）：日键 + 趋势 field；无数据时删掉该天。"""
    client = _client()
    daily_key = _daily_key(project_id, day)
    trend_key = _trend_key(project_id)
    field = _date_text(day)
    _call(client.delete, daily_key)
    if row is None:
        _call(client.hdel, trend_key, field)
        return
    _call(client.hset, daily_key, mapping=_payload(row))
    _call(client.hset, trend_key, field, json.dumps(_track_row(row), ensure_ascii=False))


def _failing_elements(project_id):
    """元素失效口径（R-2）：fail>0 ∧ success=0，同元素多定位键取 max。"""
    rows = (ElementCandidateStat.objects
            .filter(element__project_id=project_id, fail_count__gt=0,
                    success_count=0)
            .values('element_id', 'element__name')
            .annotate(max_fail=Max('fail_count'),
                      max_consecutive=Max('consecutive_fails')))
    return list(rows)


def _write_health(project_id):
    rows = _failing_elements(project_id)
    top_n = int(_setting('METRICS_HEALTH_TOP_N', 10))
    ranked = sorted(rows, key=lambda r: (
        -_int(r['max_fail']), -_int(r['max_consecutive']), r['element_id']))[:top_n]
    client = _client()
    key = _health_key(project_id)
    _call(client.delete, key)
    if ranked:
        mapping = {f"{r['element_id']}:{r.get('element__name') or ''}": _int(r['max_fail'])
                   for r in ranked}
        _call(client.zadd, key, mapping)
        _call(client.expire, key, ROLLUP_TTL_SECONDS)
    return len(ranked)


def _stability_rows(project_id, days: int):
    since, until = _window(days)
    min_samples = int(_setting('MIN_METRICS_SAMPLES', 10))
    rows = (_in_range(
        TestReport.objects.filter(project_id=project_id, case__isnull=False,
                                  status__in=TERMINAL_STATUSES),
        since, until)
        .values('case_id', 'case__name')
        .annotate(sample=Count('id'),
                  pass_count=Count('id', filter=Q(status='success'))))
    result = []
    for row in rows:
        sample = _int(row['sample'])
        if sample < min_samples:
            continue
        result.append({
            'case_id': row['case_id'],
            'case_name': row.get('case__name') or f'用例 {row["case_id"]}',
            'pass_rate': round(_int(row['pass_count']) / sample, 4),
            'sample_count': sample,
        })
    return result


def _write_stability(project_id, days: int):
    rows = _stability_rows(project_id, days)
    top_n = int(_setting('METRICS_STABILITY_TOP_N', 3))
    stable = sorted(rows, key=lambda r: (
        -r['pass_rate'], -r['sample_count'], r['case_id']))[:top_n]
    # 不稳定榜只在未全通过的用例里取，避免全绿项目两榜重复同一批用例
    unstable = sorted([r for r in rows if r['pass_rate'] < 1],
                      key=lambda r: (r['pass_rate'], -r['sample_count'],
                                     r['case_id']))[:top_n]
    client = _client()
    key = _stability_key(project_id, days)
    _call(client.delete, key)
    _call(client.hset, key, mapping={
        'stable_top3': json.dumps(stable, ensure_ascii=False),
        'unstable_top3': json.dumps(unstable, ensure_ascii=False),
    })
    _call(client.expire, key, ROLLUP_TTL_SECONDS)
    return len(stable), len(unstable)


def _first_report_at(project_id):
    value = (TestReport.objects
             .filter(project_id=project_id, status__in=TERMINAL_STATUSES,
                     started_at__isnull=False)
             .order_by('started_at')
             .values_list('started_at', flat=True)
             .first())
    return value.isoformat() if value else ''


def _refresh_meta(project_id, rows=None):
    """积累期标记 + 当前失效元素快照（element_fail_count 是累计态，按请求窗口不成立）。"""
    min_samples = int(_setting('MIN_METRICS_SAMPLES', 10))
    min_days = int(_setting('MIN_METRICS_DAYS', 3))
    since, _ = _window(max(RANGE_CHOICES))
    if rows is None:
        rows = _daily_rows(project_id, since, timezone.localdate())
    total = sum(_int(r.get('exec_count')) for r in rows)
    active_days = len([r for r in rows if _int(r.get('exec_count')) > 0])
    meta = {
        'min_samples_ok': '1' if total >= min_samples else '0',
        'min_days_ok': '1' if active_days >= min_days else '0',
        'first_report_at': _iso_z(_first_report_at(project_id)),
        'last_aggregated_at': _iso_z(timezone.now()),
        'element_fail_count': str(len(_failing_elements(project_id))),
    }
    client = _client()
    _call(client.delete, _meta_key(project_id))
    _call(client.hset, _meta_key(project_id), mapping=meta)
    return meta


def aggregate_project(project_id, today: date | None = None) -> dict:
    """日任务/回源主入口：日聚合 + 测试集日聚合 + 趋势 + meta（逐维度独立，AC 边界 4）。"""
    started = time.monotonic()
    retention = int(_setting('METRICS_DAILY_KEY_RETENTION_DAYS', 91))
    today = today or timezone.localdate()
    since = today - timedelta(days=retention - 1)
    stats = {'daily_keys': 0, 'suite_keys': 0}

    rows = None
    try:
        rows = _daily_rows(project_id, since, today)
        stats['cleared_keys'] = _clear_window_keys(project_id, since, today)
        stats['daily_keys'] = _write_daily(project_id, rows)
        stats['trend_keys'] = _write_trend(project_id, rows)
    except MetricsUnavailable:
        raise
    except Exception as e:  # noqa: BLE001 单维度异常不阻断其它维度落缓存
        logger.warning(f'指标日聚合失败（跳过）: project={project_id}, err={e.__class__.__name__}: {e}')

    try:
        stats['suite_keys'] = _write_suite_daily(project_id, since, today)
    except MetricsUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(f'指标集维度聚合失败（跳过）: project={project_id}, '
                       f'err={e.__class__.__name__}: {e}')

    try:
        _cleanup_expired_keys(project_id, today)
    except MetricsUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(f'指标日键清理失败（跳过）: project={project_id}, '
                       f'err={e.__class__.__name__}: {e}')

    try:
        _refresh_meta(project_id, rows)
    except MetricsUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(f'指标 meta 刷新失败（跳过）: project={project_id}, '
                       f'err={e.__class__.__name__}: {e}')

    stats['elapsed_ms'] = int((time.monotonic() - started) * 1000)
    logger.info(f'指标日聚合完成: project={project_id}, {stats}')
    return stats


def refresh_today(project_id, today: date | None = None) -> dict:
    """小时任务补算当日桶（P5）：日任务只到 00:10，白天数据要靠这一步进缓存。

    只写今天：项目日键 + 趋势 field + 各测试集日键；跨天时由日任务整窗重算兜底。
    若趋势键已被逐出（P6），这里先整窗重建，避免只写当天导致历史点静默丢失。
    """
    today = today or timezone.localdate()
    stats = {'rows': 0, 'suite_rows': 0}
    client = _client()
    first = _call(client.hget, _meta_key(project_id), 'first_report_at')
    if not _call(client.exists, _meta_key(project_id)) or (
            first and not _call(client.exists, _trend_key(project_id))):
        aggregate_project(project_id)
        stats['rebuilt'] = True
        return stats
    try:
        rows = _daily_rows(project_id, today, today)
        row = rows[0] if rows else None
        _write_track_day(project_id, today, row)
        stats['rows'] = 1 if row else 0
    except MetricsUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(f'指标当日桶刷新失败（跳过）: project={project_id}, '
                       f'err={e.__class__.__name__}: {e}')
        return stats

    try:
        queryset = _in_range(
            TestReport.objects.filter(project_id=project_id, suite_run__isnull=False,
                                      status__in=TERMINAL_STATUSES),
            today, today)
        rows = list(queryset.values('suite_run__suite_id').annotate(
            exec_count=Count('id'),
            pass_count=Count('id', filter=Q(status='success')),
            fail_count=Count('id', filter=Q(status='failed')),
            block_count=Count('id', filter=Q(status='blocked')),
            timeout_count=Count('id', filter=Q(status='timeout')),
            avg_duration_ms=Avg('duration_ms'),
            duration_samples=Count('duration_ms'),
        ))
        client = _client()
        pipe = _pipeline(client)
        for row in rows:
            key = _suite_daily_key(project_id, row['suite_run__suite_id'], today)
            _call(pipe.delete, key)
            _call(pipe.hset, key, mapping=_payload(row))
        _execute(pipe)
        stats['suite_rows'] = len(rows)
    except MetricsUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(f'指标当日集维度刷新失败（跳过）: project={project_id}, '
                       f'err={e.__class__.__name__}: {e}')
    return stats


def aggregate_rollups(project_id) -> dict:
    """小时任务：当日桶补算 + 健康榜（当前快照）+ 三档稳定性榜 + meta 刷新。"""
    stats = {'health': 0, 'stability': {}, 'today': {}}
    try:
        stats['today'] = refresh_today(project_id)
    except MetricsUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(f'指标当日桶刷新异常（跳过）: project={project_id}, '
                       f'err={e.__class__.__name__}: {e}')
    try:
        stats['health'] = _write_health(project_id)
    except MetricsUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(f'指标健康榜聚合失败（跳过）: project={project_id}, '
                       f'err={e.__class__.__name__}: {e}')
    for days in RANGE_CHOICES:
        try:
            stable_n, unstable_n = _write_stability(project_id, days)
            stats['stability'][days] = stable_n + unstable_n
        except MetricsUnavailable:
            raise
        except Exception as e:  # noqa: BLE001
            logger.warning(f'指标稳定性榜聚合失败（跳过）: project={project_id}, '
                           f'days={days}, err={e.__class__.__name__}: {e}')
    try:
        _refresh_meta(project_id)
    except MetricsUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(f'指标 meta 刷新失败（跳过）: project={project_id}, '
                       f'err={e.__class__.__name__}: {e}')
    logger.info(f'指标榜聚合完成: project={project_id}, {stats}')
    return stats


def aggregate_all(project_id) -> dict:
    """全量重算（A-1 手动回填 / 启动回填）：日聚合 + 榜单。"""
    aggregate_project(project_id)
    aggregate_rollups(project_id)
    meta = _call(_client().hgetall, _meta_key(project_id)) or {}
    return meta


def _cleanup_expired_keys(project_id, today: date):
    retention = int(_setting('METRICS_DAILY_KEY_RETENTION_DAYS', 91))
    cutoff = today - timedelta(days=retention - 1)
    client = _client()
    removed = 0
    for pattern in (f'metrics:proj:{project_id}:daily:*',
                    f'metrics:proj:{project_id}:suite:*:daily:*'):
        for key in _call(client.scan_iter, match=pattern, count=500):
            try:
                day = date.fromisoformat(key.rsplit(':', 1)[-1])
            except ValueError:
                continue
            if day < cutoff:
                _call(client.delete, key)
                removed += 1
    if removed:
        logger.info(f'指标日键滚动清理: project={project_id}, removed={removed}')
    return removed


# ---------------- 回源 ----------------

_locks = {}
_locks_guard = threading.Lock()


def _project_lock(project_id) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(int(project_id), threading.Lock())


def _cache_ready(client, project_id) -> bool:
    """meta + 三档稳定性榜 + （有历史数据时）趋势键在册即视为已聚合。

    健康榜不参与判定：无失效元素时 Redis 不会保留空 ZSet（键不存在=空榜，属正常态），
    把它算作必需会让空项目/全绿项目每次请求都重复回源。
    趋势键参与判定（P6）：daily 键被逐出后 dashboard 已改读 trend，trend 在册即数据完整；
    trend 被逐出时用 meta.first_report_at 判断"历史上是否有数据"，有则触发回源重建。
    """
    first = _call(client.hget, _meta_key(project_id), 'first_report_at')
    keys = [_meta_key(project_id)]
    if first:
        keys.append(_trend_key(project_id))
    keys += [_stability_key(project_id, days) for days in RANGE_CHOICES]
    pipe = _pipeline(client)
    for key in keys:
        _call(pipe.exists, key)
    return all(_int(flag) for flag in _execute(pipe))


_fail_at = {}
RETRY_COOLDOWN_SECONDS = 30  # 重建失败后的冷却（P7）：避免每次请求都触发整轮回源


def ensure_project_cached(project_id):
    """冷启动/Redis 重启后回源重建（AC 边界 1）：进程内 per-project 互斥，防并发重复回源。"""
    client = _client()
    if _cache_ready(client, project_id):
        return
    with _project_lock(project_id):
        if _cache_ready(_client(), project_id):
            return
        now = time.monotonic()
        last = _fail_at.get(int(project_id))
        if last is not None and now - last < RETRY_COOLDOWN_SECONDS:
            raise MetricsUnavailable('指标聚合失败（冷却中，稍后重试）')
        logger.info(f'指标缓存未命中，回源重建: project={project_id}')
        try:
            aggregate_all(project_id)
        except Exception:
            _fail_at[int(project_id)] = time.monotonic()
            raise
        if not _cache_ready(_client(), project_id):
            _fail_at[int(project_id)] = time.monotonic()
            raise MetricsUnavailable('指标聚合未完成（稍后重试）')
        _fail_at.pop(int(project_id), None)


def purge_project(project_id):
    """项目删除后清理其指标键（P10）：best-effort，失败只告警不阻塞删除。"""
    try:
        client = _client()
        removed = 0
        for key in _call(client.scan_iter, match=f'metrics:proj:{project_id}:*', count=500):
            _call(client.delete, key)
            removed += 1
        if removed:
            logger.info(f'项目指标缓存已清理: project={project_id}, keys={removed}')
    except Exception as e:  # noqa: BLE001
        logger.warning(f'项目指标缓存清理失败（忽略）: project={project_id}, '
                       f'err={e.__class__.__name__}: {e}')


def reset_for_tests():
    """测试专用：清空回源锁表与失败冷却（Redis 侧由 fakeredis/测试前缀隔离）。"""
    with _locks_guard:
        _locks.clear()
        _fail_at.clear()


# ---------------- 读侧 ----------------

def _read_suite_window(client, project_id, suite_id, since: date, until: date):
    pipe = _pipeline(client)
    days = (until - since).days + 1
    for offset in range(days):
        _call(pipe.hgetall,
              _suite_daily_key(project_id, suite_id, since + timedelta(days=offset)))
    return [dict(row) for row in _execute(pipe)]


def _read_meta(client, project_id) -> dict:
    raw = _call(client.hgetall, _meta_key(project_id)) or {}
    return {
        'min_samples_ok': raw.get('min_samples_ok') == '1',
        'min_days_ok': raw.get('min_days_ok') == '1',
        'first_report_at': raw.get('first_report_at') or None,
        'last_aggregated_at': raw.get('last_aggregated_at') or None,
        'element_fail_count': _int(raw.get('element_fail_count')),
    }


def _track_window(raw: dict, since: date, until: date):
    """趋势 Hash → 逐日完整载荷（缺执行日补零），兼容旧格式 {pass,total}。"""
    points = []
    for offset in range((until - since).days + 1):
        day = since + timedelta(days=offset)
        payload = raw.get(_date_text(day))
        data = json.loads(payload) if payload else {}
        points.append({
            'date': _date_text(day),
            'pass': _int(data.get('pass', data.get('pass_count'))),
            'total': _int(data.get('total', data.get('exec_count'))),
            'block': _int(data.get('block', data.get('block_count'))),
            'avg': _float(data.get('avg_duration_ms')),
            'samples': _int(data.get('duration_samples')),
        })
    return points


def _cards_from_points(points):
    exec_count = sum(p['total'] for p in points)
    pass_count = sum(p['pass'] for p in points)
    block_count = sum(p['block'] for p in points)
    duration_total, duration_weight = 0.0, 0
    for point in points:
        if point['avg'] is not None and point['samples']:
            duration_total += point['avg'] * point['samples']
            duration_weight += point['samples']
    return {
        'exec_count': exec_count,
        'pass_count': pass_count,
        'block_count': block_count,
        'pass_rate': round(pass_count / exec_count, 4) if exec_count else None,
        'block_rate': round(block_count / exec_count, 4) if exec_count else None,
        'avg_duration_ms': round(duration_total / duration_weight) if duration_weight else None,
    }


def _matrix_and_suites(project_id, since: date, until: date):
    """矩阵行=项目内测试集全集（未运行 pass_rate=null）；下拉=范围内有运行的集。

    通过率按范围内多轮 SuiteRun 的计数求和后再算（单轮时与 SuiteRun.pass_rate 等价）。
    """
    suites = list(TestSuite.objects.filter(project_id=project_id)
                  .order_by('id').values('id', 'name'))
    sums = {
        row['suite_id']: row
        for row in (_in_range(
            SuiteRun.objects.filter(suite__project_id=project_id,
                                    status__in=SUITE_TERMINAL_STATUSES),
            since, until)
                    .values('suite_id')
                    .annotate(pass_sum=Sum('pass_count'), fail_sum=Sum('fail_count'),
                              blocked_sum=Sum('blocked_count'), runs=Count('id')))}
    matrix = []
    for suite in suites:
        row = sums.get(suite['id'])
        total = 0 if row is None else (
            _int(row['pass_sum']) + _int(row['fail_sum']) + _int(row['blocked_sum']))
        matrix.append({
            'suite_id': suite['id'],
            'suite_name': suite['name'],
            'pass_rate': (round(_int(row['pass_sum']) / total, 4)
                          if row and total else None),
            'run_count': _int(row['runs']) if row else 0,
            'pass': _int(row['pass_sum']) if row else 0,
            'fail': _int(row['fail_sum']) if row else 0,
            'blocked': _int(row['blocked_sum']) if row else 0,
        })
    trend_suites = [{'suite_id': suite['id'], 'suite_name': suite['name']}
                    for suite in suites if suite['id'] in sums][:TREND_SUITE_LIMIT]
    return matrix, trend_suites


def _health_rows(client, project_id):
    top_n = int(_setting('METRICS_HEALTH_TOP_N', 10))
    raw = _call(client.zrevrange, _health_key(project_id), 0, top_n - 1,
                withscores=True) or []
    entries = []
    for member, score in raw:
        element_id_text, _, name = str(member).partition(':')
        try:
            element_id = int(element_id_text)
        except ValueError:
            continue
        entries.append({'element_id': element_id, 'element_name': name,
                        'fail_count': _int(score), 'suggest_fix': False})
    if entries:
        ids = [entry['element_id'] for entry in entries]
        fixable = set(HealCandidate.objects
                      .filter(element_id__in=ids, applied_at__isnull=True)
                      .values_list('element_id', flat=True))
        for entry in entries:
            entry['suggest_fix'] = entry['element_id'] in fixable
    return entries


def _stability_block(client, project_id, days):
    raw = _call(client.hgetall, _stability_key(project_id, days)) or {}
    return {
        'stable_top3': json.loads(raw.get('stable_top3') or '[]'),
        'unstable_top3': json.loads(raw.get('unstable_top3') or '[]'),
    }


def read_dashboard(project_id, days: int) -> dict:
    """A-2 五区块一次返回（api-spec §2 冻结结构）。"""
    ensure_project_cached(project_id)
    client = _client()
    since, until = _window(days)
    raw = _call(client.hgetall, _trend_key(project_id)) or {}
    points = _track_window(raw, since, until)
    cards = _cards_from_points(points)
    # exec_count_7d 恒为近 7 天（BR-2 字面），窗口天数 ≥7，直接取窗口尾部 7 天
    cards['exec_count_7d'] = sum(point['total'] for point in points[-7:])
    meta = _read_meta(client, project_id)
    cards['element_fail_count'] = meta['element_fail_count']
    matrix, trend_suites = _matrix_and_suites(project_id, since, until)
    return {
        'days': days,
        'has_data': sum(point['total'] for point in points) > 0,
        'cards': {
            'pass_rate': cards['pass_rate'],
            'exec_count_7d': cards['exec_count_7d'],
            'avg_duration_ms': cards['avg_duration_ms'],
            'block_rate': cards['block_rate'],
            'element_fail_count': cards['element_fail_count'],
        },
        'trend': [{'date': p['date'], 'pass': p['pass'], 'total': p['total']}
                  for p in points],
        'trend_suites': trend_suites,
        'matrix': matrix,
        'health': _health_rows(client, project_id),
        'stability': _stability_block(client, project_id, days),
        'meta': {
            'min_samples_ok': meta['min_samples_ok'],
            'min_days_ok': meta['min_days_ok'],
            'first_report_at': meta['first_report_at'],
            'last_aggregated_at': meta['last_aggregated_at'],
        },
    }


def read_trend(project_id, days: int, suite_id=None) -> dict:
    ensure_project_cached(project_id)
    client = _client()
    since, until = _window(days)
    if suite_id is None:
        raw = _call(client.hgetall, _trend_key(project_id)) or {}
        points = [{'date': p['date'], 'pass': p['pass'], 'total': p['total']}
                  for p in _track_window(raw, since, until)]
    else:
        if not TestSuite.objects.filter(id=suite_id, project_id=project_id).exists():
            points = [{'date': _date_text(since + timedelta(days=i)),
                       'pass': 0, 'total': 0}
                      for i in range((until - since).days + 1)]
        else:
            rows = _read_suite_window(client, project_id, suite_id, since, until)
            points = []
            for offset in range((until - since).days + 1):
                row = rows[offset] if offset < len(rows) else {}
                points.append({'date': _date_text(since + timedelta(days=offset)),
                               'pass': _int(row.get('pass_count')),
                               'total': _int(row.get('exec_count'))})
    return {'days': days, 'suite_id': suite_id, 'trend': points}


def read_matrix(project_id, days: int) -> dict:
    ensure_project_cached(project_id)
    since, until = _window(days)
    matrix, trend_suites = _matrix_and_suites(project_id, since, until)
    return {'days': days, 'matrix': matrix, 'trend_suites': trend_suites}


def read_health(project_id, days: int) -> dict:
    """健康榜是当前快照（ElementCandidateStat 无日期维度），days 仅做契约占位。"""
    ensure_project_cached(project_id)
    return {'days': days, 'health': _health_rows(_client(), project_id)}


def read_stability(project_id, days: int) -> dict:
    ensure_project_cached(project_id)
    return {'days': days,
            'stability': _stability_block(_client(), project_id, days)}
