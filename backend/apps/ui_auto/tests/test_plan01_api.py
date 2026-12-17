"""US-PLAN-01 A 组：计划端点测试（CRUD/状态机/阶段编排/运行只读/删除保护）。

路由用本模块局部 urlpatterns（主代理随后挂载到 apps/ui_auto/urls.py，路径口径与此处
一致）；项目成员鉴权与既有用例/测试集 API 同族（不存在 404 / 无权限 403）。
覆盖：计划 CRUD 与重名、激活校验（0 阶段 / 阶段测试集为空）、状态机单向与幂等、
active 编排只读、归档运行中阻断、复制为新草稿（名称去重 + 阶段拷贝）、阶段默认值/
顺延/跨项目校验/删除重排/重排集合校验、运行列表注解与分页、suite_guard 真实删除保护。
"""
import shutil
import tempfile

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import path
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto import plan_views, suite_views
from apps.ui_auto.models import PlanRun, PlanStage, TestPlan, TestSuite
from apps.ui_auto.services.suite_guard import find_blocking_plans

urlpatterns = [
    path('api/v1/ui/projects/<int:project_id>/plans/',
         plan_views.PlanListCreateView.as_view()),
    path('api/v1/ui/plans/<int:plan_id>/', plan_views.PlanDetailView.as_view()),
    path('api/v1/ui/plans/<int:plan_id>/activate/', plan_views.PlanActivateView.as_view()),
    path('api/v1/ui/plans/<int:plan_id>/archive/', plan_views.PlanArchiveView.as_view()),
    path('api/v1/ui/plans/<int:plan_id>/duplicate/', plan_views.PlanDuplicateView.as_view()),
    path('api/v1/ui/plans/<int:plan_id>/stages/',
         plan_views.PlanStageListCreateView.as_view()),
    path('api/v1/ui/plans/<int:plan_id>/stages/reorder/',
         plan_views.PlanStageReorderView.as_view()),
    path('api/v1/ui/plans/<int:plan_id>/stages/<int:stage_id>/',
         plan_views.PlanStageDetailView.as_view()),
    path('api/v1/ui/plans/<int:plan_id>/runs/', plan_views.PlanRunListView.as_view()),
    # 删除保护断言（suite_guard 真实查询）走既有测试集删除端点
    path('api/v1/ui/suites/<int:suite_id>/', suite_views.SuiteDetailView.as_view()),
]

# 项目创建信号会预建 clients/client_<id>/，重定向临时目录避免污染仓库运行目录
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_plan01_api_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT,
                   ROOT_URLCONF='apps.ui_auto.tests.test_plan01_api')
class PlanApiBase(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='plan_owner', password='12345')
        self.stranger = User.objects.create_user(username='plan_stranger', password='12345')
        self.project = Project.objects.create(name='计划项目', owner=self.user)
        self.other_project = Project.objects.create(name='外部计划项目', owner=self.stranger)
        self.client.force_authenticate(user=self.user)
        self.list_url = f'/api/v1/ui/projects/{self.project.id}/plans/'

    def _plan(self, name='回归计划', project=None, status='draft', **kwargs):
        return TestPlan.objects.create(
            project=project or self.project, name=name, status=status,
            created_by=self.user, **kwargs)

    def _suite(self, name='冒烟集', project=None):
        return TestSuite.objects.create(
            project=project or self.project, name=name, created_by=self.user)

    def _stage(self, plan, suite, stage_no=1, name='', gate_rule='strict'):
        return PlanStage.objects.create(
            plan=plan, stage_no=stage_no, name=name, suite=suite,
            gate_rule=gate_rule, created_by=self.user)

    def _run(self, plan, run_no=1, status='passed', **kwargs):
        return PlanRun.objects.create(
            plan=plan, run_no=run_no, status=status, trigger_by=self.user, **kwargs)

    def _detail_url(self, plan):
        return f'/api/v1/ui/plans/{plan.id}/'

    def _activate_url(self, plan):
        return f'/api/v1/ui/plans/{plan.id}/activate/'

    def _archive_url(self, plan):
        return f'/api/v1/ui/plans/{plan.id}/archive/'

    def _duplicate_url(self, plan):
        return f'/api/v1/ui/plans/{plan.id}/duplicate/'

    def _stages_url(self, plan):
        return f'/api/v1/ui/plans/{plan.id}/stages/'

    def _stage_url(self, plan, stage):
        return f'/api/v1/ui/plans/{plan.id}/stages/{stage.id}/'

    def _reorder_url(self, plan):
        return f'/api/v1/ui/plans/{plan.id}/stages/reorder/'

    def _runs_url(self, plan):
        return f'/api/v1/ui/plans/{plan.id}/runs/'


