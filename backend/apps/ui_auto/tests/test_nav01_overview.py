"""US-NAV-01 B1：项目概览指标（7 天窗口 / trend 补齐 / 试跑排除 / 固定 3 条查询）。"""
import json
from datetime import datetime, time as dt_time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth.models import User
from django.test import RequestFactory, TestCase
from django.urls import resolve
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import TestCase as UiCase
from apps.ui_auto.models import TestReport
from apps.ui_auto.services.nav_overview import aggregate_overview

TZ = ZoneInfo(settings.TIME_ZONE)
OVERVIEW_FIELDS = {
    'as_of', 'timezone', 'window', 'has_runs', 'pass_count', 'total_count',
    'fail_count', 'blocked_count', 'activity_count', 'last_activity_at',
    'last_activity_status', 'trend',
}


def today():
    return timezone.localdate(timezone.now(), TZ)


def local_at(days_ago, hour=10):
    day = today() - timedelta(days=days_ago)
    return datetime.combine(day, dt_time(hour), tzinfo=TZ)


class NavOverviewTestBase(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='ov_owner', password='12345')
        self.outsider = User.objects.create_user(username='ov_outsider', password='12345')
        self.project = Project.objects.create(name='概览项目', owner=self.owner)
        self.case = UiCase.objects.create(project=self.project, name='正式用例')
        self.temp_case = UiCase.objects.create(
            project=self.project, name='_dryrun_s9', is_temp=True)
        self.client = APIClient()

    def make_report(self, status, days_ago=0, hour=10, case=None, project=None):
        return TestReport.objects.create(
            project=project or self.project,
            case=case if case is not None else self.case,
            status=status, started_at=local_at(days_ago, hour))

    def overview(self, **kwargs):
        response = self.client.get(
            f'/api/v1/ui/projects/{self.project.id}/overview/', kwargs)
        return response

    def trend_map(self, data):
        return {row['date']: row for row in data['trend']}


