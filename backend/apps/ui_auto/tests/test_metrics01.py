"""US-METRICS-01 指标预聚合与查询接口测试（test-spec 22 例）。

Redis 走 fakeredis（独立 FakeServer，decode_responses=True 与生产客户端一致），
单测不连开发/生产 Redis；调度用例 start/stop 成对，线程用例用 TransactionTestCase。
"""
import threading
import time
from datetime import timedelta
from unittest import mock

import fakeredis
import redis
from django.contrib.auth.models import User
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto import scheduler as scheduler_module
from apps.ui_auto.models import (
    Element, ElementCandidateStat, HealCandidate, SuiteRun, TestReport,
    TestCase as UiCase, TestSuite,
)
from apps.ui_auto.services import metrics_service, redis_runtime


class MetricsBase:
    """公共夹具：fakeredis + 项目/用例/测试集构造。"""

    def setUp(self):
        metrics_service.reset_for_tests()
        redis_runtime.reset_for_tests()
        self.server = fakeredis.FakeServer()
        self.fake = fakeredis.FakeStrictRedis(server=self.server, decode_responses=True)
        self._patches = [
            mock.patch.object(redis_runtime, 'get_client', return_value=self.fake),
            mock.patch.object(redis_runtime, 'is_available', return_value=True),
        ]
        for patch in self._patches:
            patch.start()

        self.user = User.objects.create_user(username='metrics_owner', password='12345')
        self.other = User.objects.create_user(username='metrics_other', password='12345')
        self.project = Project.objects.create(name='指标项目', owner=self.user)

    def tearDown(self):
        metrics_service.reset_for_tests()
        for patch in reversed(self._patches):
            patch.stop()
        redis_runtime.reset_for_tests()

    # ---- 夹具 ----
    def make_case(self, name='用例'):
        return UiCase.objects.create(project=self.project, name=name)

    def make_suite(self, name='冒烟集'):
        return TestSuite.objects.create(project=self.project, name=name)

    def make_suite_run(self, suite, run_no=1, status='success', pass_count=8,
                       fail_count=2, blocked_count=0, days_ago=0):
        started = timezone.now() - timedelta(days=days_ago)
        return SuiteRun.objects.create(
            suite=suite, run_no=run_no, status=status, total=10,
            pass_count=pass_count, fail_count=fail_count,
            blocked_count=blocked_count, pass_rate=pass_count * 10.0,
            duration=30, started_at=started, finished_at=started + timedelta(seconds=30))

    def make_report(self, status='success', days_ago=0, duration_ms=1000,
                    case=None, suite_run=None, hour=10):
        # 聚合日桶按本地日期（settings.TIME_ZONE）：先在本地时区取「N 天前」再定小时，
        # 避免 UTC now - N 天后 replace(hour) 在本地 00:00-08:00 运行时落到前一本地日。
        started = timezone.localtime() - timedelta(days=days_ago)
        started = started.replace(hour=hour, minute=0, second=0, microsecond=0)
        return TestReport.objects.create(
            project=self.project, case=case, suite_run=suite_run, status=status,
            started_at=started, finished_at=started + timedelta(seconds=1),
            duration_ms=duration_ms)

    def api(self, user=None):
        client = APIClient()
        client.force_authenticate(user or self.user)
        return client

    def url(self, suffix, project_id=None):
        return f'/api/v1/ui/projects/{project_id or self.project.id}/metrics/{suffix}/'