class PlanCrudApiTest(PlanApiBase):
    """A-1/A-2/A-3：创建、列表（注解/分页/排序）、详情、草稿编辑。"""

    def test_create_plan_as_draft(self):
        response = self.client.post(self.list_url, {'name': ' 冒烟计划 ', 'goal': '覆盖登录'},
                                    format='json')
        self.assertEqual(response.status_code, 201)
        data = response.data['data']
        self.assertEqual(data['name'], '冒烟计划')
        self.assertEqual(data['goal'], '覆盖登录')
        self.assertEqual(data['project'], self.project.id)
        self.assertEqual(data['status'], 'draft')
        self.assertEqual(data['status_display'], '草稿')
        self.assertEqual(data['created_by'], self.user.id)
        self.assertEqual(data['stage_count'], 0)
        self.assertIsNone(data['last_run_status'])
        self.assertTrue(TestPlan.objects.filter(id=data['id'], status='draft').exists())

    def test_create_requires_name(self):
        # 空白名在模型字段层（allow_blank=False）先被拦下，validate_name 只兜非空校验
        for name in ('   ', 'x' * 101):
            response = self.client.post(self.list_url, {'name': name}, format='json')
            self.assertEqual(response.status_code, 400)
        self.assertFalse(TestPlan.objects.filter(project=self.project).exists())

    def test_create_duplicate_name_rejected(self):
        self._plan('同名计划')
        response = self.client.post(self.list_url, {'name': '同名计划'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '同名计划已存在')
        self.assertEqual(TestPlan.objects.filter(name='同名计划').count(), 1)

    def test_list_paginates_newest_first(self):
        for index in range(3):
            self._plan(f'计划{index}')
        response = self.client.get(self.list_url, {'page_size': 2})
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['total'], 3)
        self.assertEqual(len(data['results']), 2)
        self.assertEqual(data['results'][0]['name'], '计划2')
        page2 = self.client.get(self.list_url, {'page': 2, 'page_size': 2})
        self.assertEqual(len(page2.data['data']['results']), 1)
        self.assertEqual(page2.data['data']['results'][0]['name'], '计划0')

    def test_list_annotates_stage_count_and_last_run(self):
        plan = self._plan('注解计划')
        suite = self._suite('注解集')
        self._stage(plan, suite, 1, '阶段一')
        self._stage(plan, suite, 2, '阶段二')
        self._run(plan, run_no=1, status='passed')
        latest = self._run(plan, run_no=2, status='running', current_stage_no=2,
                           started_at=timezone.now())
        response = self.client.get(self.list_url)
        row = response.data['data']['results'][0]
        self.assertEqual(row['stage_count'], 2)
        self.assertEqual(row['last_run_id'], latest.id)
        self.assertEqual(row['last_run_status'], 'running')
        self.assertEqual(row['last_run_current_stage_no'], 2)
        self.assertIsNotNone(row['last_run_at'])

    def test_list_isolated_by_project(self):
        self._plan('本项目计划')
        self._plan('外部计划', project=self.other_project)
        response = self.client.get(self.list_url)
        self.assertEqual([row['name'] for row in response.data['data']['results']],
                         ['本项目计划'])

    def test_detail_returns_ordered_stages(self):
        plan = self._plan('详情计划')
        suite = self._suite('详情集')
        self._stage(plan, suite, 1, '阶段一', 'manual')
        self._stage(plan, suite, 2, '阶段二', 'auto')
        response = self.client.get(self._detail_url(plan))
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['stage_count'], 2)
        self.assertEqual([row['stage_no'] for row in data['stages']], [1, 2])
        self.assertEqual(data['stages'][0]['name'], '阶段一')
        self.assertEqual(data['stages'][0]['suite_name'], '详情集')
        self.assertEqual(data['stages'][0]['gate_rule'], 'manual')
        self.assertEqual(data['stages'][0]['gate_rule_display'], '人工确认')

    def test_patch_draft_updates_fields(self):
        plan = self._plan('原计划', goal='原目标')
        response = self.client.patch(self._detail_url(plan),
                                    {'name': '新计划', 'goal': '新目标'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['name'], '新计划')
        self.assertEqual(response.data['data']['goal'], '新目标')
        plan.refresh_from_db()
        self.assertEqual(plan.name, '新计划')
        self.assertEqual(plan.goal, '新目标')

    def test_patch_same_name_allowed(self):
        plan = self._plan('保持同名')
        response = self.client.patch(self._detail_url(plan), {'name': '保持同名'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['name'], '保持同名')

    def test_patch_duplicate_name_rejected(self):
        self._plan('已占用')
        plan = self._plan('待改')
        response = self.client.patch(self._detail_url(plan), {'name': '已占用'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '同名计划已存在')

    def test_patch_active_plan_conflict(self):
        plan = self._plan('进行中计划', status='active')
        response = self.client.patch(self._detail_url(plan), {'name': '改名'}, format='json')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['message'], '进行中/已归档计划不可编辑，请复制为新草稿')
        plan.refresh_from_db()
        self.assertEqual(plan.name, '进行中计划')

    def test_patch_archived_plan_conflict(self):
        plan = self._plan('已归档计划', status='archived')
        response = self.client.patch(self._detail_url(plan), {'goal': '改目标'}, format='json')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['message'], '进行中/已归档计划不可编辑，请复制为新草稿')

    def test_detail_missing_plan_404(self):
        response = self.client.get('/api/v1/ui/plans/999999/')
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data['message'], '计划不存在')

    def test_detail_other_project_403(self):
        plan = self._plan(project=self.other_project)
        response = self.client.get(self._detail_url(plan))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data['message'], '无权访问该计划')

    def test_list_other_project_403(self):
        response = self.client.get(f'/api/v1/ui/projects/{self.other_project.id}/plans/')
        self.assertEqual(response.status_code, 403)

    def test_list_missing_project_404(self):
        response = self.client.get('/api/v1/ui/projects/999999/plans/')
        self.assertEqual(response.status_code, 404)

    def test_create_other_project_403(self):
        response = self.client.post(f'/api/v1/ui/projects/{self.other_project.id}/plans/',
                                    {'name': '越权计划'}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertFalse(TestPlan.objects.filter(name='越权计划').exists())

    def test_activate_other_project_403(self):
        plan = self._plan(project=self.other_project)
        response = self.client.post(self._activate_url(plan))
        self.assertEqual(response.status_code, 403)


class PlanActivateArchiveApiTest(PlanApiBase):
    """A-4/A-5：激活校验与幂等、归档前置条件与幂等。"""

    def test_activate_without_stages_rejected(self):
        plan = self._plan('空计划')
        response = self.client.post(self._activate_url(plan))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['data']['errors'], ['至少添加一个阶段'])
        plan.refresh_from_db()
        self.assertEqual(plan.status, 'draft')

    def test_activate_collects_stage_suite_errors(self):
        plan = self._plan('缺集计划')
        suite = self._suite()
        self._stage(plan, suite, 1, '阶段一')
        self._stage(plan, None, 2, '阶段二')
        self._stage(plan, None, 3, '阶段三')
        response = self.client.post(self._activate_url(plan))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['data']['errors'],
                         ['阶段 2 未选择测试集', '阶段 3 未选择测试集'])
        plan.refresh_from_db()
        self.assertEqual(plan.status, 'draft')

    def test_activate_success_and_idempotent(self):
        plan = self._plan('待激活计划')
        suite = self._suite()
        self._stage(plan, suite, 1, '阶段一')
        response = self.client.post(self._activate_url(plan))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['status'], 'active')
        plan.refresh_from_db()
        self.assertEqual(plan.status, 'active')
        again = self.client.post(self._activate_url(plan))
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.data['data']['status'], 'active')

    def test_activate_archived_conflict(self):
        plan = self._plan('已归档', status='archived')
        response = self.client.post(self._activate_url(plan))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['message'], '已归档计划不可激活，请复制为新草稿')
        plan.refresh_from_db()
        self.assertEqual(plan.status, 'archived')

    def test_archive_draft_conflict(self):
        plan = self._plan('草稿计划')
        response = self.client.post(self._archive_url(plan))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['message'], '草稿计划不可归档，请先激活')

    def test_archive_blocked_by_running_run(self):
        plan = self._plan('运行中计划', status='active')
        self._run(plan, run_no=1, status='running')
        response = self.client.post(self._archive_url(plan))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['message'], '有进行中的计划运行，请先终止或等待结束')
        plan.refresh_from_db()
        self.assertEqual(plan.status, 'active')

    def test_archive_blocked_by_paused_run(self):
        plan = self._plan('暂停计划', status='active')
        self._run(plan, run_no=1, status='paused')
        response = self.client.post(self._archive_url(plan))
        self.assertEqual(response.status_code, 409)

    def test_archive_active_success(self):
        plan = self._plan('可归档计划', status='active')
        self._run(plan, run_no=1, status='passed', started_at=timezone.now(),
                  finished_at=timezone.now())
        response = self.client.post(self._archive_url(plan))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['status'], 'archived')
        plan.refresh_from_db()
        self.assertEqual(plan.status, 'archived')

    def test_archive_archived_idempotent(self):
        plan = self._plan('已归档计划', status='archived')
        response = self.client.post(self._archive_url(plan))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['status'], 'archived')


