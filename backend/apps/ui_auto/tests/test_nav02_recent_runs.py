"""US-NAV-02 B2：最近执行三源混排（tie-break / 截断 / 剔除 / url / 查询预算）。

口径：PlanRun + plan_run_id 为空的 SuiteRun + 有效用例（非孤儿、非试跑）的 TestReport
（manual/batch 单跑）各自 created_by=当前用户且落在可访问项目集内，各取 30 条后归并取 20。
"""
from datetime import datetime, timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import PlanRun, SuiteRun, TestPlan, TestReport, TestSuite
from apps.ui_auto.models import TestCase as UiCase
from apps.ui_auto.services.recent_runs import NOTE_HINT, recent_runs

URL = '/api/v1/ui/my/recent-runs/'
ROW_BASE_FIELDS = {'type', 'title', 'status', 'occurred_at', 'url', 'project'}
_USE_DEFAULT = object()  # 显式 None 表示「计划已删除 / 用例已成孤儿」，与默认值区分


def base_time():
    return (timezone.now() - timedelta(hours=6)).replace(microsecond=0)


class RecentRunsTestBase(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='rr_owner', password='12345')
        self.member = User.objects.create_user(username='rr_member', password='12345')
        self.other = User.objects.create_user(username='rr_other', password='12345')
        self.p1 = Project.objects.create(name='时间线项目', owner=self.owner)
        self.p_other = Project.objects.create(name='他人项目', owner=self.other)
        self.plan = TestPlan.objects.create(project=self.p1, name='冒烟计划',
                                            created_by=self.owner)
        self.suite = TestSuite.objects.create(project=self.p1, name='冒烟测试集')
        self.case = UiCase.objects.create(project=self.p1, name='登录用例')
        self.client = APIClient()

    def stamp(self, obj, when):
        type(obj).objects.filter(pk=obj.pk).update(created_at=when)

    def make_plan_run(self, plan=_USE_DEFAULT, run_no=1, status='passed', when=None,
                      created_by=None):
        run = PlanRun.objects.create(
            plan=self.plan if plan is _USE_DEFAULT else plan,
            run_no=run_no, status=status,
            created_by=created_by if created_by is not None else self.owner)
        if when is not None:
            self.stamp(run, when)
        return run

    def make_suite_run(self, suite=_USE_DEFAULT, run_no=1, when=None, plan_run_id=None,
                       created_by=None):
        run = SuiteRun.objects.create(
            suite=self.suite if suite is _USE_DEFAULT else suite,
            run_no=run_no,
            created_by=created_by if created_by is not None else self.owner,
            plan_run_id=plan_run_id)
        if when is not None:
            self.stamp(run, when)
        return run

    def make_report(self, case=_USE_DEFAULT, project=_USE_DEFAULT, trigger_type='manual',
                    when=None, created_by=None):
        report = TestReport.objects.create(
            project=self.p1 if project is _USE_DEFAULT else project,
            case=self.case if case is _USE_DEFAULT else case,
            status='success', trigger_type=trigger_type,
            created_by=created_by if created_by is not None else self.owner,
            started_at=timezone.now())
        if when is not None:
            self.stamp(report, when)
        return report