class MetricsAggregationTest(MetricsBase, TestCase):
    """PBI-01 聚合内核（test-spec 1-8）。"""

    def test_daily_aggregation_counts_and_avg_duration(self):
        self.make_report('success', days_ago=1, duration_ms=1000)
        self.make_report('failed', days_ago=1, duration_ms=3000)
        self.make_report('blocked', days_ago=1, duration_ms=None)
        self.make_report('timeout', days_ago=2, duration_ms=None)
        metrics_service.aggregate_project(self.project.id)

        day = timezone.localdate() - timedelta(days=1)
        row = self.fake.hgetall(metrics_service._daily_key(self.project.id, day))
        self.assertEqual(row['exec_count'], '3')
        self.assertEqual(row['pass_count'], '1')
        self.assertEqual(row['fail_count'], '1')
        self.assertEqual(row['block_count'], '1')
        self.assertEqual(row['timeout_count'], '0')
        self.assertEqual(float(row['avg_duration_ms']), 2000.0)  # 剔 null

        older = timezone.localdate() - timedelta(days=2)
        row2 = self.fake.hgetall(metrics_service._daily_key(self.project.id, older))
        self.assertEqual(row2['timeout_count'], '1')
        self.assertEqual(row2['avg_duration_ms'], '')  # 全 null → 空串（读侧 None）

    def test_empty_project_yields_zero_meta(self):
        metrics_service.aggregate_project(self.project.id)
        meta = self.fake.hgetall(metrics_service._meta_key(self.project.id))
        self.assertEqual(meta['min_samples_ok'], '0')
        self.assertEqual(meta['min_days_ok'], '0')
        self.assertEqual(meta['element_fail_count'], '0')
        self.assertEqual(meta['first_report_at'], '')

    def test_reports_without_suite_not_in_suite_keys(self):
        suite = self.make_suite()
        run = self.make_suite_run(suite, run_no=1, days_ago=1)
        case = self.make_case()
        self.make_report('success', days_ago=1, case=case, suite_run=run)
        self.make_report('failed', days_ago=1, case=case)  # 无集运行
        metrics_service.aggregate_project(self.project.id)

        day = timezone.localdate() - timedelta(days=1)
        project_row = self.fake.hgetall(metrics_service._daily_key(self.project.id, day))
        suite_row = self.fake.hgetall(
            metrics_service._suite_daily_key(self.project.id, suite.id, day))
        self.assertEqual(project_row['exec_count'], '2')  # 项目级含无集报告（BR-7）
        self.assertEqual(suite_row['exec_count'], '1')    # 集维度不含

    def test_element_failure_rule(self):
        broken = Element.objects.create(project=self.project, name='提交按钮')
        ElementCandidateStat.objects.create(
            element=broken, method='css selector', value='#a',
            fail_count=3, success_count=0, consecutive_fails=2)
        ElementCandidateStat.objects.create(
            element=broken, method='css selector', value='#b',
            fail_count=0, success_count=0)
        healthy = Element.objects.create(project=self.project, name='正常按钮')
        ElementCandidateStat.objects.create(
            element=healthy, method='css selector', value='#ok',
            fail_count=5, success_count=2, consecutive_fails=1)

        metrics_service.aggregate_rollups(self.project.id)
        health = self.fake.zrange(metrics_service._health_key(self.project.id), 0, -1,
                                  withscores=True)
        self.assertEqual(len(health), 1)
        member, score = health[0]
        self.assertTrue(member.startswith(f'{broken.id}:'))
        self.assertEqual(score, 3)

    def test_health_top_n_truncated(self):
        for index in range(12):
            element = Element.objects.create(project=self.project, name=f'元素{index}')
            ElementCandidateStat.objects.create(
                element=element, method='css selector', value=f'#e{index}',
                fail_count=index + 1, success_count=0, consecutive_fails=index + 1)
        metrics_service.aggregate_rollups(self.project.id)
        key = metrics_service._health_key(self.project.id)
        self.assertEqual(self.fake.zcard(key), 10)
        scores = [score for _, score in self.fake.zrevrange(key, 0, -1, withscores=True)]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual(scores[0], 12)

    def test_stability_samples_and_directions(self):
        stable_case = self.make_case('稳定用例')
        for _ in range(10):
            self.make_report('success', days_ago=1, case=stable_case)
        unstable_case = self.make_case('不稳定用例')
        for index in range(10):
            self.make_report('success' if index < 2 else 'failed',
                             days_ago=1, case=unstable_case)
        middle_case = self.make_case('中等用例')
        for index in range(10):
            self.make_report('success' if index < 5 else 'failed',
                             days_ago=1, case=middle_case)
        thin_case = self.make_case('样本不足')
        for _ in range(3):
            self.make_report('success', days_ago=1, case=thin_case)

        metrics_service.aggregate_rollups(self.project.id)
        block = metrics_service._stability_block(
            self.fake, self.project.id, 30)
        stable_ids = [row['case_id'] for row in block['stable_top3']]
        unstable_ids = [row['case_id'] for row in block['unstable_top3']]
        self.assertEqual(stable_ids[0], stable_case.id)
        self.assertNotIn(thin_case.id, stable_ids)
        self.assertNotIn(thin_case.id, unstable_ids)
        self.assertEqual(unstable_ids[0], unstable_case.id)
        self.assertEqual(unstable_ids[1], middle_case.id)

    def test_rerun_is_idempotent(self):
        case = self.make_case()
        for status in ('success', 'failed', 'blocked'):
            self.make_report(status, days_ago=1, case=case)
        metrics_service.aggregate_project(self.project.id)
        day = timezone.localdate() - timedelta(days=1)
        first = self.fake.hgetall(metrics_service._daily_key(self.project.id, day))
        first_trend = self.fake.hgetall(metrics_service._trend_key(self.project.id))

        metrics_service.aggregate_project(self.project.id)
        second = self.fake.hgetall(metrics_service._daily_key(self.project.id, day))
        second_trend = self.fake.hgetall(metrics_service._trend_key(self.project.id))
        self.assertEqual(first, second)
        self.assertEqual(first_trend, second_trend)

    def test_range_bounds_use_local_midnight(self):
        """P2：范围过滤用本地零点时间戳（半开区间），避免 __date 转换导致索引失效。"""
        since = timezone.localdate() - timedelta(days=2)
        start, end = metrics_service._range_bounds(since, since)
        local_start = timezone.localtime(start)
        self.assertEqual(local_start.date(), since)
        self.assertEqual((local_start.hour, local_start.minute, local_start.second),
                         (0, 0, 0))
        self.assertEqual(end - start, timedelta(days=1))

    def test_refresh_today_rebuilds_when_trend_missing(self):
        """当日补算遇到趋势键被逐出时先整窗重建，避免只写当天丢历史。"""
        self.make_report('success')
        metrics_service.aggregate_all(self.project.id)
        self.fake.delete(metrics_service._trend_key(self.project.id))
        metrics_service.refresh_today(self.project.id)
        self.assertTrue(self.fake.exists(metrics_service._trend_key(self.project.id)))

    def test_daily_keys_cleanup(self):
        stale_day = timezone.localdate() - timedelta(days=95)
        self.fake.hset(metrics_service._daily_key(self.project.id, stale_day),
                       mapping={'exec_count': '1'})
        fresh_day = timezone.localdate() - timedelta(days=3)
        self.fake.hset(metrics_service._daily_key(self.project.id, fresh_day),
                       mapping={'exec_count': '9'})  # 无对应报告：重建时应被清掉
        self.make_report('success', days_ago=3)
        metrics_service.aggregate_project(self.project.id)
        self.assertFalse(self.fake.exists(
            metrics_service._daily_key(self.project.id, stale_day)))
        rebuilt = self.fake.hgetall(
            metrics_service._daily_key(self.project.id, fresh_day))
        self.assertEqual(rebuilt['exec_count'], '1')  # 以 DB 为准重建，不保留上一轮计数


