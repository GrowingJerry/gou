"""候选定位历史成功统计测试（US-REPAIR-04）。

覆盖：weight 公式（冷启动<3 样本/全成功 1.3/全失败+连续降权 0.35/人工强正/clamp）；
record_signal（归一化同键累计/惰性衰减/连续失败清零/项目隔离/未知 kind）；
自愈回写 → success+1（含统计异常静默不阻断）；一键改库 → manual+1（含幂等路径）；
report_result 聚合（成功行/fallback 行/定位 Timeout 与 strict mode 失败行/断言失败
不计/截断候选跳过/label 无 '=' 跳过/无对应元素跳过/坏行跳过/is_temp 跳过/缺文件不炸）；
唯一命中兜底 ``_unique_element``（M3 定位唯一约束下项目内不再有重复定位，
多命中/缺 method 只作纯函数防御）；get_client_element 透出 weight/locator_stats；
report_heal_candidates_list 按相似度×权重 降序重排 + stats 内联 + 冷启动序不变。
"""
import hashlib
import json
import shutil
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import ApiToken, Project
from apps.ui_auto.models import (
    Element, ElementCandidateStat, ElementChangeLog, HealCandidate,
    TestCase as UiTestCase, TestReport,
)
from apps.ui_auto.services.candidate_stats import (
    _unique_element, norm_value, record_signal, weight_of)


def _make_token(project, raw='tok-repair04'):
    ApiToken.objects.create(
        token_hash=hashlib.sha256(raw.encode()).hexdigest(), project=project,
        subsystem='ui', is_active=True,
        expired_at=timezone.now() + timezone.timedelta(days=90))


def _stat(**kw):
    """未落库的统计实例（weight_of 纯函数测试用）。"""
    defaults = dict(success_count=0, fail_count=0, manual_count=0, consecutive_fails=0)
    defaults.update(kw)
    return ElementCandidateStat(**defaults)


class WeightFormulaTest(TestCase):
    """weight_of 纯函数：冷启动/rate 映射/clamp/连续失败降权。"""

    def test_samples_lt_3_cold_start_1(self):
        self.assertEqual(weight_of(_stat()), 1.0)
        self.assertEqual(weight_of(_stat(success_count=1, fail_count=1)), 1.0)
        self.assertEqual(weight_of(_stat(success_count=2)), 1.0)
        # manual 不计入 samples：samples=2 仍冷启动
        self.assertEqual(weight_of(_stat(success_count=1, fail_count=1, manual_count=5)), 1.0)

    def test_all_success_weight_1_3(self):
        self.assertEqual(weight_of(_stat(success_count=5)), 1.3)
        self.assertEqual(weight_of(_stat(success_count=3)), 1.3)

    def test_all_fail_with_consecutive_penalty_0_35(self):
        # rate=0 → 0.7；连续失败 >=3 再减半 → 0.35
        self.assertEqual(weight_of(_stat(fail_count=5, consecutive_fails=5)), 0.35)
        self.assertEqual(weight_of(_stat(fail_count=3, consecutive_fails=3)), 0.35)

    def test_all_fail_without_consecutive_penalty_0_7(self):
        self.assertEqual(weight_of(_stat(fail_count=3, consecutive_fails=2)), 0.7)

    def test_manual_strong_positive(self):
        # 无人工：rate=1/3 → w=0.9；人工×2 计入分子分母：rate=5/7 → w≈1.1286
        self.assertEqual(weight_of(_stat(success_count=1, fail_count=2)), 0.9)
        w = weight_of(_stat(success_count=1, fail_count=2, manual_count=2))
        self.assertEqual(w, 1.1286)
        self.assertGreater(w, 0.9)

    def test_consecutive_fails_trigger_and_clear(self):
        penalized = weight_of(_stat(success_count=3, consecutive_fails=3))
        self.assertEqual(penalized, 0.65)  # 1.3 * 0.5
        self.assertEqual(weight_of(_stat(success_count=3, consecutive_fails=0)), 1.3)


