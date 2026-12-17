"""US-NAV-02 B2：全局概览集合聚合（KPI / keyword / trend 降级 / partial / 权限 / 查询预算）。

口径沿用 B1：窗口近 7 个自然日（Asia/Shanghai）、终态入分母、queued/running 只入
activity_count 与最近活动、原始计数、trend 补 7 天 0 值；keyword 只过滤 projects 数组。
"""
from datetime import datetime, time as dt_time, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth.models import User
from django.test import RequestFactory, TestCase
from django.urls import resolve
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import PlatformAccount, Project
from apps.ui_auto.models import TestCase as UiCase
from apps.ui_auto.models import TestReport
from apps.ui_auto.services import nav_overview
from apps.ui_auto.services.nav_overview import aggregate_collection

TZ = ZoneInfo(settings.TIME_ZONE)
URL = '/api/v1/ui/overview/'
TOP_FIELDS = {'as_of', 'timezone', 'window', 'kpi', 'projects'}
KPI_FIELDS = {'project_count', 'pass_count', 'total_count',
              'failing_projects', 'today_activity_count'}
PROJECT_FIELDS = {
    'id', 'pass_count', 'total_count', 'fail_count', 'blocked_count',
    'activity_count', 'last_activity_at', 'last_activity_status', 'trend',
}


def today():
    return timezone.localdate(timezone.now(), TZ)


def local_at(days_ago, hour=10):
    day = today() - timedelta(days=days_ago)
    return datetime.combine(day, dt_time(hour), tzinfo=TZ)


class GlobalOverviewTestBase(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='gv_owner', password='12345')
        self.member = User.objects.create_user(username='gv_member', password='12345')
        self.outsider = User.objects.create_user(username='gv_outsider', password='12345')
        self.staff = User.objects.create_user(
            username='gv_staff', password='12345', is_staff=True)
        self.supervisor = User.objects.create_user(username='gv_supervisor', password='12345')
        PlatformAccount.objects.create(user=self.supervisor, role=PlatformAccount.Role.SUPERVISOR)
        # owner 自有 p1/p2；member 只通过 members 关联 p3（owner=outsider）
        self.p1 = Project.objects.create(name='导航项目一', owner=self.owner)
        self.p2 = Project.objects.create(name='导航项目二', owner=self.owner)
        self.p3 = Project.objects.create(name='会员项目', owner=self.outsider)
        self.p3.members.add(self.member)
        self.case1 = UiCase.objects.create(project=self.p1, name='用例一')
        self.case2 = UiCase.objects.create(project=self.p2, name='用例二')
        self.case3 = UiCase.objects.create(project=self.p3, name='用例三')
        self.temp_case = UiCase.objects.create(
            project=self.p1, name='_dryrun_s9', is_temp=True)
        self.client = APIClient()

    def make_report(self, project, case, status, days_ago=0, hour=10):
        return TestReport.objects.create(
            project=project, case=case, status=status,
            started_at=local_at(days_ago, hour))

    def rows_by_id(self, data):
        return {row['id']: row for row in data['projects']}

    def trend_map(self, row):
        return {day['date']: day for day in row['trend']}