class OverviewCountTest(NavOverviewTestBase):
    """混合状态 7 天计数、trend 逐日、边界日与试跑排除。"""

    def test_mixed_status_counts_and_trend(self):
        self.make_report('success', days_ago=0)
        self.make_report('failed', days_ago=0)
        self.make_report('success', days_ago=1)
        self.make_report('timeout', days_ago=1)
        self.make_report('blocked', days_ago=1)
        self.make_report('running', days_ago=2)
        self.make_report('queued', days_ago=2)
        self.make_report('success', days_ago=3)

        self.client.force_login(self.owner)
        response = self.overview()

        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertEqual(set(data), OVERVIEW_FIELDS)
        self.assertEqual(data['timezone'], settings.TIME_ZONE)
        self.assertEqual(data['pass_count'], 3)
        self.assertEqual(data['fail_count'], 2)  # failed 1 + timeout 1
        self.assertEqual(data['blocked_count'], 1)
        self.assertEqual(data['total_count'], 6)  # 四个终态，排队/执行中不计分母
        self.assertEqual(data['activity_count'], 8)
        self.assertTrue(data['has_runs'])
        self.assertEqual(data['last_activity_status'], 'success')  # 最后写入的一条（3 天前）
        self.assertTrue(data['last_activity_at'].startswith(
            (today() - timedelta(days=3)).isoformat()[:10]))

        since = datetime.fromisoformat(data['window']['since'])
        until = datetime.fromisoformat(data['window']['until'])
        self.assertEqual(
            since, datetime.combine(today() - timedelta(days=6), dt_time.min, tzinfo=TZ))
        self.assertEqual(
            until, datetime.combine(today() + timedelta(days=1), dt_time.min, tzinfo=TZ))

        trend = data['trend']
        self.assertEqual(len(trend), 7)
        self.assertEqual(trend[0]['date'], (today() - timedelta(days=6)).isoformat())
        self.assertEqual(trend[-1]['date'], today().isoformat())
        days = self.trend_map(data)
        self.assertEqual(
            days[today().isoformat()],
            {'date': today().isoformat(), 'pass_count': 1,
             'total_count': 2, 'activity_count': 2})
        day1 = (today() - timedelta(days=1)).isoformat()
        self.assertEqual(
            days[day1],
            {'date': day1, 'pass_count': 1, 'total_count': 3, 'activity_count': 3})
        day2 = (today() - timedelta(days=2)).isoformat()
        self.assertEqual(
            days[day2],
            {'date': day2, 'pass_count': 0, 'total_count': 0, 'activity_count': 2})
        day3 = (today() - timedelta(days=3)).isoformat()
        self.assertEqual(
            days[day3],
            {'date': day3, 'pass_count': 1, 'total_count': 1, 'activity_count': 1})
        for offset in (4, 5, 6):
            zero_day = (today() - timedelta(days=offset)).isoformat()
            self.assertEqual(
                days[zero_day],
                {'date': zero_day, 'pass_count': 0,
                 'total_count': 0, 'activity_count': 0})

    def test_window_boundaries_are_natural_days(self):
        """窗口含今日在内 7 个自然日：第 7 天 00:00 计入，再往前 1 分钟不计。"""
        self.make_report('success', days_ago=6, hour=0)
        self.make_report('failed', days_ago=7, hour=23)

        self.client.force_login(self.owner)
        data = self.overview().json()['data']

        self.assertEqual(data['total_count'], 1)
        self.assertEqual(data['pass_count'], 1)
        self.assertEqual(data['fail_count'], 0)
        self.assertEqual(data['activity_count'], 1)

    def test_temp_case_reports_excluded(self):
        """试跑临时用例的报告不进计数与 trend（既有报告口径）。"""
        self.make_report('success', days_ago=0)
        self.make_report('failed', days_ago=0, case=self.temp_case)

        self.client.force_login(self.owner)
        data = self.overview().json()['data']

        self.assertEqual(data['total_count'], 1)
        self.assertEqual(data['pass_count'], 1)
        self.assertEqual(data['fail_count'], 0)
        self.assertEqual(data['activity_count'], 1)
        self.assertEqual(data['trend'][-1]['total_count'], 1)

    def test_empty_project(self):
        self.client.force_login(self.owner)
        data = self.overview().json()['data']

        self.assertFalse(data['has_runs'])
        self.assertEqual(data['pass_count'], 0)
        self.assertEqual(data['total_count'], 0)
        self.assertEqual(data['fail_count'], 0)
        self.assertEqual(data['blocked_count'], 0)
        self.assertEqual(data['activity_count'], 0)
        self.assertIsNone(data['last_activity_at'])
        self.assertIsNone(data['last_activity_status'])
        self.assertEqual(len(data['trend']), 7)
        self.assertTrue(all(row['total_count'] == 0 and row['activity_count'] == 0
                            for row in data['trend']))
        self.assertEqual(data['trend'][-1]['date'], today().isoformat())

    def test_active_only_project(self):
        """只有排队/执行中：分母 0 但活动数 >0，last_activity 为最新一条。"""
        self.make_report('queued', days_ago=1)
        self.make_report('running', days_ago=0)

        self.client.force_login(self.owner)
        data = self.overview().json()['data']

        self.assertEqual(data['total_count'], 0)
        self.assertFalse(data['has_runs'])
        self.assertEqual(data['activity_count'], 2)
        self.assertEqual(data['last_activity_status'], 'running')
        self.assertIsNotNone(data['last_activity_at'])
        self.assertEqual(data['trend'][-1]['total_count'], 0)
        self.assertEqual(data['trend'][-1]['activity_count'], 1)

    def test_queued_without_started_at(self):
        """无 started_at 的排队行（存量/历史数据）不进窗口计数，但仍可作为最新活动。"""
        TestReport.objects.create(project=self.project, case=self.case, status='queued')

        self.client.force_login(self.owner)
        data = self.overview().json()['data']

        self.assertEqual(data['activity_count'], 0)
        self.assertEqual(data['total_count'], 0)
        self.assertFalse(data['has_runs'])
        self.assertEqual(data['last_activity_status'], 'queued')
        self.assertIsNone(data['last_activity_at'])

    def test_last_activity_ignores_window(self):
        """last_activity 取全量最新一条（不限窗口），窗口计数不含历史行。"""
        self.make_report('success', days_ago=1)
        self.make_report('failed', days_ago=30)

        self.client.force_login(self.owner)
        data = self.overview().json()['data']

        self.assertEqual(data['total_count'], 1)
        self.assertEqual(data['pass_count'], 1)
        self.assertEqual(data['last_activity_status'], 'failed')
        self.assertTrue(data['last_activity_at'].startswith(
            (today() - timedelta(days=30)).isoformat()[:10]))