class PlanDeleteApiTest(PlanApiBase):
    """A-3 删除口径：active 先归档；draft/archived 可删，PlanRun 置空保留。"""

    def test_delete_active_conflict(self):
        plan = self._plan('进行中计划', status='active')
        response = self.client.delete(self._detail_url(plan))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['message'], '进行中计划不可删除，请先归档')
        self.assertTrue(TestPlan.objects.filter(id=plan.id).exists())

    def test_delete_draft_removes_stages(self):
        plan = self._plan('可删草稿')
        suite = self._suite()
        self._stage(plan, suite, 1, '阶段一')
        response = self.client.delete(self._detail_url(plan))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(TestPlan.objects.filter(id=plan.id).exists())
        self.assertFalse(PlanStage.objects.filter(plan_id=plan.id).exists())

    def test_delete_archived_keeps_plan_run(self):
        plan = self._plan('已归档计划', status='archived')
        run = self._run(plan, run_no=1, status='failed')
        response = self.client.delete(self._detail_url(plan))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(TestPlan.objects.filter(id=plan.id).exists())
        run.refresh_from_db()
        self.assertIsNone(run.plan_id)

    def test_delete_missing_plan_404(self):
        response = self.client.delete('/api/v1/ui/plans/999999/')
        self.assertEqual(response.status_code, 404)

    def test_delete_other_project_403(self):
        plan = self._plan(project=self.other_project)
        response = self.client.delete(self._detail_url(plan))
        self.assertEqual(response.status_code, 403)
        self.assertTrue(TestPlan.objects.filter(id=plan.id).exists())