class RecentRunsMergeTest(RecentRunsTestBase):
    """三源混排：时间倒序 → 同刻 plan>suite>case → id 倒序。"""

    def test_three_sources_sorted_with_tie_break(self):
        now = base_time()
        plan_run = self.make_plan_run(when=now + timedelta(minutes=3))
        suite_run = self.make_suite_run(when=now + timedelta(minutes=1))
        report = self.make_report(when=now + timedelta(minutes=2))

        data = recent_runs(self.owner)

        self.assertEqual(data['note_hint'], NOTE_HINT)
        self.assertEqual([row['type'] for row in data['results']], ['plan', 'case', 'suite'])
        self.assertEqual([row['occurred_at'] for row in data['results']], [
            now + timedelta(minutes=3),
            now + timedelta(minutes=2),
            now + timedelta(minutes=1),
        ])
        self.assertEqual(data['results'][0]['url'],
                         f'/ui-auto/projects/{self.p1.id}/plans/'
                         f'{self.plan.id}/runs/{plan_run.id}/report')
        self.assertEqual(data['results'][1]['url'],
                         f'/ui-auto/projects/{self.p1.id}/reports/{report.id}/detail')
        self.assertEqual(data['results'][2]['url'],
                         f'/ui-auto/projects/{self.p1.id}/suites/'
                         f'{self.suite.id}/runs/{suite_run.id}')

    def test_same_timestamp_orders_plan_suite_case(self):
        same = base_time()
        self.make_suite_run(when=same)
        self.make_report(when=same)
        self.make_plan_run(when=same)

        results = recent_runs(self.owner)['results']

        self.assertEqual([row['type'] for row in results], ['plan', 'suite', 'case'])
        self.assertEqual(results[0]['title'], '冒烟计划 第1轮')
        self.assertEqual(results[1]['title'], '冒烟测试集 第1轮')
        self.assertEqual(results[2]['title'], '登录用例')
        # 三行同一时刻，顺序只由类型权重决定
        self.assertEqual(len({row['occurred_at'] for row in results}), 1)

    def test_same_type_same_timestamp_orders_by_id_desc(self):
        same = base_time()
        first = self.make_report(when=same)
        second = self.make_report(when=same)
        third = self.make_report(when=same)

        results = recent_runs(self.owner)['results']

        self.assertEqual(
            [row['url'] for row in results],
            [f'/ui-auto/projects/{self.p1.id}/reports/{r.id}/detail'
             for r in (third, second, first)])

    def test_row_shape_and_project_block(self):
        self.make_plan_run(status='running', when=base_time())

        row = recent_runs(self.owner)['results'][0]

        self.assertEqual(set(row), ROW_BASE_FIELDS)
        self.assertEqual(row['project'], {'id': self.p1.id, 'name': '时间线项目'})
        self.assertNotIn('batch', row)
        self.assertIsInstance(row['occurred_at'], datetime)

    def test_limit_twenty_newest(self):
        start = base_time()
        for index in range(25):
            case = UiCase.objects.create(project=self.p1, name=f'用例{index:02d}')
            self.make_report(case=case, when=start + timedelta(minutes=index))

        results = recent_runs(self.owner)['results']

        self.assertEqual(len(results), 20)
        self.assertEqual([row['title'] for row in results],
                         [f'用例{index:02d}' for index in range(24, 4, -1)])

    def test_only_current_user_rows(self):
        self.make_plan_run(when=base_time(), created_by=self.other)
        self.make_report(when=base_time(), created_by=self.other)
        self.make_suite_run(when=base_time(), created_by=self.other)

        self.assertEqual(recent_runs(self.owner)['results'], [])


class RecentRunsExclusionTest(RecentRunsTestBase):
    """剔除：plan 删除行 / plan_run_id 非空的集运行 / 孤儿报告 / 试跑报告 / 无权限项目。"""

    def test_plan_deleted_run_excluded(self):
        self.make_plan_run(plan=None, run_no=99, when=base_time())

        self.assertEqual(recent_runs(self.owner)['results'], [])

    def test_plan_triggered_suite_run_excluded(self):
        self.make_plan_run(when=base_time())
        self.make_suite_run(run_no=2, when=base_time(), plan_run_id=1)

        results = recent_runs(self.owner)['results']

        self.assertEqual([row['type'] for row in results], ['plan'])

    def test_orphan_report_excluded(self):
        self.make_report(case=None, when=base_time())

        self.assertEqual(recent_runs(self.owner)['results'], [])

    def test_temp_case_report_excluded(self):
        """录制试跑的临时用例报告与报告中心一致：不进时间线，只剩正式那条。"""
        temp_case = UiCase.objects.create(project=self.p1, name='_dryrun_s7', is_temp=True)
        self.make_report(case=temp_case, when=base_time() + timedelta(minutes=2))
        formal = self.make_report(when=base_time())

        results = recent_runs(self.owner)['results']

        self.assertEqual([row['url'] for row in results],
                         [f'/ui-auto/projects/{self.p1.id}/reports/{formal.id}/detail'])

    def test_orphan_reports_do_not_crowd_out_valid_rows(self):
        """30+ 条更新的孤儿报告不得占满候选窗口，后面的有效行仍要出现。"""
        start = base_time()
        for index in range(31):
            self.make_report(case=None, when=start + timedelta(minutes=index + 1))
        valid = self.make_report(when=start)

        results = recent_runs(self.owner)['results']

        self.assertEqual([row['url'] for row in results],
                         [f'/ui-auto/projects/{self.p1.id}/reports/{valid.id}/detail'])

    def test_inaccessible_project_rows_hidden(self):
        plan = TestPlan.objects.create(project=self.p_other, name='他人计划',
                                       created_by=self.owner)
        suite = TestSuite.objects.create(project=self.p_other, name='他人测试集')
        case = UiCase.objects.create(project=self.p_other, name='他人用例')
        self.make_plan_run(plan=plan, when=base_time())
        self.make_suite_run(suite=suite, when=base_time())
        self.make_report(case=case, project=self.p_other, when=base_time())
        self.make_report(when=base_time())  # 控制组：自有项目同一时刻的三源之一

        results = recent_runs(self.owner)['results']

        self.assertEqual([row['type'] for row in results], ['case'])
        self.assertEqual(results[0]['project']['id'], self.p1.id)
        # 「我的」口径：他人创建的运行不出现在当前用户时间线
        self.assertEqual(recent_runs(self.other)['results'], [])