class MetricsScheduleTest(MetricsBase, TestCase):
    """PBI-01 调度注册与启动回填（test-spec 20-22）。"""

    def setUp(self):
        super().setUp()
        scheduler_module.start_scheduler()
        self.addCleanup(scheduler_module.stop_scheduler)

    def test_scheduler_registers_jobs(self):
        daily = scheduler_module.scheduler.get_job(scheduler_module.METRICS_DAILY_JOB_ID)
        hourly = scheduler_module.scheduler.get_job(scheduler_module.METRICS_HOURLY_JOB_ID)
        self.assertIsNotNone(daily)
        self.assertIsNotNone(hourly)
        self.assertIn("hour='0'", str(daily.trigger))
        self.assertIn("minute='10'", str(daily.trigger))
        self.assertIn("minute='5'", str(hourly.trigger))
        # 启动回填是一次性任务，测试进程不挂（避免长跑用例 20s 后被一次性任务打断）
        self.assertIsNone(scheduler_module.scheduler.get_job(
            scheduler_module.METRICS_BACKFILL_JOB_ID))

    def test_startup_backfill_isolates_project_failure(self):
        second = Project.objects.create(name='指标项目2', owner=self.user)
        calls = []
        real = metrics_service.aggregate_all

        def flaky(project_id):
            calls.append(project_id)
            if project_id == self.project.id:
                raise RuntimeError('db down')
            return real(project_id)

        with mock.patch.object(metrics_service, 'aggregate_all', side_effect=flaky):
            with self.assertLogs('apps.ui_auto.scheduler', level='WARNING'):
                done = scheduler_module.metrics_startup_backfill_job()
        self.assertEqual(done, 1)
        self.assertEqual(sorted(calls), sorted([self.project.id, second.id]))

    def test_no_suite_run_data_keeps_other_blocks(self):
        self.make_report('success', days_ago=1)
        metrics_service.aggregate_project(self.project.id)
        data = metrics_service.read_dashboard(self.project.id, 30)
        self.assertEqual(data['matrix'], [])
        self.assertTrue(data['trend'])
        self.assertEqual(data['cards']['exec_count_7d'], 1)