class GlobalOverviewKpiTest(GlobalOverviewTestBase):
    """三项目混合计数：KPI 全量、单项目行按项目、试跑排除、last_activity 不限窗口。"""

    def test_kpi_over_three_projects_mixed_status(self):
        # p1：今日 success + failed（1 通过 / 2 终态）
        self.make_report(self.p1, self.case1, 'success', days_ago=0)
        self.make_report(self.p1, self.case1, 'failed', days_ago=0)
        # p2：昨日与 2 天前均 success（全通过，不进 failing_projects）
        self.make_report(self.p2, self.case2, 'success', days_ago=1)
        self.make_report(self.p2, self.case2, 'success', days_ago=2)
        # p1：排队/执行中只入 activity，不入分母
        self.make_report(self.p1, self.case1, 'queued', days_ago=2)
        self.make_report(self.p1, self.case1, 'running', days_ago=2)

        self.client.force_login(self.owner)
        response = self.client.get(URL)

        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertEqual(set(data), TOP_FIELDS)
        self.assertEqual(data['timezone'], settings.TIME_ZONE)
        self.assertEqual(set(data['kpi']), KPI_FIELDS)
        self.assertEqual(data['kpi'], {
            'project_count': 2,
            'pass_count': 3,
            'total_count': 4,
            'failing_projects': 1,
            'today_activity_count': 2,
        })

        rows = self.rows_by_id(data)
        self.assertEqual(set(rows), {self.p1.id, self.p2.id})
        self.assertEqual(set(rows[self.p1.id]), PROJECT_FIELDS)
        self.assertEqual(rows[self.p1.id]['pass_count'], 1)
        self.assertEqual(rows[self.p1.id]['total_count'], 2)
        self.assertEqual(rows[self.p1.id]['fail_count'], 1)
        self.assertEqual(rows[self.p1.id]['blocked_count'], 0)
        self.assertEqual(rows[self.p1.id]['activity_count'], 4)
        # 最后写入的一条是 running（2 天前）
        self.assertEqual(rows[self.p1.id]['last_activity_status'], 'running')
        self.assertTrue(rows[self.p1.id]['last_activity_at'].startswith(
            (today() - timedelta(days=2)).isoformat()))
        self.assertEqual(rows[self.p2.id]['pass_count'], 2)
        self.assertEqual(rows[self.p2.id]['total_count'], 2)
        self.assertEqual(rows[self.p2.id]['last_activity_status'], 'success')

        trend = rows[self.p1.id]['trend']
        self.assertEqual(len(trend), 7)
        self.assertEqual(trend[0]['date'], (today() - timedelta(days=6)).isoformat())
        self.assertEqual(trend[-1]['date'], today().isoformat())
        today_row = self.trend_map(rows[self.p1.id])[today().isoformat()]
        self.assertEqual(today_row, {'date': today().isoformat(), 'pass_count': 1,
                                     'total_count': 2, 'activity_count': 2})
        two_days = self.trend_map(rows[self.p1.id])[
            (today() - timedelta(days=2)).isoformat()]
        self.assertEqual(two_days['total_count'], 0)
        self.assertEqual(two_days['activity_count'], 2)

    def test_project_without_reports_still_listed_with_zero_trend(self):
        self.make_report(self.p1, self.case1, 'success', days_ago=0)

        self.client.force_login(self.owner)
        data = self.client.get(URL).json()['data']

        rows = self.rows_by_id(data)
        self.assertEqual(set(rows), {self.p1.id, self.p2.id})
        empty = rows[self.p2.id]
        self.assertEqual(empty['total_count'], 0)
        self.assertEqual(empty['activity_count'], 0)
        self.assertIsNone(empty['last_activity_at'])
        self.assertIsNone(empty['last_activity_status'])
        self.assertEqual(len(empty['trend']), 7)
        self.assertTrue(all(day['pass_count'] == 0 and day['total_count'] == 0
                            and day['activity_count'] == 0 for day in empty['trend']))

    def test_temp_case_reports_excluded(self):
        self.make_report(self.p1, self.case1, 'success', days_ago=0)
        self.make_report(self.p1, self.temp_case, 'failed', days_ago=0)

        self.client.force_login(self.owner)
        data = self.client.get(URL).json()['data']

        self.assertEqual(data['kpi']['total_count'], 1)
        self.assertEqual(data['kpi']['pass_count'], 1)
        self.assertEqual(data['kpi']['today_activity_count'], 1)
        row = self.rows_by_id(data)[self.p1.id]
        self.assertEqual(row['total_count'], 1)
        self.assertEqual(row['activity_count'], 1)
        self.assertEqual(row['trend'][-1]['total_count'], 1)

    def test_last_activity_ignores_window(self):
        """最近活动取全量最新一条（不限窗口），窗口计数不含历史行。"""
        self.make_report(self.p1, self.case1, 'success', days_ago=1)
        self.make_report(self.p1, self.case1, 'failed', days_ago=30)

        self.client.force_login(self.owner)
        row = self.rows_by_id(self.client.get(URL).json()['data'])[self.p1.id]

        self.assertEqual(row['total_count'], 1)
        self.assertEqual(row['pass_count'], 1)
        self.assertEqual(row['last_activity_status'], 'failed')
        self.assertTrue(row['last_activity_at'].startswith(
            (today() - timedelta(days=30)).isoformat()))