class PlanDuplicateApiTest(PlanApiBase):
    """A-6：复制为新草稿（名称去重 + goal/阶段拷贝，不继承运行）。"""

    def test_duplicate_copies_stages(self):
        plan = self._plan('回归计划', goal='回归目标', status='active')
        suite = self._suite('复制集')
        other = self._suite('第二集')
        self._stage(plan, suite, 1, '阶段一', 'manual')
        self._stage(plan, other, 2, '阶段二', 'auto')
        self._run(plan, run_no=1, status='passed')
        response = self.client.post(self._duplicate_url(plan))
        self.assertEqual(response.status_code, 201)
        data = response.data['data']
        self.assertEqual(data['name'], '回归计划 副本')
        self.assertEqual(data['status'], 'draft')
        self.assertEqual(data['goal'], '回归目标')
        self.assertEqual(data['stage_count'], 2)
        self.assertEqual([row['stage_no'] for row in data['stages']], [1, 2])
        self.assertEqual([row['name'] for row in data['stages']], ['阶段一', '阶段二'])
        self.assertEqual([row['suite'] for row in data['stages']], [suite.id, other.id])
        self.assertEqual([row['gate_rule'] for row in data['stages']], ['manual', 'auto'])
        self.assertFalse(PlanRun.objects.filter(plan_id=data['id']).exists())
        # 源计划状态不受复制影响
        plan.refresh_from_db()
        self.assertEqual(plan.status, 'active')

    def test_duplicate_name_suffix_increments(self):
        plan = self._plan('回归计划')
        first = self.client.post(self._duplicate_url(plan))
        second = self.client.post(self._duplicate_url(plan))
        third = self.client.post(self._duplicate_url(plan))
        self.assertEqual(first.data['data']['name'], '回归计划 副本')
        self.assertEqual(second.data['data']['name'], '回归计划 副本 2')
        self.assertEqual(third.data['data']['name'], '回归计划 副本 3')
        self.assertEqual(TestPlan.objects.filter(project=self.project).count(), 4)

    def test_duplicate_archived_keeps_empty_suite(self):
        plan = self._plan('已归档计划', status='archived')
        self._stage(plan, None, 1, '测试集已删除')
        response = self.client.post(self._duplicate_url(plan))
        self.assertEqual(response.status_code, 201)
        stages = response.data['data']['stages']
        self.assertEqual(len(stages), 1)
        self.assertIsNone(stages[0]['suite'])
        self.assertEqual(stages[0]['suite_name'], '')

    def test_duplicate_missing_plan_404(self):
        response = self.client.post('/api/v1/ui/plans/999999/duplicate/')
        self.assertEqual(response.status_code, 404)

    def test_duplicate_other_project_403(self):
        plan = self._plan(project=self.other_project)
        response = self.client.post(self._duplicate_url(plan))
        self.assertEqual(response.status_code, 403)