class MetricsApiTest(MetricsBase, TestCase):
    """PBI-02 查询接口族（test-spec 9-19）。"""

    def test_dashboard_structure(self):
        case = self.make_case()
        suite = self.make_suite()
        run = self.make_suite_run(suite, run_no=1, days_ago=1)
        # 10 条分散在 3 天：满足积累期（样本≥10、跨度≥3 天）
        for days_ago in (0, 0, 0, 0, 1, 1, 1, 2, 2, 2):
            self.make_report('success', days_ago=days_ago, case=case, suite_run=run)
        metrics_service.aggregate_all(self.project.id)

        response = self.api().get(self.url('dashboard') + '?days=30')
        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertEqual(data['days'], 30)
        self.assertTrue(data['has_data'])
        self.assertEqual(set(data['cards'].keys()),
                         {'pass_rate', 'exec_count_7d', 'avg_duration_ms',
                          'block_rate', 'element_fail_count'})
        self.assertIsInstance(data['cards']['pass_rate'], float)
        self.assertEqual(len(data['trend']), 30)
        self.assertEqual(set(data['trend'][0].keys()), {'date', 'pass', 'total'})
        self.assertEqual(data['trend_suites'][0]['suite_id'], suite.id)
        self.assertEqual(data['matrix'][0]['suite_id'], suite.id)
        self.assertEqual(data['matrix'][0]['pass_rate'], 0.8)
        self.assertEqual(set(data['stability'].keys()),
                         {'stable_top3', 'unstable_top3'})
        self.assertEqual(set(data['meta'].keys()),
                         {'min_samples_ok', 'min_days_ok', 'first_report_at',
                          'last_aggregated_at'})
        for row in data['health']:
            self.assertEqual(set(row.keys()),
                             {'element_id', 'element_name', 'fail_count', 'suggest_fix'})
        self.assertTrue(data['meta']['last_aggregated_at'].endswith('Z'))
        self.assertTrue(data['meta']['first_report_at'].endswith('Z'))

    def test_has_data_true_with_single_report(self):
        """P1：has_data=窗口内有数据；积累期由 meta.min_*_ok 表达。"""
        self.make_report('success')
        metrics_service.aggregate_all(self.project.id)
        data = self.api().get(self.url('dashboard') + '?days=7').json()['data']
        self.assertTrue(data['has_data'])
        self.assertEqual(data['cards']['exec_count_7d'], 1)
        self.assertFalse(data['meta']['min_samples_ok'])
        self.assertFalse(data['meta']['min_days_ok'])

    def test_hourly_refresh_updates_today_bucket(self):
        """P5：小时任务补算当日桶，白天数据不再滞后到次日 00:10。"""
        self.make_report('success', days_ago=1)
        metrics_service.aggregate_all(self.project.id)
        before = self.api().get(self.url('dashboard') + '?days=7').json()['data']
        self.assertEqual(before['trend'][-1]['total'], 0)
        self.make_report('success', days_ago=0)
        metrics_service.aggregate_rollups(self.project.id)
        after = self.api().get(self.url('dashboard') + '?days=7').json()['data']
        self.assertEqual(after['trend'][-1]['total'], 1)
        self.assertEqual(after['cards']['exec_count_7d'], 2)

    def test_dashboard_with_only_archived_runs(self):
        self.make_report(days_ago=186)
        with mock.patch.object(metrics_service, 'aggregate_all', wraps=metrics_service.aggregate_all) as rebuild:
            for _ in range(2):
                response = self.api().get(self.url('dashboard') + '?days=7')
                self.assertEqual(response.status_code, 200)
                data = response.json()['data']
                self.assertEqual(data['cards']['exec_count_7d'], 0)
                self.assertTrue(data['meta']['first_report_at'])
            rebuild.assert_called_once_with(self.project.id)

    def test_trend_key_eviction_triggers_rebuild(self):
        """P6：趋势键被逐出后不再静默归零，接口回源重建。"""
        self.make_report('success')
        metrics_service.aggregate_all(self.project.id)
        self.fake.delete(metrics_service._trend_key(self.project.id))
        real = metrics_service.aggregate_all
        calls = []

        def counting(project_id):
            calls.append(project_id)
            return real(project_id)

        with mock.patch.object(metrics_service, 'aggregate_all', side_effect=counting):
            data = self.api().get(self.url('dashboard') + '?days=7').json()['data']
        self.assertEqual(len(calls), 1)
        self.assertEqual(data['cards']['exec_count_7d'], 1)
        self.assertTrue(self.fake.exists(metrics_service._trend_key(self.project.id)))

    def test_rebuild_failure_cooldown(self):
        """P7：重建失败后 30s 内不再重复整轮回源，返回 503 语义异常。"""
        with mock.patch.object(metrics_service, 'aggregate_all',
                               side_effect=RuntimeError('db down')) as aggregate:
            with self.assertRaises(RuntimeError):
                metrics_service.ensure_project_cached(self.project.id)
            with self.assertRaises(metrics_service.MetricsUnavailable):
                metrics_service.ensure_project_cached(self.project.id)
        self.assertEqual(aggregate.call_count, 1)

    def test_project_delete_purges_metrics_keys(self):
        """P10：项目删除后指标键一并清理（信号）。"""
        self.make_report('success')
        metrics_service.aggregate_all(self.project.id)
        pattern = f'metrics:proj:{self.project.id}:*'
        self.assertTrue(list(self.fake.scan_iter(match=pattern)))
        with override_settings(TESTING=False):
            self.project.delete()
        self.assertEqual(list(self.fake.scan_iter(match=pattern)), [])

    def test_days_validation(self):
        metrics_service.aggregate_all(self.project.id)
        client = self.api()
        for bad in ('15', 'abc', '0'):
            response = client.get(self.url('dashboard') + f'?days={bad}')
            self.assertEqual(response.status_code, 400)
            self.assertIn('7/30/90', response.json()['message'])
        self.assertEqual(client.get(self.url('dashboard')).status_code, 200)  # 缺省 30

    def test_permission_and_missing_project(self):
        metrics_service.aggregate_all(self.project.id)
        self.assertEqual(self.api(self.other).get(self.url('dashboard')).status_code, 403)
        self.assertEqual(self.api(self.other).post(self.url('aggregate')).status_code, 403)
        response = self.api().get(self.url('dashboard', project_id=999999))
        self.assertEqual(response.status_code, 404)
        response = self.api().post(self.url('aggregate', project_id=999999))
        self.assertEqual(response.status_code, 404)

    def test_cold_start_backfills_cache(self):
        self.make_report('success')
        self.assertFalse(self.fake.exists(metrics_service._meta_key(self.project.id)))
        response = self.api().get(self.url('dashboard') + '?days=7')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.fake.exists(metrics_service._meta_key(self.project.id)))
        self.assertTrue(self.fake.exists(
            metrics_service._daily_key(self.project.id, timezone.localdate())))
        for days in metrics_service.RANGE_CHOICES:
            self.assertTrue(self.fake.exists(
                metrics_service._stability_key(self.project.id, days)))

    def test_redis_unavailable_returns_503(self):
        broken = mock.MagicMock()
        broken.pipeline.side_effect = redis.exceptions.ConnectionError('down')
        with mock.patch.object(redis_runtime, 'get_client', return_value=broken):
            response = self.api().get(self.url('dashboard'))
            response2 = self.api().get(self.url('trend'))
        for res in (response, response2):
            self.assertEqual(res.status_code, 503)
            self.assertIn('指标服务暂不可用', res.json()['message'])

    def test_empty_project_has_no_data(self):
        response = self.api().get(self.url('dashboard'))
        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertFalse(data['has_data'])
        self.assertIsNone(data['cards']['pass_rate'])
        self.assertEqual(data['cards']['exec_count_7d'], 0)
        self.assertEqual(data['health'], [])
        self.assertEqual(data['stability']['stable_top3'], [])

    def test_manual_aggregate_idempotent(self):
        self.make_report('success')
        first = self.api().post(self.url('aggregate'))
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.json()['data']['recomputed'])
        day = timezone.localdate()
        row1 = self.fake.hgetall(metrics_service._daily_key(self.project.id, day))
        second = self.api().post(self.url('aggregate'))
        row2 = self.fake.hgetall(metrics_service._daily_key(self.project.id, day))
        self.assertEqual(second.status_code, 200)
        self.assertEqual(row1, row2)

    def test_trend_suite_filter(self):
        suite_a = self.make_suite('集A')
        suite_b = self.make_suite('集B')
        run_a = self.make_suite_run(suite_a, run_no=1, days_ago=1)
        run_b = self.make_suite_run(suite_b, run_no=1, days_ago=1)
        self.make_report('success', days_ago=1, suite_run=run_a)
        self.make_report('failed', days_ago=1, suite_run=run_b)
        metrics_service.aggregate_all(self.project.id)

        client = self.api()
        data = client.get(self.url('trend') + f'?days=7&suite_id={suite_a.id}').json()['data']
        self.assertEqual(sum(point['total'] for point in data['trend']), 1)
        self.assertEqual(sum(point['pass'] for point in data['trend']), 1)

        missing = client.get(self.url('trend') + '?days=7&suite_id=999999')
        self.assertEqual(missing.status_code, 200)
        self.assertTrue(all(point['total'] == 0 for point in missing.json()['data']['trend']))
        self.assertEqual(client.get(self.url('trend') + '?days=7&suite_id=x').status_code, 400)

    def test_suggest_fix_flag(self):
        run = self.make_report('failed')
        broken = Element.objects.create(project=self.project, name='失效元素')
        ElementCandidateStat.objects.create(
            element=broken, method='css selector', value='#x',
            fail_count=2, success_count=0, consecutive_fails=2)
        HealCandidate.objects.create(run=run, element=broken, candidates=[],
                                     confidence=0.5)
        untouched = Element.objects.create(project=self.project, name='无留痕元素')
        ElementCandidateStat.objects.create(
            element=untouched, method='css selector', value='#y',
            fail_count=1, success_count=0, consecutive_fails=1)
        metrics_service.aggregate_all(self.project.id)

        health = self.api().get(self.url('health')).json()['data']['health']
        by_id = {row['element_id']: row for row in health}
        self.assertTrue(by_id[broken.id]['suggest_fix'])
        self.assertFalse(by_id[untouched.id]['suggest_fix'])

    def test_exec_count_7d_fixed_window(self):
        self.make_report('success', days_ago=10)
        self.make_report('success', days_ago=0)
        self.make_report('success', days_ago=0)
        metrics_service.aggregate_all(self.project.id)
        client = self.api()
        for days in (30, 90):
            cards = client.get(self.url('dashboard') + f'?days={days}').json()['data']['cards']
            self.assertEqual(cards['exec_count_7d'], 2)


class MetricsConcurrencyTest(MetricsBase, TransactionTestCase):
    """回源并发互斥（test-spec 13）：两线程首查只聚合一次。"""

    def test_concurrent_cold_start_aggregates_once(self):
        self.make_report('success')
        real = metrics_service.aggregate_all
        calls = []
        barrier = threading.Barrier(2)

        def counting(project_id):
            calls.append(project_id)
            time.sleep(0.15)
            return real(project_id)

        errors = []

        def worker():
            try:
                barrier.wait(timeout=5)
                metrics_service.ensure_project_cached(self.project.id)
            except Exception as e:  # noqa: BLE001 线程内异常收集后统一断言
                errors.append(e)

        with mock.patch.object(metrics_service, 'aggregate_all', side_effect=counting):
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertEqual(len(calls), 1, f'回源被重复执行: {calls}')