class RecentRunsBatchAndUrlTest(RecentRunsTestBase):
    """batch 标记仅 case 行；四种 url 形态由后端生成。"""

    def test_batch_flag_only_on_batch_case_rows(self):
        self.make_report(trigger_type='batch', when=base_time() + timedelta(minutes=2))
        self.make_report(trigger_type='manual', when=base_time() + timedelta(minutes=1))
        self.make_plan_run(when=base_time())

        results = recent_runs(self.owner)['results']
        by_type = {}
        for row in results:
            by_type.setdefault(row['type'], []).append(row)

        self.assertTrue(by_type['case'][0]['batch'])
        self.assertNotIn('batch', by_type['case'][1])
        self.assertNotIn('batch', by_type['plan'][0])

    def test_running_and_paused_plan_url_without_report_suffix(self):
        for index, status in enumerate(('running', 'paused')):
            plan = TestPlan.objects.create(project=self.p1, name=f'计划{index}',
                                           created_by=self.owner)
            run = self.make_plan_run(plan=plan, status=status,
                                     when=base_time() + timedelta(minutes=index))

            row = next(r for r in recent_runs(self.owner)['results']
                       if r['url'].endswith(f'/runs/{run.id}'))
            self.assertEqual(row['status'], status)
            self.assertEqual(row['url'],
                             f'/ui-auto/projects/{self.p1.id}/plans/{plan.id}/runs/{run.id}')

    def test_terminal_plan_url_has_report_suffix(self):
        for index, status in enumerate(('passed', 'failed', 'conditional', 'aborted')):
            plan = TestPlan.objects.create(project=self.p1, name=f'终态计划{index}',
                                           created_by=self.owner)
            run = self.make_plan_run(plan=plan, status=status,
                                     when=base_time() + timedelta(minutes=index))

            row = next(r for r in recent_runs(self.owner)['results']
                       if f'/runs/{run.id}' in r['url'])
            self.assertTrue(row['url'].endswith(f'/runs/{run.id}/report'))

    def test_case_title_uses_case_name_and_project_id(self):
        self.make_report(when=base_time())

        row = recent_runs(self.owner)['results'][0]

        self.assertEqual(row['type'], 'case')
        self.assertEqual(row['title'], '登录用例')
        self.assertEqual(row['project'], {'id': self.p1.id, 'name': '时间线项目'})


class RecentRunsQueryBudgetTest(RecentRunsTestBase):
    """SQL 固定 5：角色读取 1 + 可访问集 1 + 三源各 1。"""

    def test_recent_runs_uses_four_queries(self):
        self.make_plan_run(when=base_time())
        self.make_suite_run(when=base_time())
        self.make_report(when=base_time())

        with self.assertNumQueries(5):
            data = recent_runs(self.owner)

        self.assertEqual(len(data['results']), 3)


class RecentRunsApiTest(RecentRunsTestBase):
    """端点口径：未认证 403 / 非 GET 405 / 200 透出三源结果。"""

    def test_unauthenticated_returns_403(self):
        response = APIClient().get(URL)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['message'], '未认证')

    def test_authenticated_post_returns_405(self):
        self.client.force_login(self.owner)
        response = self.client.post(URL, {}, format='json')

        self.assertEqual(response.status_code, 405)
        body = response.json()
        self.assertEqual(body['code'], 405)
        self.assertEqual(body['message'], 'Method Not Allowed')

    def test_get_returns_recent_results(self):
        self.make_report(trigger_type='batch', when=base_time())
        self.client.force_login(self.owner)
        response = self.client.get(URL)

        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertEqual(data['note_hint'], NOTE_HINT)
        self.assertEqual(len(data['results']), 1)
        self.assertEqual(data['results'][0]['type'], 'case')
        self.assertTrue(data['results'][0]['batch'])
        # 线上形态：occurred_at 是 ISO 字符串（服务层为 datetime，由 JsonResponse 序列化）
        self.assertIsInstance(data['results'][0]['occurred_at'], str)

    def test_member_sees_member_project_runs(self):
        member = self.member
        self.p1.members.add(member)
        self.make_report(when=base_time(), created_by=member)

        self.client.force_login(member)
        data = self.client.get(URL).json()['data']

        self.assertEqual(len(data['results']), 1)
        self.assertEqual(data['results'][0]['project']['id'], self.p1.id)