class PlanStageApiTest(PlanApiBase):
    """A-7/A-8：阶段追加（默认值/顺延/项目校验）与编辑、删除重排。"""

    def test_add_stage_defaults(self):
        plan = self._plan('编排计划')
        suite = self._suite('登录冒烟集')
        response = self.client.post(self._stages_url(plan), {'suite_id': suite.id},
                                    format='json')
        self.assertEqual(response.status_code, 201)
        data = response.data['data']
        self.assertEqual(data['plan'], plan.id)
        self.assertEqual(data['stage_no'], 1)
        self.assertEqual(data['name'], '登录冒烟集')
        self.assertEqual(data['suite'], suite.id)
        self.assertEqual(data['gate_rule'], 'strict')
        self.assertEqual(data['gate_rule_display'], '严格阻断')

    def test_add_stage_custom_name_and_gate(self):
        plan = self._plan()
        suite = self._suite()
        response = self.client.post(self._stages_url(plan), {
            'suite_id': suite.id, 'name': '预发验证', 'gate_rule': 'manual',
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['data']['name'], '预发验证')
        self.assertEqual(response.data['data']['gate_rule'], 'manual')
        self.assertEqual(response.data['data']['gate_rule_display'], '人工确认')

    def test_add_stage_no_follows_max(self):
        plan = self._plan()
        suite = self._suite()
        self._stage(plan, suite, 1, '阶段一')
        self._stage(plan, suite, 2, '阶段二')
        response = self.client.post(self._stages_url(plan), {'suite_id': suite.id},
                                    format='json')
        self.assertEqual(response.data['data']['stage_no'], 3)

    def test_add_same_suite_twice_allowed(self):
        plan = self._plan()
        suite = self._suite()
        first = self.client.post(self._stages_url(plan), {'suite_id': suite.id}, format='json')
        second = self.client.post(self._stages_url(plan), {'suite_id': suite.id}, format='json')
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 201)
        self.assertEqual(second.data['data']['stage_no'], 2)

    def test_add_stage_invalid_gate(self):
        plan = self._plan()
        suite = self._suite()
        response = self.client.post(self._stages_url(plan),
                                    {'suite_id': suite.id, 'gate_rule': 'loose'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '门禁规则不合法')
        self.assertFalse(PlanStage.objects.filter(plan=plan).exists())

    def test_add_stage_missing_suite(self):
        plan = self._plan()
        response = self.client.post(self._stages_url(plan), {}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '请选择测试集')

    def test_add_stage_cross_project_suite(self):
        plan = self._plan()
        foreign = self._suite('外部集', project=self.other_project)
        response = self.client.post(self._stages_url(plan), {'suite_id': foreign.id},
                                    format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '测试集不存在或不属于本项目')

    def test_add_stage_on_active_plan_conflict(self):
        plan = self._plan('进行中计划', status='active')
        suite = self._suite()
        response = self.client.post(self._stages_url(plan), {'suite_id': suite.id},
                                    format='json')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['message'], '进行中/已归档计划不可编辑，请复制为新草稿')
        self.assertFalse(PlanStage.objects.filter(plan=plan).exists())

    def test_stage_write_other_project_403(self):
        plan = self._plan(project=self.other_project)
        suite = self._suite(project=self.other_project)
        response = self.client.post(self._stages_url(plan), {'suite_id': suite.id},
                                    format='json')
        self.assertEqual(response.status_code, 403)

    def test_patch_stage_updates_fields(self):
        plan = self._plan()
        suite = self._suite('原集')
        target = self._suite('新集')
        stage = self._stage(plan, suite, 1, '原阶段', 'strict')
        response = self.client.patch(self._stage_url(plan, stage), {
            'name': '新阶段', 'gate_rule': 'auto', 'suite_id': target.id,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['name'], '新阶段')
        self.assertEqual(data['gate_rule'], 'auto')
        self.assertEqual(data['gate_rule_display'], '自动放行')
        self.assertEqual(data['suite'], target.id)
        self.assertEqual(data['suite_name'], '新集')
        stage.refresh_from_db()
        self.assertEqual(stage.suite_id, target.id)

    def test_patch_stage_invalid_gate(self):
        plan = self._plan()
        suite = self._suite()
        stage = self._stage(plan, suite)
        response = self.client.patch(self._stage_url(plan, stage), {'gate_rule': 'x'},
                                     format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '门禁规则不合法')

    def test_patch_stage_cross_project_suite(self):
        plan = self._plan()
        stage = self._stage(plan, self._suite())
        foreign = self._suite('外部集', project=self.other_project)
        response = self.client.patch(self._stage_url(plan, stage), {'suite_id': foreign.id},
                                     format='json')
        self.assertEqual(response.status_code, 400)
        stage.refresh_from_db()
        self.assertEqual(stage.suite.project_id, self.project.id)

    def test_stage_of_other_plan_404(self):
        plan = self._plan('本计划')
        other_plan = self._plan('另一计划')
        stage = self._stage(other_plan, self._suite(), 1, '外阶段')
        response = self.client.patch(self._stage_url(plan, stage), {'name': '越权'},
                                     format='json')
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data['message'], '阶段不存在')
        response = self.client.delete(self._stage_url(plan, stage))
        self.assertEqual(response.status_code, 404)

    def test_patch_stage_on_active_plan_conflict(self):
        plan = self._plan('进行中计划', status='active')
        stage = self._stage(plan, self._suite(), 1, '阶段一')
        response = self.client.patch(self._stage_url(plan, stage), {'name': '改名'},
                                     format='json')
        self.assertEqual(response.status_code, 409)

    def test_delete_stage_renumbers_remaining(self):
        plan = self._plan()
        suite = self._suite()
        first = self._stage(plan, suite, 1, '阶段一')
        self._stage(plan, suite, 2, '阶段二')
        self._stage(plan, suite, 3, '阶段三')
        response = self.client.delete(self._stage_url(plan, first))
        self.assertEqual(response.status_code, 200)
        rows = list(plan.stages.order_by('stage_no').values_list('stage_no', 'name'))
        self.assertEqual(rows, [(1, '阶段二'), (2, '阶段三')])
        # 重排后追加：仍按 max+1 顺延
        added = self.client.post(self._stages_url(plan), {'suite_id': suite.id},
                                 format='json')
        self.assertEqual(added.data['data']['stage_no'], 3)

    def test_delete_stage_on_archived_plan_conflict(self):
        plan = self._plan('已归档', status='archived')
        stage = self._stage(plan, self._suite(), 1, '阶段一')
        response = self.client.delete(self._stage_url(plan, stage))
        self.assertEqual(response.status_code, 409)
        self.assertTrue(PlanStage.objects.filter(id=stage.id).exists())