class GlobalOverviewKeywordTest(GlobalOverviewTestBase):
    """keyword 只过滤 projects 数组；kpi 恒全量（大屏 KPI 不随搜索抖动）。"""

    def setUp(self):
        super().setUp()
        self.make_report(self.p1, self.case1, 'success', days_ago=0)
        self.make_report(self.p2, self.case2, 'failed', days_ago=0)

    def test_keyword_filters_projects_but_keeps_kpi(self):
        self.client.force_login(self.owner)
        full = self.client.get(URL).json()['data']
        filtered = self.client.get(URL, {'keyword': '项目二'}).json()['data']

        self.assertEqual(filtered['kpi'], full['kpi'])
        self.assertEqual(filtered['kpi']['project_count'], 2)
        self.assertEqual(filtered['kpi']['total_count'], 2)
        self.assertEqual(set(self.rows_by_id(filtered)), {self.p2.id})
        self.assertEqual(set(self.rows_by_id(full)), {self.p1.id, self.p2.id})

    def test_keyword_without_match_returns_empty_projects(self):
        self.client.force_login(self.owner)
        data = self.client.get(URL, {'keyword': '不存在的项目名'}).json()['data']

        self.assertEqual(data['projects'], [])
        self.assertEqual(data['kpi']['project_count'], 2)
        self.assertEqual(data['kpi']['pass_count'], 1)


class GlobalOverviewTrendDegradeTest(GlobalOverviewTestBase):
    """trend 降级：项目数超阈值或序列化体积超限时省略 trend 并标 trend_omitted。"""

    def setUp(self):
        super().setUp()
        self.make_report(self.p1, self.case1, 'success', days_ago=0)
        self.make_report(self.p2, self.case2, 'failed', days_ago=0)

    def test_trend_omitted_when_projects_over_cap(self):
        self.client.force_login(self.owner)
        with mock.patch.object(nav_overview, 'TREND_MAX_PROJECTS', 1):
            data = self.client.get(URL).json()['data']

        self.assertEqual(len(data['projects']), 2)
        for row in data['projects']:
            self.assertEqual(set(row), (PROJECT_FIELDS - {'trend'}) | {'trend_omitted'})
            self.assertTrue(row['trend_omitted'])
        # 降级不改 KPI：今日活动数仍取自同一批 trend 聚合
        self.assertEqual(data['kpi']['today_activity_count'], 2)
        self.assertEqual(data['kpi']['total_count'], 2)

    def test_trend_omitted_when_payload_too_large(self):
        self.client.force_login(self.owner)
        with mock.patch.object(nav_overview, 'TREND_PAYLOAD_LIMIT', 1):
            data = self.client.get(URL).json()['data']

        for row in data['projects']:
            self.assertNotIn('trend', row)
            self.assertTrue(row['trend_omitted'])

    def test_trend_kept_under_both_limits(self):
        self.client.force_login(self.owner)
        data = self.client.get(URL).json()['data']

        for row in data['projects']:
            self.assertIn('trend', row)
            self.assertNotIn('trend_omitted', row)
            self.assertEqual(len(row['trend']), 7)


class GlobalOverviewPartialTest(GlobalOverviewTestBase):
    """聚合异常降级：200 + partial:true + 空 projects（不抛 5xx）。"""

    def test_aggregate_error_returns_partial(self):
        self.client.force_login(self.owner)
        with mock.patch('apps.ui_auto.views.aggregate_collection',
                        side_effect=RuntimeError('boom')):
            response = self.client.get(URL)

        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertEqual(set(data), {'partial', 'kpi', 'projects'})
        self.assertTrue(data['partial'])
        self.assertEqual(data['projects'], [])
        self.assertEqual(data['kpi'], {
            'project_count': 2,
            'pass_count': 0,
            'total_count': 0,
            'failing_projects': 0,
            'today_activity_count': 0,
        })