class RecordSignalTest(TestCase):
    """record_signal：归一化/惰性衰减/连续失败清零/项目隔离。"""

    def setUp(self):
        self.user = User.objects.create_user(username='u', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.element = Element.objects.create(
            project=self.project, name='按钮', method='xpath', value='//old')

    def test_norm_value_collapses_whitespace_same_key(self):
        self.assertEqual(norm_value('a  b\n c'), 'a b c')
        self.assertEqual(norm_value(None), '')
        record_signal(self.element, 'xpath', 'a  b\n c', 'success')
        record_signal(self.element, 'xpath', 'a b c', 'success')
        self.assertEqual(ElementCandidateStat.objects.count(), 1)
        stat = ElementCandidateStat.objects.get()
        self.assertEqual(stat.value, 'a b c')
        self.assertEqual(stat.success_count, 2)

    def test_lazy_decay_after_14_days(self):
        stat = ElementCandidateStat.objects.create(
            element=self.element, method='xpath', value='//old',
            success_count=4, fail_count=2, consecutive_fails=3,
            last_signal_at=timezone.now() - timezone.timedelta(days=15))
        record_signal(self.element, 'xpath', '//old', 'fail')
        stat.refresh_from_db()
        self.assertEqual(stat.success_count, 2)   # 4 // 2
        self.assertEqual(stat.fail_count, 2)      # 2 // 2 + 1
        self.assertEqual(stat.consecutive_fails, 2)  # 3 // 2 + 1

    def test_no_decay_within_14_days(self):
        stat = ElementCandidateStat.objects.create(
            element=self.element, method='xpath', value='//old',
            success_count=4, fail_count=2,
            last_signal_at=timezone.now() - timezone.timedelta(days=13))
        record_signal(self.element, 'xpath', '//old', 'success')
        stat.refresh_from_db()
        self.assertEqual(stat.success_count, 5)
        self.assertEqual(stat.fail_count, 2)

    def test_consecutive_fails_reset_on_success_and_manual(self):
        for _ in range(3):
            record_signal(self.element, 'xpath', '//old', 'fail')
        stat = ElementCandidateStat.objects.get()
        self.assertEqual(stat.consecutive_fails, 3)
        self.assertIsNone(stat.last_success_at)

        record_signal(self.element, 'xpath', '//old', 'success')
        stat.refresh_from_db()
        self.assertEqual(stat.consecutive_fails, 0)
        self.assertIsNotNone(stat.last_success_at)

        record_signal(self.element, 'xpath', '//old', 'fail')
        record_signal(self.element, 'xpath', '//old', 'fail')
        record_signal(self.element, 'xpath', '//old', 'manual')
        stat.refresh_from_db()
        self.assertEqual(stat.consecutive_fails, 0)
        self.assertEqual(stat.manual_count, 1)

    def test_project_isolation(self):
        other_project = Project.objects.create(name='P2', owner=self.user)
        other_element = Element.objects.create(
            project=other_project, name='按钮', method='xpath', value='//old')
        record_signal(self.element, 'xpath', '//old', 'success')
        self.assertEqual(self.element.candidate_stats.count(), 1)
        self.assertEqual(other_element.candidate_stats.count(), 0)

    def test_unknown_kind_raises(self):
        with self.assertRaises(ValueError):
            record_signal(self.element, 'xpath', '//old', 'bogus')


class SelfHealSignalAPITest(TestCase):
    """自愈回写 → success+1（POST /api/v1/ui/client/elements/{id}/self-heal/）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='u', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.element = Element.objects.create(
            project=self.project, name='Login Button', method='xpath',
            value='//button[@id="login"]', created_by=self.user)
        _make_token(self.project)
        self.client = APIClient()
        self.client.defaults['HTTP_X_CLIENT_TOKEN'] = 'tok-repair04'
        self.url = f'/api/v1/ui/client/elements/{self.element.id}/self-heal/'

    def test_self_heal_records_success_signal(self):
        run = TestReport.objects.create(
            project=self.project, case=UiTestCase.objects.create(
                project=self.project, name='C'), host='https://e.com', status='running')
        response = self.client.post(
            self.url, {'method': 'css selector', 'value': '#login', 'confidence': 0.9,
                       'run_id': run.id},
            format='json')
        self.assertEqual(response.status_code, 200)
        stat = ElementCandidateStat.objects.get(element=self.element)
        self.assertEqual((stat.method, stat.value), ('css selector', '#login'))
        self.assertEqual(stat.success_count, 1)
        self.assertEqual(stat.consecutive_fails, 0)
        self.assertIsNotNone(stat.last_success_at)
        self.assertIsNotNone(stat.last_signal_at)

    def test_self_heal_without_run_id_not_counted(self):
        """审核问题2：无 run_id（录制 debug 直跑等非执行通道）不计统计"""
        response = self.client.post(
            self.url, {'method': 'css selector', 'value': '#login'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ElementCandidateStat.objects.count(), 0)

    def test_self_heal_temp_case_run_not_counted(self):
        """审核问题2：试跑临时用例（is_temp）的回写不计统计"""
        temp_case = UiTestCase.objects.create(project=self.project, name='T', is_temp=True)
        run = TestReport.objects.create(
            project=self.project, case=temp_case, host='https://e.com', status='running')
        response = self.client.post(
            self.url, {'method': 'css selector', 'value': '#login', 'run_id': run.id},
            format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ElementCandidateStat.objects.count(), 0)

    def test_self_heal_signal_failure_silent(self):
        """统计记录异常不影响回写主流程"""
        with mock.patch('apps.ui_auto.services.element_channel.record_signal',
                        side_effect=RuntimeError('boom')):
            response = self.client.post(
                self.url, {'method': 'css selector', 'value': '#login'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.element.refresh_from_db()
        self.assertEqual(self.element.value, '#login')
        self.assertEqual(ElementCandidateStat.objects.count(), 0)


class ApplyHealCandidateSignalAPITest(TestCase):
    """报告页一键改库 → manual+1（POST /api/v1/ui/elements/{id}/apply-heal-candidate/）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='u', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.element = Element.objects.create(
            project=self.project, name='登录按钮', method='xpath', value='//old',
            created_by=self.user)
        self.report = TestReport.objects.create(project=self.project, host='https://e.com')
        self.heal = HealCandidate.objects.create(
            run=self.report, element=self.element, old_method='xpath', old_value='//old',
            candidates=[{'method': 'css selector', 'value': '#new', 'similarity': 0.9}],
            confidence=0.9)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f'/api/v1/ui/elements/{self.element.id}/apply-heal-candidate/'

    def test_apply_records_manual_signal(self):
        response = self.client.post(self.url, {
            'new_method': 'css selector', 'new_value': '#new',
            'confidence': 0.9, 'run_id': self.report.id,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        stat = ElementCandidateStat.objects.get(element=self.element)
        self.assertEqual((stat.method, stat.value), ('css selector', '#new'))
        self.assertEqual(stat.manual_count, 1)
        self.assertEqual(stat.consecutive_fails, 0)

    def test_apply_idempotent_same_locator_records_manual(self):
        """幂等「已更新为相同定位」路径：首次新采纳记 manual"""
        response = self.client.post(self.url, {
            'new_method': 'xpath', 'new_value': '//old',
            'confidence': 0.9, 'run_id': self.report.id,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('已更新为相同定位', response.data['message'])
        stat = ElementCandidateStat.objects.get(element=self.element)
        self.assertEqual((stat.method, stat.value), ('xpath', '//old'))
        self.assertEqual(stat.manual_count, 1)

    def test_apply_same_locator_repeat_not_double_counted(self):
        """审核问题6：幂等同值重复点不重复加分（留痕已采纳后守卫生效）"""
        payload = {'new_method': 'xpath', 'new_value': '//old',
                   'confidence': 0.9, 'run_id': self.report.id}
        for _ in range(2):
            response = self.client.post(self.url, payload, format='json')
            self.assertEqual(response.status_code, 200)
        stat = ElementCandidateStat.objects.get(element=self.element)
        self.assertEqual(stat.manual_count, 1)  # 第二次（留痕已 applied）不再计


class ReportResultAggregateAPITest(TestCase):
    """report_result 终态聚合 steps.jsonl（POST /api/v1/ui/client/runs/{id}/result/）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='u', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='C')
        self.elem_main = Element.objects.create(
            project=self.project, name='主定位元素', method='xpath',
            value='//button[@id="login"]')
        self.elem_fb = Element.objects.create(
            project=self.project, name='fallback主定位', method='xpath',
            value='//input[@name="q"]')
        self.elem_cand = Element.objects.create(
            project=self.project, name='候选元素', method='css selector', value='#q')
        self.elem_timeout = Element.objects.create(
            project=self.project, name='超时元素', method='xpath', value='//a[1]')
        self.elem_strict = Element.objects.create(
            project=self.project, name='严格模式元素', method='css selector', value='.strict')
        self.elem_assert = Element.objects.create(
            project=self.project, name='断言元素', method='xpath', value='//assert')
        # US-ELEM-01：M3 定位唯一约束（project+method+value）下项目内不再有重复定位，
        # 原「同定位两行」夹具已无法落库；多命中兜底改由 _UniqueElementGuardTest 覆盖
        self.report = TestReport.objects.create(
            project=self.project, case=self.case, host='https://e.com', status='running')
        _make_token(self.project)
        self.client = APIClient()
        self.client.defaults['HTTP_X_CLIENT_TOKEN'] = 'tok-repair04'
        self.url = f'/api/v1/ui/client/runs/{self.report.id}/result/'
        self.run_dir = (Path(settings.BASE_DIR) / 'client_runtime' / 'reports'
                        / f'run_{self.report.id}')
        # 防呆：真实位置已存在同名目录时硬失败（避免误写/误删历史数据）
        self.assertFalse(self.run_dir.exists(), f'{self.run_dir} 已存在，先人工清理')

    def tearDown(self):
        shutil.rmtree(self.run_dir, ignore_errors=True)

    def _write_steps(self, records):
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / 'steps.jsonl').write_text(
            ''.join((r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)) + '\n'
                    for r in records),
            encoding='utf-8')

    def test_aggregate_success_fallback_timeout_assert_lines(self):
        self._write_steps([
            # 主定位成功行 → success+1
            {'seq': 1, 'action': 'click',
             'target': 'xpath=//button[@id="login"]', 'result': '成功', 'ok': True},
            # fallback 生效行（新格式带 value）→ 主定位 fail+1 + 候选 success+1
            {'seq': 2, 'action': 'click',
             'target': 'xpath=//input[@name="q"]',
             'result': '成功（fallback 生效：候选#1 css selector=#q）', 'ok': True},
            # 定位 Timeout 失败行 → fail+1
            {'seq': 3, 'action': 'click', 'target': 'xpath=//a[1]',
             'result': '失败: Timeout 30000ms exceeded.\nwaiting for locator("xpath=//a[1]")',
             'ok': False},
            # strict mode 失败行 → fail+1
            {'seq': 4, 'action': 'click', 'target': 'css selector=.strict',
             'result': '失败: strict mode violation: locator(".strict") resolved to 2 elements',
             'ok': False},
            # 断言失败行 → 不计
            {'seq': 5, 'action': 'assert_text', 'target': 'xpath=//assert',
             'result': '失败: 期望包含「x」，实际「y」', 'ok': False},
            # label 无 '=' → 跳过
            {'seq': 6, 'action': 'open', 'target': 'https://e.com', 'result': '成功',
             'ok': True},
            # 定位无对应元素 → 跳过
            {'seq': 7, 'action': 'click', 'target': 'id=dup', 'result': '成功', 'ok': True},
            'not a json',  # 坏行跳过
        ])
        response = self.client.post(
            self.url, {'total': 7, 'passed': 4, 'failed': 3}, format='json')
        self.assertEqual(response.status_code, 200)

        stat = ElementCandidateStat.objects.get(element=self.elem_main)
        self.assertEqual((stat.success_count, stat.fail_count), (1, 0))

        # 问题5：主定位 fail 与命中候选 success 都挂被救元素键（消费端按被救元素
        # locators 查权重）；候选同串另有主定位元素（elem_cand）不被计
        stat = ElementCandidateStat.objects.get(
            element=self.elem_fb, method='xpath', value='//input[@name="q"]')
        self.assertEqual((stat.success_count, stat.fail_count), (0, 1))
        self.assertEqual(stat.consecutive_fails, 1)
        stat = ElementCandidateStat.objects.get(
            element=self.elem_fb, method='css selector', value='#q')
        self.assertEqual((stat.success_count, stat.fail_count), (1, 0))
        self.assertEqual(self.elem_cand.candidate_stats.count(), 0)

        stat = ElementCandidateStat.objects.get(element=self.elem_timeout)
        self.assertEqual(stat.fail_count, 1)
        stat = ElementCandidateStat.objects.get(element=self.elem_strict)
        self.assertEqual(stat.fail_count, 1)

        # 断言失败/无 '='/定位无对应元素均不产生统计
        self.assertEqual(self.elem_assert.candidate_stats.count(), 0)
        self.assertEqual(ElementCandidateStat.objects.filter(method='id').count(), 0)
        self.assertEqual(ElementCandidateStat.objects.count(), 5)

    def test_aggregate_fallback_truncated_value_skips_candidate(self):
        """候选 value 被截断（末尾 …）→ 主定位 fail 照记，候选记录跳过"""
        self._write_steps([
            {'seq': 1, 'action': 'click', 'target': 'xpath=//input[@name="q"]',
             'result': '成功（fallback 生效：候选#2 xpath=//div[@class="aaaaaaaaaaaaaaaaaaaa…）',
             'ok': True},
        ])
        response = self.client.post(
            self.url, {'total': 1, 'passed': 1, 'failed': 0}, format='json')
        self.assertEqual(response.status_code, 200)
        stat = ElementCandidateStat.objects.get(element=self.elem_fb)
        self.assertEqual(stat.fail_count, 1)
        self.assertEqual(ElementCandidateStat.objects.count(), 1)  # 仅主定位 fail

    def test_aggregate_temp_case_skipped(self):
        """试跑临时用例（is_temp）不计统计"""
        self.case.is_temp = True
        self.case.save(update_fields=['is_temp'])
        self._write_steps([
            {'seq': 1, 'action': 'click',
             'target': 'xpath=//button[@id="login"]', 'result': '成功', 'ok': True},
        ])
        response = self.client.post(
            self.url, {'total': 1, 'passed': 1, 'failed': 0}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ElementCandidateStat.objects.count(), 0)

    def test_aggregate_missing_file_no_crash(self):
        """steps.jsonl 不存在 → 回传正常，无统计"""
        response = self.client.post(
            self.url, {'total': 1, 'passed': 1, 'failed': 0}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ElementCandidateStat.objects.count(), 0)

    def test_aggregate_old_client_fallback_annotation(self):
        """审核问题1：旧客户端标注（候选#N method，无 =value）只记主定位 fail，
        不得落到普通成功行误判主定位 success（错向信号），候选不计"""
        self._write_steps([
            {'seq': 1, 'action': 'click', 'target': 'xpath=//input[@name="q"]',
             'result': '成功（fallback 生效：候选#1 css selector）', 'ok': True},
        ])
        response = self.client.post(
            self.url, {'total': 1, 'passed': 1, 'failed': 0}, format='json')
        self.assertEqual(response.status_code, 200)
        stat = ElementCandidateStat.objects.get(
            element=self.elem_fb, method='xpath', value='//input[@name="q"]')
        self.assertEqual((stat.success_count, stat.fail_count), (0, 1))
        self.assertEqual(ElementCandidateStat.objects.count(), 1)

    def test_aggregate_skips_self_healed_writeback_lines(self):
        """审核问题4：本 run 自愈回写过的定位，其重试成功行聚合侧跳过（防双计数）"""
        ElementChangeLog.objects.create(
            element=self.elem_main, old_method='xpath', old_value='//old-btn',
            new_method='xpath', new_value='//button[@id="login"]',
            confidence=0.9, run_id=self.report.id, source='auto')
        self._write_steps([
            # 该定位本 run 已回写（信号已由 self-heal 通道计）→ 聚合跳过
            {'seq': 1, 'action': 'click',
             'target': 'xpath=//button[@id="login"]', 'result': '成功', 'ok': True},
            # 同 run 其它未回写定位照常计
            {'seq': 2, 'action': 'click', 'target': 'xpath=//a[1]',
             'result': '成功', 'ok': True},
        ])
        response = self.client.post(
            self.url, {'total': 2, 'passed': 2, 'failed': 0}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.elem_main.candidate_stats.count(), 0)  # 跳过
        stat = ElementCandidateStat.objects.get(element=self.elem_timeout)
        self.assertEqual(stat.success_count, 1)

    def test_aggregate_idempotent_on_repeat_callback(self):
        """审核问题6：report_result 重复回传不全量重计（stats_aggregated_at 幂等标记）"""
        self._write_steps([
            {'seq': 1, 'action': 'click',
             'target': 'xpath=//button[@id="login"]', 'result': '成功', 'ok': True},
        ])
        for _ in range(2):
            response = self.client.post(
                self.url, {'total': 1, 'passed': 1, 'failed': 0}, format='json')
            self.assertEqual(response.status_code, 200)
        stat = ElementCandidateStat.objects.get(element=self.elem_main)
        self.assertEqual(stat.success_count, 1)  # 第二次回传未重复计数
        self.report.refresh_from_db()
        self.assertIsNotNone(self.report.stats_aggregated_at)


class UniqueElementGuardTest(TestCase):
    """唯一命中兜底：M3 定位唯一约束下项目内不再有重复定位，多命中只作防御性跳过。"""

    def test_only_single_hit_returns_element(self):
        first, second = object(), object()
        self.assertIs(_unique_element({('id', 'dup'): [first]}, 'id', 'dup'), first)
        self.assertIsNone(_unique_element({('id', 'dup'): [first, second]}, 'id', 'dup'))
        self.assertIsNone(_unique_element({}, 'id', 'dup'))
        self.assertIsNone(_unique_element({('', 'dup'): [first]}, '', 'dup'))


class GetClientElementStatsAPITest(TestCase):
    """客户端拉取元素（GET /api/v1/ui/client/elements/{id}/）透出 weight/locator_stats。"""

    def setUp(self):
        self.user = User.objects.create_user(username='u', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.element = Element.objects.create(
            project=self.project, name='登录按钮', method='xpath', value='//old',
            locators=[{'method': 'css selector', 'value': '#a'},
                      {'method': 'xpath', 'value': '//b'}])
        _make_token(self.project)
        self.client = APIClient()
        self.client.defaults['HTTP_X_CLIENT_TOKEN'] = 'tok-repair04'

    def test_locators_weight_and_locator_stats(self):
        for _ in range(3):  # samples=3 全成功 → weight 1.3
            record_signal(self.element, 'css selector', '#a', 'success')
        response = self.client.get(f'/api/v1/ui/client/elements/{self.element.id}/')
        self.assertEqual(response.status_code, 200)
        data = response.data['data']

        locators = data['locators']
        self.assertEqual(locators[0]['weight'], 1.3)
        self.assertEqual(locators[0]['method'], 'css selector')
        self.assertEqual(locators[1]['weight'], 1.0)  # 无记录冷启动

        stats = data['locator_stats']
        self.assertIn('css selector|#a', stats)
        payload = stats['css selector|#a']
        self.assertEqual(
            (payload['success'], payload['fail'], payload['manual'], payload['samples']),
            (3, 0, 0, 3))
        self.assertEqual(payload['rate'], 1.0)
        self.assertEqual(payload['weight'], 1.3)

        # 既有字段不变（旧客户端兼容）
        self.assertEqual(data['method'], 'xpath')
        self.assertEqual(data['value'], '//old')

    def test_no_stats_all_weight_1(self):
        response = self.client.get(f'/api/v1/ui/client/elements/{self.element.id}/')
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual([loc['weight'] for loc in data['locators']], [1.0, 1.0])
        self.assertEqual(data['locator_stats'], {})


class HealCandidatesWeightedListAPITest(TestCase):
    """报告留痕列表候选按 相似度×权重 降序（GET /api/v1/ui/reports/{id}/heal-candidates/）。"""

    CANDIDATES = [
        {'method': 'css selector', 'value': '#new', 'similarity': 0.9},
        {'method': 'xpath', 'value': '//b', 'similarity': 0.8},
        {'method': 'text', 'value': '登录', 'similarity': 0.7},
    ]

    def setUp(self):
        self.user = User.objects.create_user(username='u', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.element = Element.objects.create(
            project=self.project, name='登录按钮', method='xpath', value='//old')
        self.report = TestReport.objects.create(project=self.project, host='https://e.com')
        self.heal = HealCandidate.objects.create(
            run=self.report, element=self.element, old_method='xpath', old_value='//old',
            candidates=self.CANDIDATES, confidence=0.9)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f'/api/v1/ui/reports/{self.report.id}/heal-candidates/'

    def test_weighted_reorder_with_inline_stats(self):
        """xpath=//b 全成功 3 样本 → weight 1.3，0.8×1.3=1.04 > 0.9 → 升首位"""
        for _ in range(3):
            record_signal(self.element, 'xpath', '//b', 'success')
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        candidates = response.data['data']['results'][0]['candidates']

        self.assertEqual([c['value'] for c in candidates], ['//b', '#new', '登录'])
        boosted = candidates[0]
        self.assertEqual(boosted['stats']['weight'], 1.3)
        self.assertEqual(boosted['stats']['success'], 3)
        self.assertIsNone(candidates[1]['stats'])
        self.assertIsNone(candidates[2]['stats'])
        # 库中候选原序不变（重排仅作用于响应，不落库）
        self.heal.refresh_from_db()
        self.assertEqual(self.heal.candidates, self.CANDIDATES)

    def test_cold_start_order_unchanged(self):
        """无统计记录：稳定排序权重全 1.0 → 原相似度序不变，stats=None"""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        candidates = response.data['data']['results'][0]['candidates']
        self.assertEqual(candidates, [dict(c, stats=None) for c in self.CANDIDATES])