class PlanStageReorderApiTest(PlanApiBase):
    """A-9：拖拽排序（集合必须完全一致；两阶段写序避开唯一约束）。"""

    def _three_stages(self):
        plan = self._plan('排序计划')
        suite = self._suite()
        stages = [self._stage(plan, suite, index, f'阶段{index}')
                  for index in (1, 2, 3)]
        return plan, stages

    def test_reorder_success(self):
        plan, stages = self._three_stages()
        target = [stages[2].id, stages[0].id, stages[1].id]
        response = self.client.post(self._reorder_url(plan), {'stage_ids': target},
                                    format='json')
        self.assertEqual(response.status_code, 200)
        data = response.data['data']['stages']
        self.assertEqual([row['id'] for row in data], target)
        self.assertEqual([row['stage_no'] for row in data], [1, 2, 3])
        self.assertEqual([row['name'] for row in data], ['阶段3', '阶段1', '阶段2'])
        rows = list(plan.stages.order_by('stage_no').values_list('id', flat=True))
        self.assertEqual(rows, target)

    def test_reorder_missing_stage_id_conflict(self):
        plan, stages = self._three_stages()
        response = self.client.post(
            self._reorder_url(plan),
            {'stage_ids': [stages[0].id, stages[1].id]}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '阶段列表已变化，请刷新后重试')
        rows = list(plan.stages.order_by('stage_no').values_list('id', flat=True))
        self.assertEqual(rows, [stage.id for stage in stages])

    def test_reorder_unknown_stage_id_conflict(self):
        plan, stages = self._three_stages()
        other = self._stage(self._plan('另一计划'), self._suite('另一集'), 1, '外阶段')
        response = self.client.post(
            self._reorder_url(plan),
            {'stage_ids': [stages[0].id, stages[1].id, other.id]}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '阶段列表已变化，请刷新后重试')

    def test_reorder_duplicate_ids_conflict(self):
        plan, stages = self._three_stages()
        response = self.client.post(
            self._reorder_url(plan),
            {'stage_ids': [stages[0].id, stages[0].id, stages[1].id]}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '阶段列表已变化，请刷新后重试')

    def test_reorder_invalid_param(self):
        plan, _ = self._three_stages()
        response = self.client.post(self._reorder_url(plan), {}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '参数错误')

    def test_reorder_active_plan_conflict(self):
        plan = self._plan('进行中计划', status='active')
        suite = self._suite()
        stage = self._stage(plan, suite, 1, '阶段一')
        response = self.client.post(self._reorder_url(plan), {'stage_ids': [stage.id]},
                                    format='json')
        self.assertEqual(response.status_code, 409)