class OverviewAccessTest(NavOverviewTestBase):
    """访问口径：未认证 403 / 非 GET 405 / 不存在 404 / 无权 403，错误统一信封。"""

    def test_outsider_returns_403(self):
        self.client.force_login(self.outsider)
        response = self.overview()
        self.assertEqual(response.status_code, 403)
        body = response.json()
        self.assertEqual(body['code'], 403)
        self.assertEqual(body['message'], '无权访问该项目')

    def test_missing_project_returns_404(self):
        self.client.force_login(self.owner)
        response = self.client.get('/api/v1/ui/projects/999999/overview/')
        self.assertEqual(response.status_code, 404)
        body = response.json()
        self.assertEqual(body['code'], 404)
        self.assertEqual(body['message'], '项目不存在')

    def test_unauthenticated_returns_403(self):
        """未认证：走 api_response 信封的「未认证」，不是 DRF 的 detail。"""
        response = APIClient().get(
            f'/api/v1/ui/projects/{self.project.id}/overview/')
        self.assertEqual(response.status_code, 403)
        body = response.json()
        self.assertEqual(body['code'], 403)
        self.assertEqual(body['message'], '未认证')
        self.assertNotIn('detail', body)

    def test_authenticated_post_returns_405(self):
        """已认证非 GET：401/403 口径不变，方法判定回信封 405。"""
        self.client.force_login(self.owner)
        response = self.client.post(
            f'/api/v1/ui/projects/{self.project.id}/overview/', {}, format='json')
        self.assertEqual(response.status_code, 405)
        body = response.json()
        self.assertEqual(body['code'], 405)
        self.assertEqual(body['message'], 'Method Not Allowed')

    def test_unauthenticated_post_returns_403(self):
        """鉴权先于方法判定：未认证 POST 回 403 而非 405。"""
        response = APIClient().post(
            f'/api/v1/ui/projects/{self.project.id}/overview/', {}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['message'], '未认证')

    def test_member_can_read(self):
        member = User.objects.create_user(username='ov_member', password='12345')
        self.project.members.add(member)
        self.client.force_login(member)
        self.assertEqual(self.overview().status_code, 200)


class OverviewQueryCountTest(NavOverviewTestBase):
    """每项目固定 3 条查询：状态分组 / 最新行 / 按日 trend。"""

    def test_single_project_uses_three_queries(self):
        self.make_report('success', days_ago=0)
        self.make_report('failed', days_ago=2)
        with self.assertNumQueries(3):
            data = aggregate_overview([self.project.id])
        self.assertEqual(set(data['projects']), {self.project.id})

    def test_multi_project_aggregate_shape(self):
        other = Project.objects.create(name='第二个项目', owner=self.owner)
        self.make_report('success', days_ago=0)
        self.make_report('blocked', days_ago=0, project=other)

        with self.assertNumQueries(6):
            data = aggregate_overview([self.project.id, other.id])

        self.assertEqual(set(data), {'as_of', 'timezone', 'window', 'projects'})
        self.assertEqual(set(data['projects']), {self.project.id, other.id})
        self.assertEqual(data['projects'][other.id]['blocked_count'], 1)
        self.assertEqual(data['projects'][other.id]['activity_count'], 1)
        self.assertEqual(len(data['projects'][self.project.id]['trend']), 7)
        self.assertEqual(data['timezone'], settings.TIME_ZONE)


class OverviewEndpointQueryBudgetTest(NavOverviewTestBase):
    """端点级查询预算：项目查询 1 + 聚合内核 3 + 成员判定 0/1，与报告量无关。"""

    def _call_overview(self, user):
        """经 urls.py 解析真实路由直调视图，并把 request.user 直接挂上。

        project_overview_view 是原生 Django 视图，DRF force_authenticate 对其无效；
        直接挂 user 同时剔除 session/用户装载查询，只计量端点自身预算。
        """
        url = f'/api/v1/ui/projects/{self.project.id}/overview/'
        match = resolve(url)
        request = RequestFactory().get(url)
        request.user = user
        return match.func(request, **match.kwargs)

    def test_owner_uses_four_queries(self):
        """owner：项目 1 + 内核 3 + 成员判定 0（owner 短路）；报告增多仍固定 4 条。"""
        self.make_report('success', days_ago=0)
        with self.assertNumQueries(4):
            response = self._call_overview(self.owner)
        self.assertEqual(response.status_code, 200)
        for offset in range(1, 6):
            self.make_report('failed', days_ago=offset)
        with self.assertNumQueries(4):
            response = self._call_overview(self.owner)
        self.assertEqual(json.loads(response.content)['data']['total_count'], 6)

    def test_unassigned_legacy_staff_is_denied_before_aggregation(self):
        """无业务角色的 staff 仅查询项目、成员关系与角色。"""
        staff = User.objects.create_user(
            username='ov_staff', password='12345', is_staff=True)
        with self.assertNumQueries(3):
            response = self._call_overview(staff)
        self.assertEqual(response.status_code, 403)

    def test_member_adds_one_membership_query(self):
        """member：多 1 条 members exists 判定（0/1 里的 1），合计 5 条。"""
        member = User.objects.create_user(username='ov_budget_member', password='12345')
        self.project.members.add(member)
        with self.assertNumQueries(5):
            response = self._call_overview(member)
        self.assertEqual(response.status_code, 200)