class GlobalOverviewAccessTest(GlobalOverviewTestBase):
    """访问口径：未认证 403 / 非 GET 405 / member 只见成员项目 / staff 全集。"""

    def setUp(self):
        super().setUp()
        self.make_report(self.p1, self.case1, 'success', days_ago=0)
        self.make_report(self.p3, self.case3, 'failed', days_ago=0)

    def test_unauthenticated_returns_403(self):
        response = APIClient().get(URL)

        self.assertEqual(response.status_code, 403)
        body = response.json()
        self.assertEqual(body['code'], 403)
        self.assertEqual(body['message'], '未认证')
        self.assertNotIn('detail', body)

    def test_authenticated_post_returns_405(self):
        self.client.force_login(self.owner)
        response = self.client.post(URL, {}, format='json')

        self.assertEqual(response.status_code, 405)
        body = response.json()
        self.assertEqual(body['code'], 405)
        self.assertEqual(body['message'], 'Method Not Allowed')

    def test_unauthenticated_post_returns_403(self):
        response = APIClient().post(URL, {}, format='json')

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['message'], '未认证')

    def test_member_sees_only_member_projects(self):
        self.client.force_login(self.member)
        data = self.client.get(URL).json()['data']

        self.assertEqual(data['kpi']['project_count'], 1)
        self.assertEqual(set(self.rows_by_id(data)), {self.p3.id})
        self.assertEqual(data['kpi']['total_count'], 1)

    def test_outsider_sees_only_owned_projects(self):
        self.client.force_login(self.outsider)
        data = self.client.get(URL).json()['data']

        self.assertEqual(data['kpi']['project_count'], 1)  # 只有自有 p3
        self.assertEqual(set(self.rows_by_id(data)), {self.p3.id})

    def test_legacy_staff_sees_no_unrelated_projects(self):
        self.client.force_login(self.staff)
        data = self.client.get(URL).json()['data']

        self.assertEqual(data['kpi']['project_count'], 0)
        self.assertEqual(self.rows_by_id(data), {})

    def test_supervisor_sees_all_projects(self):
        self.client.force_login(self.supervisor)
        data = self.client.get(URL).json()['data']

        self.assertEqual(data['kpi']['project_count'], 3)
        self.assertEqual(set(self.rows_by_id(data)), {self.p1.id, self.p2.id, self.p3.id})


class GlobalOverviewQueryBudgetTest(GlobalOverviewTestBase):
    """端点查询预算：角色读取 1 + 可访问集 1 + 集合聚合 3，
    与项目数、报告量无关。

    视图自身不再额外查项目（聚合内核第 3 条查询已带名称与最近活动），故 owner
    与 member 端点固定 5 条；member 走同一可访问集查询，不额外增加 members 判定。
    """

    def _call(self, user, **params):
        """经 urls.py 解析真实路由直调视图，并把 request.user 直接挂上。

        原生 Django 视图下 DRF force_authenticate 无效；直接挂 user 同时剔除
        session/用户装载查询，只计量端点自身预算。
        """
        match = resolve(URL)
        request = RequestFactory().get(URL, params)
        request.user = user
        return match.func(request)

    def test_owner_endpoint_uses_five_queries(self):
        self.make_report(self.p1, self.case1, 'success', days_ago=0)
        with self.assertNumQueries(5):
            response = self._call(self.owner)
        self.assertEqual(response.status_code, 200)

        for offset in range(1, 6):
            self.make_report(self.p2, self.case2, 'failed', days_ago=offset)
        self.owner.refresh_from_db()
        with self.assertNumQueries(5):
            response = self._call(self.owner, keyword='导航')
        self.assertEqual(response.status_code, 200)

    def test_member_endpoint_uses_five_queries(self):
        with self.assertNumQueries(5):
            response = self._call(self.member)
        self.assertEqual(response.status_code, 200)

    def test_service_uses_three_queries(self):
        """集合聚合内核自身固定 3 条（不含可访问集查询）。"""
        self.make_report(self.p1, self.case1, 'success', days_ago=0)
        with self.assertNumQueries(3):
            data = aggregate_collection([self.p1.id, self.p2.id])
        self.assertEqual(set(self.rows_by_id(data)), {self.p1.id, self.p2.id})

    def test_collection_projects_annotate_only_consumed_fields(self):
        """项目注解只留被消费的最近活动 status/started_at（last_id 无消费方，已删）。"""
        self.make_report(self.p1, self.case1, 'success', days_ago=0)

        row = nav_overview._collection_projects([self.p1.id])[0]

        self.assertFalse(hasattr(row, 'last_id'))
        self.assertEqual(row.last_status, 'success')
        self.assertIsNotNone(row.last_started_at)