class PlanRunListApiTest(PlanApiBase):
    """A-10：运行历史只读分页（最新轮次在前）。"""

    def test_runs_paginated_desc(self):
        plan = self._plan()
        for run_no in (1, 2, 3):
            self._run(plan, run_no=run_no,
                      status='passed' if run_no < 3 else 'failed',
                      started_at=timezone.now())
        response = self.client.get(self._runs_url(plan), {'page_size': 2})
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['total'], 3)
        self.assertEqual([row['run_no'] for row in data['results']], [3, 2])
        self.assertEqual(data['results'][0]['status_display'], '未通过')
        self.assertEqual(data['results'][0]['trigger_by_name'], self.user.username)
        page2 = self.client.get(self._runs_url(plan), {'page': 2, 'page_size': 2})
        self.assertEqual([row['run_no'] for row in page2.data['data']['results']], [1])

    def test_runs_empty(self):
        plan = self._plan()
        response = self.client.get(self._runs_url(plan))
        self.assertEqual(response.data['data'], {'results': [], 'total': 0})

    def test_runs_missing_plan_404(self):
        response = self.client.get('/api/v1/ui/plans/999999/runs/')
        self.assertEqual(response.status_code, 404)

    def test_runs_other_project_403(self):
        plan = self._plan(project=self.other_project)
        response = self.client.get(self._runs_url(plan))
        self.assertEqual(response.status_code, 403)


class PlanSuiteDeleteGuardTest(PlanApiBase):
    """US-SUITE-03 BR-4：suite_guard 真实查询——draft/active 阻断，archived 放行。"""

    def test_draft_plan_blocks_suite_delete(self):
        suite = self._suite('被引用集')
        plan = self._plan('引用计划', status='draft')
        self._stage(plan, suite, 1, '阶段一')
        self.assertEqual(find_blocking_plans(suite.id), [
            {'plan_id': plan.id, 'plan_name': plan.name, 'status': 'draft'},
        ])
        response = self.client.delete(f'/api/v1/ui/suites/{suite.id}/')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['data']['blocking_plans'][0]['plan_id'], plan.id)
        self.assertEqual(response.data['data']['blocking_plans'][0]['status'], 'draft')
        self.assertTrue(TestSuite.objects.filter(id=suite.id).exists())

    def test_active_plan_blocks_suite_delete(self):
        suite = self._suite('被引用集')
        plan = self._plan('引用计划', status='active')
        self._stage(plan, suite, 1, '阶段一')
        self.assertEqual([row['status'] for row in find_blocking_plans(suite.id)], ['active'])
        response = self.client.delete(f'/api/v1/ui/suites/{suite.id}/')
        self.assertEqual(response.status_code, 409)
        self.assertTrue(TestSuite.objects.filter(id=suite.id).exists())

    def test_archived_plan_allows_suite_delete(self):
        suite = self._suite('被归档集')
        plan = self._plan('已归档计划', status='archived')
        stage = self._stage(plan, suite, 1, '阶段一')
        self.assertEqual(find_blocking_plans(suite.id), [])
        response = self.client.delete(f'/api/v1/ui/suites/{suite.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(TestSuite.objects.filter(id=suite.id).exists())
        stage.refresh_from_db()
        self.assertIsNone(stage.suite_id)
        plan.refresh_from_db()
        self.assertEqual(plan.status, 'archived')
