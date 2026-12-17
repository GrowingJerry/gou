"""元素修复后端（US-SUITE-03 B）：影响面 / 候选双路 / 实时候选 / 截图对 / 一键改库。

覆盖：
- build_impact：用例分组与步骤 seq 排序、临时用例/未绑定会话过滤、脚本引用只取脚本命中；
- build_candidates：trace 排序（相似度×权重）、live mock（成功/UrlNotAllowed/超时降级）、
  无 url 不触发采集；
- live_candidates：URL 同源白名单（javascript:/file:/异源/异 scheme）、候选定位构造优先级
  与文本转义截断、成功采集 + 浏览器关闭、超时降级、无 tag_html 不起浏览器；
- screenshots_for_element：无图 None、new 取最近留痕、old 取最近成功报告命中步骤、
  超过 2MB 降级；
- apply_locator：改库四件套（主定位/序号/locators 降级/版本自增）+ 审计、同值幂等、
  版本冲突 LocatorConflict、显式 locators、无 expected_version 跳过版本校验；
- 三个端点：200 主路径、404、403、400（缺字段/非白名单地址）、409 冲突快照，
  以及 apply_heal_candidate 自增 locators_version。
"""
import base64
import json
import shutil
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import User
from django.db import IntegrityError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import (
    Element, ElementCandidateStat, ElementChangeLog, HealCandidate, RecordSession,
    RecordStep, TestCase as UiTestCase, TestReport,
)
from apps.ui_auto.services import live_candidates
from apps.ui_auto.services.element_repair import (
    LocatorConflict, LocatorDuplicateConflict, apply_locator, build_candidates, build_impact,
    screenshots_for_element,
)


def _new_element(project, user, name='登录按钮', method='xpath',
                 value='//button[@id="login"]', **kwargs):
    return Element.objects.create(project=project, name=name, method=method, value=value,
                                  created_by=user, **kwargs)


class BuildImpactTest(TestCase):
    """影响面：引用步骤按用例分组、seq 升序，临时用例/未绑定会话不计。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.element = _new_element(self.project, self.user)
        self.case_a = UiTestCase.objects.create(project=self.project, name='用例A',
                                                created_by=self.user)
        self.case_b = UiTestCase.objects.create(project=self.project, name='用例B',
                                                created_by=self.user)
        self.session_a = RecordSession.objects.create(
            project=self.project, name='会话A', host='https://e.com',
            created_by=self.user, bound_case=self.case_a)
        self.session_b = RecordSession.objects.create(
            project=self.project, name='会话B', host='https://e.com',
            created_by=self.user, bound_case=self.case_b)
        # 乱序插入：影响面必须按 seq 升序呈现
        RecordStep.objects.create(session=self.session_a, seq=2, action='input',
                                  method='xpath', value='//input', element=self.element)
        RecordStep.objects.create(session=self.session_a, seq=1, action='click',
                                  method='xpath', value='//button', element=self.element)
        RecordStep.objects.create(session=self.session_b, seq=3, action='click',
                                  method='xpath', value='//button', element=self.element)

    def test_groups_by_case_and_orders_steps_by_seq(self):
        impact = build_impact(self.element)
        self.assertEqual(impact['total_cases'], 2)
        self.assertEqual(impact['total_steps'], 3)
        self.assertEqual([c['case_id'] for c in impact['cases']],
                         [self.case_a.id, self.case_b.id])
        first = impact['cases'][0]
        self.assertEqual(first['case_name'], '用例A')
        self.assertEqual([s['seq'] for s in first['steps']], [1, 2])
        self.assertEqual([s['action'] for s in first['steps']], ['click', 'input'])
        self.assertEqual([s['value'] for s in first['steps']], ['//button', '//input'])
        self.assertEqual(first['steps'][0]['step_id'],
                         RecordStep.objects.get(session=self.session_a, seq=1).id)
        self.assertEqual(impact['cases'][1]['steps'][0]['seq'], 3)
        self.assertEqual(impact['script_refs'], [])

    def test_ignores_temp_case_and_unbound_session(self):
        temp_case = UiTestCase.objects.create(project=self.project, name='试跑',
                                              created_by=self.user, is_temp=True)
        temp_session = RecordSession.objects.create(
            project=self.project, name='试跑会话', host='https://e.com',
            created_by=self.user, bound_case=temp_case)
        RecordStep.objects.create(session=temp_session, seq=1, action='click',
                                  method='xpath', value='//button', element=self.element)
        free_session = RecordSession.objects.create(
            project=self.project, name='未保存会话', host='https://e.com',
            created_by=self.user)
        RecordStep.objects.create(session=free_session, seq=1, action='click',
                                  method='xpath', value='//button', element=self.element)

        impact = build_impact(self.element)
        self.assertEqual(impact['total_cases'], 2)
        self.assertEqual(impact['total_steps'], 3)

    def test_no_reference_returns_empty(self):
        # US-ELEM-01：M3 定位唯一约束（project+method+value）下同项目不能落第二条
        # 相同定位元素，未引用元素必须换定位值构造
        other = _new_element(self.project, self.user, name='未引用元素',
                             value='//div[@id="unreferenced"]')
        self.assertEqual(build_impact(other), {
            'total_cases': 0, 'total_steps': 0, 'cases': [], 'script_refs': [],
            'script_scan_unavailable': False,
        })

    def test_script_refs_only_hits(self):
        """脚本硬编码元素 id → 用例名进 script_refs；未命中的不出现，临时用例不扫。"""
        hit_case = UiTestCase.objects.create(project=self.project, name='脚本命中',
                                             created_by=self.user, script_name='hit.py')
        miss_case = UiTestCase.objects.create(project=self.project, name='脚本未命中',
                                              created_by=self.user, script_name='miss.py')
        with tempfile.TemporaryDirectory() as tmp:
            cases_dir = Path(tmp) / f'client_{self.project.id}' / 'cases'
            cases_dir.mkdir(parents=True)
            (cases_dir / 'hit.py').write_text(
                f'tool_get_object(page, {self.element.id})\n', encoding='utf-8')
            (cases_dir / 'miss.py').write_text(
                f'tool_get_object(page, {self.element.id + 1})\n', encoding='utf-8')
            with override_settings(CLIENT_ROOT=tmp):
                impact = build_impact(self.element)
        self.assertEqual(impact['script_refs'], [hit_case.name])
        self.assertNotIn(miss_case.name, impact['script_refs'])

    def test_script_refs_failure_does_not_break_impact(self):
        """脚本目录不存在/读取异常 → script_refs 空列表，影响面照常返回。"""
        UiTestCase.objects.create(project=self.project, name='脚本缺失',
                                  created_by=self.user, script_name='missing.py')
        with override_settings(CLIENT_ROOT='/nonexistent-suite03-client-root'):
            impact = build_impact(self.element)
        self.assertEqual(impact['script_refs'], [])
        self.assertEqual(impact['total_cases'], 2)


class BuildCandidatesTest(TestCase):
    """候选双路：trace（留痕）/ live（实时）/ none（降级原因）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user,
                                              environments=['https://env.example.com'])
        self.element = _new_element(
            self.project, self.user, tag_html='<button id="login">登录</button>')
        self.report = TestReport.objects.create(project=self.project,
                                                host='https://env.example.com')

    def _heal(self, candidates, run=None):
        return HealCandidate.objects.create(
            run=run or self.report, element=self.element, old_method='xpath',
            old_value='//button[@id="login"]', candidates=candidates, confidence=0.9)

    def test_trace_candidates_sorted_by_similarity(self):
        self._heal([
            {'method': 'css selector', 'value': '#a', 'similarity': 0.8},
            {'method': 'xpath', 'value': '//b', 'similarity': 0.95},
        ])
        data = build_candidates(self.element, run_id=self.report.id)
        self.assertEqual(data['source'], 'trace')
        self.assertEqual(data['reason'], '')
        self.assertEqual([c['value'] for c in data['candidates']], ['//b', '#a'])
        self.assertEqual([c['method'] for c in data['candidates']],
                         ['xpath', 'css selector'])
        self.assertIsNone(data['candidates'][0]['stats'])
        self.assertEqual(set(data['screenshots']), {'new', 'old'})

    def test_trace_candidates_weight_reorders_and_attaches_stats(self):
        """历史成功率权重参与排序：0.8×1.3 > 0.95×1.0（US-REPAIR-04 口径）。"""
        self._heal([
            {'method': 'css selector', 'value': '#a', 'similarity': 0.8},
            {'method': 'xpath', 'value': '//b', 'similarity': 0.95},
        ])
        ElementCandidateStat.objects.create(element=self.element, method='css selector',
                                           value='#a', success_count=3)
        data = build_candidates(self.element, run_id=self.report.id)
        self.assertEqual([c['value'] for c in data['candidates']], ['#a', '//b'])
        self.assertEqual(data['candidates'][0]['stats']['weight'], 1.3)

    def test_trace_candidates_drops_invalid_items(self):
        self._heal([
            {'method': 'css selector', 'value': '#a', 'similarity': 0.8},
            {'method': 'css selector', 'similarity': 0.7},  # 缺 value
            'not-a-dict',
        ])
        data = build_candidates(self.element, run_id=self.report.id)
        self.assertEqual([c['value'] for c in data['candidates']], ['#a'])

    def test_live_candidates_when_no_trace(self):
        payload = {'candidates': [
            {'method': 'css selector', 'value': '#login', 'similarity': 0.92},
        ], 'reason': ''}
        with mock.patch('apps.ui_auto.services.live_candidates.compute_candidates',
                        return_value=payload) as mocked:
            data = build_candidates(self.element, run_id=None,
                                    url='https://env.example.com/login')
        self.assertEqual(data['source'], 'live')
        self.assertEqual(data['reason'], '')
        self.assertEqual(data['candidates'][0]['value'], '#login')
        self.assertIn('stats', data['candidates'][0])
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(mocked.call_args[0][0].id, self.element.id)

    def test_live_candidates_url_not_allowed_degrades(self):
        with mock.patch('apps.ui_auto.services.live_candidates.compute_candidates',
                        side_effect=live_candidates.UrlNotAllowed('拒绝')):
            data = build_candidates(self.element, url='javascript:alert(1)')
        self.assertEqual((data['source'], data['reason']), ('none', 'not_allowed'))
        self.assertEqual(data['candidates'], [])

    def test_live_candidates_unreachable_degrades(self):
        with mock.patch('apps.ui_auto.services.live_candidates.compute_candidates',
                        return_value={'candidates': [], 'reason': 'unreachable'}):
            data = build_candidates(self.element, url='https://env.example.com/login')
        self.assertEqual((data['source'], data['reason']), ('none', 'unreachable'))

    def test_live_candidates_exception_degrades(self):
        with mock.patch('apps.ui_auto.services.live_candidates.compute_candidates',
                        side_effect=RuntimeError('boom')):
            data = build_candidates(self.element, url='https://env.example.com/login')
        self.assertEqual((data['source'], data['reason']), ('none', 'unreachable'))

    def test_no_url_skips_live_candidates(self):
        with mock.patch('apps.ui_auto.services.live_candidates.compute_candidates') as mocked:
            data = build_candidates(self.element)
        self.assertEqual((data['source'], data['reason']), ('none', 'no_url'))
        mocked.assert_not_called()

    def test_trace_takes_priority_over_url(self):
        """同元素已有该 run 留痕 → 走 trace，不因传入 url 而改走实时采集。"""
        self._heal([{'method': 'css selector', 'value': '#a', 'similarity': 0.8}])
        with mock.patch('apps.ui_auto.services.live_candidates.compute_candidates') as mocked:
            data = build_candidates(self.element, run_id=self.report.id,
                                    url='https://env.example.com/login')
        self.assertEqual(data['source'], 'trace')
        mocked.assert_not_called()


class LiveCandidatesTest(TestCase):
    """实时候选：URL 白名单 + 采集打分（playwright 全 mock，不连真实浏览器）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user,
                                              environments=['https://env.example.com'])
        self.element = _new_element(
            self.project, self.user, method='css selector', value='#login',
            tag_html='<button id="login" class="btn">登录</button>')
        self.url = 'https://env.example.com/login'

    # ---- URL 白名单 ----

    def test_origin_normalization(self):
        self.assertEqual(live_candidates._origin('https://Env.Example.com:443/a?b=1'),
                         'https://env.example.com:443')
        self.assertEqual(live_candidates._origin('http://env.example.com/a'),
                         'http://env.example.com:80')
        self.assertEqual(live_candidates._origin('javascript:alert(1)'), '')
        self.assertEqual(live_candidates._origin('file:///C:/secret.txt'), '')

    def test_url_not_allowed(self):
        bad_urls = (
            'javascript:alert(1)',
            'file:///C:/secret.txt',
            'https://evil.example.com/login',   # 异源
            'http://env.example.com/login',     # 同 host 异 scheme
            '',
        )
        for bad in bad_urls:
            with self.assertRaises(live_candidates.UrlNotAllowed):
                live_candidates.compute_candidates(self.element, bad)

    def test_url_not_allowed_never_launches_browser(self):
        playwright = mock.MagicMock()
        with mock.patch('apps.ui_auto.services.live_candidates.sync_playwright',
                        return_value=playwright):
            with self.assertRaises(live_candidates.UrlNotAllowed):
                live_candidates.compute_candidates(self.element, 'https://evil.example.com/x')
        playwright.start.assert_not_called()

    def test_allowed_url_passes(self):
        self.assertEqual(live_candidates.ensure_url_allowed(self.element, self.url), self.url)

    # ---- 采集 ----

    def _patch_browser(self, rows=None, goto_error=None):
        """mock sync_playwright 全链路，返回 (playwright, browser, context, page)。"""
        playwright = mock.MagicMock()
        started = playwright.start.return_value
        browser = started.chromium.launch.return_value
        context = browser.new_context.return_value
        page = context.new_page.return_value
        if goto_error is not None:
            page.goto.side_effect = goto_error
        if rows is not None:
            page.evaluate.return_value = rows
        patcher = mock.patch('apps.ui_auto.services.live_candidates.sync_playwright',
                             return_value=playwright)
        patcher.start()
        self.addCleanup(patcher.stop)
        return playwright, started, browser, context, page

    def test_compute_candidates_success_and_closes_browser(self):
        rows = [
            {'outerHTML': '<button id="login" class="btn">登录</button>', 'id': 'login',
             'name': '', 'className': 'btn', 'text': '登录'},
            {'outerHTML': '<button class="btn">登录</button>', 'id': '',
             'name': '', 'className': 'btn', 'text': '登录'},
        ]
        playwright, started, browser, context, page = self._patch_browser(rows)
        data = live_candidates.compute_candidates(self.element, self.url)

        self.assertEqual(data['reason'], '')
        self.assertEqual(len(data['candidates']), 2)
        self.assertEqual(data['candidates'][0],
                         {'method': 'css selector', 'value': '#login', 'similarity': 1.0})
        self.assertEqual(data['candidates'][1]['value'], 'button.btn')
        page.goto.assert_called_once_with(self.url, wait_until='domcontentloaded',
                                         timeout=8000)
        self.assertEqual(page.evaluate.call_count, 1)
        self.assertEqual(page.evaluate.call_args[0][1]['tag'], 'button')
        started.chromium.launch.assert_called_once_with(headless=True)
        context.close.assert_called_once()
        browser.close.assert_called_once()
        started.stop.assert_called_once()

    def test_timeout_degrades_to_unreachable(self):
        playwright, started, browser, context, page = self._patch_browser(
            goto_error=TimeoutError('Timeout 8000ms exceeded'))
        data = live_candidates.compute_candidates(self.element, self.url)
        self.assertEqual(data, {'candidates': [], 'reason': 'unreachable'})
        # 异常路径也必须关闭上下文与浏览器（不泄漏进程）
        context.close.assert_called_once()
        browser.close.assert_called_once()
        started.stop.assert_called_once()

    def test_missing_tag_html_skips_browser(self):
        element = _new_element(self.project, self.user, name='无快照', method='xpath',
                               value='//div')
        playwright = mock.MagicMock()
        with mock.patch('apps.ui_auto.services.live_candidates.sync_playwright',
                        return_value=playwright):
            data = live_candidates.compute_candidates(element, self.url)
        self.assertEqual(data, {'candidates': [], 'reason': ''})
        playwright.start.assert_not_called()

    def test_duplicate_locators_deduped(self):
        rows = [{'outerHTML': '<button id="login">登录</button>', 'id': 'login',
                 'name': '', 'className': '', 'text': '登录'}] * 3
        self._patch_browser(rows)
        data = live_candidates.compute_candidates(self.element, self.url)
        self.assertEqual([c['value'] for c in data['candidates']], ['#login'])

    def test_limit_caps_candidates(self):
        rows = [
            {'outerHTML': f'<button id="b{i}">登录</button>', 'id': f'b{i}',
             'name': '', 'className': '', 'text': '登录'}
            for i in range(8)
        ]
        self._patch_browser(rows)
        data = live_candidates.compute_candidates(self.element, self.url, limit=3)
        self.assertEqual(len(data['candidates']), 3)

    # ---- 定位构造 ----

    def test_build_locator_priority(self):
        row = {'outerHTML': '<button id="submit" class="btn primary">提交</button>',
               'id': 'submit', 'name': 'go', 'className': 'btn primary', 'text': '提交'}
        self.assertEqual(live_candidates._build_locator(row), ('css selector', '#submit'))
        self.assertEqual(live_candidates._build_locator(dict(row, id='')),
                         ('css selector', 'button[name="go"]'))
        self.assertEqual(live_candidates._build_locator(dict(row, id='', name='')),
                         ('css selector', 'button.btn'))
        self.assertEqual(
            live_candidates._build_locator(dict(row, id='', name='', className='')),
            ('css selector', 'button:has-text("提交")'))

    def test_build_locator_escapes_text(self):
        row = {'outerHTML': '<a>链接</a>', 'id': '', 'name': '',
               'className': '', 'text': '他说"登录"  按钮'}
        method, value = live_candidates._build_locator(row)
        self.assertEqual(method, 'css selector')
        self.assertEqual(value, 'a:has-text("他说\\"登录\\" 按钮")')

    def test_build_locator_truncates_text_to_30(self):
        row = {'outerHTML': '<a>链接</a>', 'id': '', 'name': '',
               'className': '', 'text': 'x' * 40}
        self.assertEqual(live_candidates._build_locator(row)[1],
                         'a:has-text("%s")' % ('x' * 30))

    def test_build_locator_weird_id_and_class_use_attribute_selector(self):
        row = {'outerHTML': '<div id="a:b" class="w-1/2">x</div>', 'id': 'a:b',
               'name': '', 'className': 'w-1/2', 'text': 'x'}
        self.assertEqual(live_candidates._build_locator(row),
                         ('css selector', '[id="a:b"]'))
        self.assertEqual(live_candidates._build_locator(dict(row, id='')),
                         ('css selector', 'div[class~="w-1/2"]'))

    def test_build_locator_without_any_attributes_returns_empty(self):
        row = {'outerHTML': '<span></span>', 'id': '', 'name': '',
               'className': '', 'text': ''}
        self.assertEqual(live_candidates._build_locator(row), ('', ''))


class ApplyLocatorTest(TestCase):
    """一键改库：行锁重读 + 版本乐观锁 + 同值幂等 + 审计 + 影响步骤数。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.element = _new_element(
            self.project, self.user, locators=[
                {'method': 'css selector', 'value': '#old'},
                {'method': 'css selector', 'value': '#old2'},
                {'method': 'css selector', 'value': '#old3'},
                {'method': 'css selector', 'value': '#old4'},
            ])
        case = UiTestCase.objects.create(project=self.project, name='用例',
                                        created_by=self.user)
        session = RecordSession.objects.create(project=self.project, name='会话',
                                              host='https://e.com', created_by=self.user,
                                              bound_case=case)
        for seq in (1, 2):
            RecordStep.objects.create(session=session, seq=seq, action='click',
                                      method='xpath', value='//button',
                                      element=self.element)

    def test_apply_updates_fields_and_writes_audit(self):
        result = apply_locator(self.element, method='css selector', value='#new',
                               elem_index=1, expected_version=0, user=self.user,
                               run_id=77)
        self.assertFalse(result['same'])
        self.assertEqual(result['locators_version'], 1)
        self.assertEqual(result['affected_steps'], 2)

        element = Element.objects.get(pk=self.element.pk)
        self.assertEqual((element.method, element.value, element.elem_index),
                         ('css selector', '#new', 1))
        self.assertEqual(element.locators_version, 1)
        # 新主定位 + 旧 locators 去重截断 3 条
        self.assertEqual(element.locators, [
            {'method': 'css selector', 'value': '#new'},
            {'method': 'css selector', 'value': '#old'},
            {'method': 'css selector', 'value': '#old2'},
        ])

        log = ElementChangeLog.objects.get(element=element)
        self.assertEqual((log.old_method, log.old_value), ('xpath', '//button[@id="login"]'))
        self.assertEqual((log.new_method, log.new_value), ('css selector', '#new'))
        self.assertEqual(log.confidence, 1.0)
        self.assertEqual(log.run_id, 77)
        self.assertEqual(log.source, 'report_manual')
        self.assertEqual(log.created_by_id, self.user.id)

    def test_same_value_is_idempotent(self):
        apply_locator(self.element, method='css selector', value='#new',
                      elem_index=1, expected_version=0, user=self.user)
        again = apply_locator(self.element, method='css selector', value='#new',
                              elem_index=1, expected_version=1, user=self.user)
        self.assertTrue(again['same'])
        self.assertEqual(again['locators_version'], 1)
        self.assertEqual(again['affected_steps'], 2)
        self.assertEqual(ElementChangeLog.objects.count(), 1)
        self.assertEqual(Element.objects.get(pk=self.element.pk).locators_version, 1)

    def test_version_conflict_raises_with_latest_element(self):
        with self.assertRaises(LocatorConflict) as ctx:
            apply_locator(self.element, method='css selector', value='#new',
                          expected_version=3, user=self.user)
        self.assertEqual(ctx.exception.element.locators_version, 0)
        self.assertEqual(ctx.exception.element.value, '//button[@id="login"]')
        element = Element.objects.get(pk=self.element.pk)
        self.assertEqual((element.method, element.value, element.locators_version),
                         ('xpath', '//button[@id="login"]', 0))
        self.assertFalse(ElementChangeLog.objects.exists())

    def test_duplicate_locator_raises_and_rolls_back(self):
        conflict = _new_element(self.project, self.user, name='既有按钮',
                                method='css selector', value='#existing')
        with self.assertRaises(LocatorDuplicateConflict) as ctx:
            apply_locator(self.element, method='css selector', value='#existing',
                          expected_version=0, user=self.user)
        self.assertEqual(ctx.exception.element.id, conflict.id)
        self.element.refresh_from_db()
        self.assertEqual((self.element.method, self.element.value, self.element.locators_version),
                         ('xpath', '//button[@id="login"]', 0))
        self.assertFalse(ElementChangeLog.objects.exists())

    def test_duplicate_integrity_race_maps_to_domain_conflict(self):
        conflict = _new_element(self.project, self.user, name='并发既有按钮',
                                method='css selector', value='#other')
        with (mock.patch('apps.ui_auto.services.element_repair.find_locator_conflict',
                         side_effect=[None, conflict]),
              mock.patch.object(Element, 'save', side_effect=IntegrityError('duplicate'))):
            with self.assertRaises(LocatorDuplicateConflict) as ctx:
                apply_locator(self.element, method='css selector', value='#race',
                              expected_version=0, user=self.user)
        self.assertEqual(ctx.exception.element.id, conflict.id)
        self.element.refresh_from_db()
        self.assertEqual(self.element.locators_version, 0)
        self.assertFalse(ElementChangeLog.objects.exists())

    def test_explicit_locators_stored_as_is(self):
        locators = [{'method': 'text', 'value': '登录'}]
        apply_locator(self.element, method='css selector', value='#new', locators=locators,
                      user=self.user)
        self.assertEqual(Element.objects.get(pk=self.element.pk).locators, locators)

    def test_same_with_explicit_locators_compare(self):
        apply_locator(self.element, method='css selector', value='#new', user=self.user)
        element = Element.objects.get(pk=self.element.pk)
        same = apply_locator(self.element, method='css selector', value='#new',
                             locators=element.locators, user=self.user)
        self.assertTrue(same['same'])
        changed = apply_locator(self.element, method='css selector', value='#new',
                                locators=[{'method': 'css selector', 'value': '#x'}],
                                user=self.user)
        self.assertFalse(changed['same'])
        self.assertEqual(changed['locators_version'], 2)

    def test_without_expected_version_skips_version_check(self):
        result = apply_locator(self.element, method='css selector', value='#new',
                              user=self.user)
        self.assertFalse(result['same'])
        self.assertEqual(result['locators_version'], 1)

    def test_extra_and_tag_html_updated(self):
        apply_locator(self.element, method='css selector', value='#new',
                      tag_html='<button id="new">新</button>',
                      extra={'frame_chain': ['iframe#main']}, user=self.user)
        element = Element.objects.get(pk=self.element.pk)
        self.assertEqual(element.tag_html, '<button id="new">新</button>')
        self.assertEqual(element.extra, {'frame_chain': ['iframe#main']})
        # 未显式传 tag_html/extra 的后续改库不改写这两列
        apply_locator(self.element, method='css selector', value='#newer', user=self.user)
        element = Element.objects.get(pk=self.element.pk)
        self.assertEqual(element.tag_html, '<button id="new">新</button>')
        self.assertEqual(element.extra, {'frame_chain': ['iframe#main']})


class ScreenshotsTest(TestCase):
    """截图对：new=最近留痕现场图；old=最近成功报告命中步骤图；超限/缺失 None。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='登录用例',
                                             created_by=self.user)
        self.element = _new_element(self.project, self.user, name='登录按钮',
                                    value='//button[@id="login"]')
        self.session = RecordSession.objects.create(
            project=self.project, name='会话', host='https://e.com',
            created_by=self.user, bound_case=self.case)
        RecordStep.objects.create(session=self.session, seq=1, action='click',
                                  method='xpath', value='//button[@id="login"]',
                                  element=self.element)
        self.tmpdir = tempfile.mkdtemp(prefix='suite03_shot_')
        self.addCleanup(shutil.rmtree, self.tmpdir, True)

    def _image(self, name, payload=b'PNGDATA'):
        path = Path(self.tmpdir) / name
        path.write_bytes(payload)
        return path

    def _write_steps(self, base_dir, report, records):
        run_dir = (Path(base_dir) / 'client_runtime' / 'reports' / f'run_{report.id}')
        run_dir.mkdir(parents=True)
        (run_dir / 'steps.jsonl').write_text(
            ''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in records),
            encoding='utf-8')

    def test_no_data_returns_none(self):
        self.assertEqual(screenshots_for_element(self.element), {'new': None, 'old': None})

    def test_new_from_latest_heal_candidate(self):
        old_run = TestReport.objects.create(project=self.project, case=self.case,
                                           status='failed')
        new_run = TestReport.objects.create(project=self.project, case=self.case,
                                           status='failed')
        old_heal = HealCandidate.objects.create(
            run=old_run, element=self.element,
            screenshot_path=str(self._image('old.png', b'OLD')))
        HealCandidate.objects.create(
            run=new_run, element=self.element,
            screenshot_path=str(self._image('new.png', b'NEW')))
        # created_at 为 auto_now_add：显式回拨老留痕，避免依赖同秒写入顺序
        HealCandidate.objects.filter(pk=old_heal.pk).update(
            created_at=timezone.now() - timedelta(days=1))

        data = screenshots_for_element(self.element)
        self.assertEqual(base64.b64decode(data['new']), b'NEW')
        self.assertIsNone(data['old'])

    def test_old_from_latest_success_report_step(self):
        report = TestReport.objects.create(project=self.project, case=self.case,
                                          status='success')
        hit = self._image('step.png', b'STEP')
        other = self._image('other.png', b'OTHER')
        base_dir = Path(self.tmpdir) / 'base'
        self._write_steps(base_dir, report, [
            {'seq': 0, 'action': 'open', 'target': 'https://e.com',
             'screenshot': str(other)},
            {'seq': 1, 'action': 'click', 'target': 'xpath=//button[@id="login"]',
             'screenshot': str(hit)},
        ])
        with override_settings(BASE_DIR=base_dir):
            data = screenshots_for_element(self.element)
        self.assertEqual(base64.b64decode(data['old']), b'STEP')
        self.assertIsNone(data['new'])

    def test_old_ignores_non_success_report(self):
        report = TestReport.objects.create(project=self.project, case=self.case,
                                          status='failed')
        base_dir = Path(self.tmpdir) / 'base'
        self._write_steps(base_dir, report, [
            {'seq': 0, 'action': 'click', 'target': '//button[@id="login"]',
             'screenshot': str(self._image('step.png'))},
        ])
        with override_settings(BASE_DIR=base_dir):
            self.assertIsNone(screenshots_for_element(self.element)['old'])

    def test_oversize_screenshot_returns_none(self):
        report = TestReport.objects.create(project=self.project, case=self.case,
                                          status='failed')
        big = Path(self.tmpdir) / 'big.png'
        big.write_bytes(b'x' * (2 * 1024 * 1024 + 1))
        HealCandidate.objects.create(run=report, element=self.element,
                                     screenshot_path=str(big))
        self.assertIsNone(screenshots_for_element(self.element)['new'])

    def test_missing_and_broken_step_file_returns_none(self):
        report = TestReport.objects.create(project=self.project, case=self.case,
                                          status='success')
        HealCandidate.objects.create(run=report, element=self.element,
                                     screenshot_path=str(Path(self.tmpdir) / 'gone.png'))
        base_dir = Path(self.tmpdir) / 'base'
        run_dir = base_dir / 'client_runtime' / 'reports' / f'run_{report.id}'
        run_dir.mkdir(parents=True)
        (run_dir / 'steps.jsonl').write_text('{bad json}\n\n',
                                            encoding='utf-8')
        with override_settings(BASE_DIR=base_dir):
            data = screenshots_for_element(self.element)
        self.assertEqual(data, {'new': None, 'old': None})


class RepairEndpointsTest(TestCase):
    """三个端点：主路径 / 404 / 403 / 400 / 409。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='用例',
                                             created_by=self.user)
        self.element = _new_element(self.project, self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='会话', host='https://e.com',
            created_by=self.user, bound_case=self.case)
        RecordStep.objects.create(session=self.session, seq=1, action='click',
                                  method='xpath', value='//button',
                                  element=self.element)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.impact_url = f'/api/v1/ui/elements/{self.element.id}/impact/'
        self.candidates_url = f'/api/v1/ui/elements/{self.element.id}/heal-candidates/'
        self.update_url = f'/api/v1/ui/elements/{self.element.id}/update-locator/'

    # ---- impact ----

    def test_impact_success(self):
        response = self.client.get(self.impact_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['code'], 0)
        data = response.data['data']
        self.assertEqual(data['total_cases'], 1)
        self.assertEqual(data['total_steps'], 1)
        self.assertEqual(data['cases'][0]['case_id'], self.case.id)
        self.assertFalse(data['script_refs'])

    def test_impact_not_found(self):
        response = self.client.get('/api/v1/ui/elements/999999/impact/')
        self.assertEqual(response.status_code, 404)

    def test_impact_forbidden(self):
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.impact_url)
        self.assertEqual(response.status_code, 403)

    # ---- heal-candidates ----

    def test_candidates_no_url(self):
        response = self.client.get(self.candidates_url)
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual((data['source'], data['reason']), ('none', 'no_url'))
        self.assertEqual(set(data['screenshots']), {'new', 'old'})

    def test_candidates_trace_from_run(self):
        report = TestReport.objects.create(project=self.project, case=self.case,
                                          status='failed')
        HealCandidate.objects.create(run=report, element=self.element, candidates=[
            {'method': 'css selector', 'value': '#x', 'similarity': 0.9}])
        response = self.client.get(f'{self.candidates_url}?run_id={report.id}')
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['source'], 'trace')
        self.assertEqual(data['candidates'][0]['value'], '#x')

    def test_candidates_url_not_allowed_400(self):
        """项目环境未配置 → 任何地址都不放行；服务层降级为 not_allowed，端点 400。"""
        response = self.client.get(f'{self.candidates_url}?url=https://evil.example.com/x')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], 400)

    def test_candidates_not_found(self):
        response = self.client.get('/api/v1/ui/elements/999999/heal-candidates/')
        self.assertEqual(response.status_code, 404)

    def test_candidates_forbidden(self):
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.candidates_url)
        self.assertEqual(response.status_code, 403)

    # ---- update-locator ----

    def test_update_locator_success(self):
        response = self.client.post(self.update_url, {
            'method': 'css selector', 'value': '#new', 'elem_index': 0,
            'expected_version': 0,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertFalse(data['same'])
        self.assertEqual(data['affected_steps'], 1)
        self.assertEqual(data['locators_version'], 1)
        element = Element.objects.get(pk=self.element.pk)
        self.assertEqual((element.method, element.value), ('css selector', '#new'))

    def test_update_locator_conflict_409(self):
        response = self.client.post(self.update_url, {
            'method': 'css selector', 'value': '#new', 'expected_version': 5,
        }, format='json')
        self.assertEqual(response.status_code, 409)
        data = response.data['data']
        self.assertTrue(data['conflict'])
        self.assertEqual(data['reason'], 'locator_version_conflict')
        self.assertEqual(data['element']['id'], self.element.id)
        self.assertEqual(data['element']['locators_version'], 0)
        self.assertEqual(data['element']['value'], '//button[@id="login"]')
        self.assertEqual(Element.objects.get(pk=self.element.pk).value,
                         '//button[@id="login"]')

    def test_update_locator_duplicate_returns_distinct_409(self):
        conflict = _new_element(self.project, self.user, name='既有按钮',
                                method='css selector', value='#existing')
        response = self.client.post(self.update_url, {
            'method': 'css selector', 'value': '#existing', 'expected_version': 0,
        }, format='json')
        self.assertEqual(response.status_code, 409, response.data)
        self.assertEqual(response.data['code'], 409)
        data = response.data['data']
        self.assertEqual(data['reason'], 'locator_conflict')
        self.assertEqual(data['conflict_element'], {
            'id': conflict.id, 'name': conflict.name,
            'method': 'css selector', 'value': '#existing',
        })
        self.element.refresh_from_db()
        self.assertEqual(self.element.locators_version, 0)
        self.assertEqual(self.element.value, '//button[@id="login"]')
        self.assertFalse(ElementChangeLog.objects.exists())

    def test_update_locator_missing_method_or_value_400(self):
        for payload in ({'value': '#x'}, {'method': 'css selector'}, {}):
            response = self.client.post(self.update_url, payload, format='json')
            self.assertEqual(response.status_code, 400)

    def test_update_locator_bad_version_400(self):
        response = self.client.post(self.update_url, {
            'method': 'css selector', 'value': '#new', 'expected_version': 'abc',
        }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_update_locator_not_found(self):
        response = self.client.post('/api/v1/ui/elements/999999/update-locator/', {
            'method': 'css selector', 'value': '#new', 'expected_version': 0,
        }, format='json')
        self.assertEqual(response.status_code, 404)

    def test_update_locator_forbidden(self):
        self.client.force_authenticate(user=self.other)
        response = self.client.post(self.update_url, {
            'method': 'css selector', 'value': '#new', 'expected_version': 0,
        }, format='json')
        self.assertEqual(response.status_code, 403)

    def test_apply_heal_candidate_bumps_version(self):
        """存量报告页一键改库同样自增 locators_version（乐观锁基准一致）。"""
        response = self.client.post(
            f'/api/v1/ui/elements/{self.element.id}/apply-heal-candidate/', {
                'new_method': 'css selector', 'new_value': '#healed', 'confidence': 0.9,
            }, format='json')
        self.assertEqual(response.status_code, 200)
        element = Element.objects.get(pk=self.element.pk)
        self.assertEqual((element.method, element.value), ('css selector', '#healed'))
        self.assertEqual(element.locators_version, 1)


class LiveCandidateAllowedHostTest(TestCase):
    """实时候选白名单补充：报告执行 host 与项目环境同权（旧项目未配环境也能算）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='allow_user', password='12345')
        self.project = Project.objects.create(
            name='白名单项目', owner=self.user, environments=['https://cfg.example.com'])
        self.element = _new_element(self.project, self.user)

    def test_project_environment_allowed(self):
        self.assertEqual(
            live_candidates.ensure_url_allowed(self.element, 'https://cfg.example.com/a'),
            'https://cfg.example.com/a')

    def test_report_host_allowed(self):
        self.assertEqual(
            live_candidates.ensure_url_allowed(
                self.element, 'https://run.example.com/login',
                extra_allowed=['https://run.example.com']),
            'https://run.example.com/login')

    def test_unknown_origin_rejected(self):
        with self.assertRaises(live_candidates.UrlNotAllowed):
            live_candidates.ensure_url_allowed(self.element, 'https://evil.example.com/')


class ElementPatchVersionTest(TestCase):
    """元素编辑保存：仅定位字段实际变化才涨版本（原样保存不制造假冲突）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='patch_user', password='12345')
        self.project = Project.objects.create(name='编辑版本项目', owner=self.user)
        self.element = _new_element(self.project, self.user, name='编辑版本元素')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f'/api/v1/ui/elements/{self.element.id}/'

    def test_same_locator_does_not_bump_version(self):
        response = self.client.patch(
            self.url, {'value': self.element.value}, format='json')
        self.assertEqual(response.status_code, 200)
        self.element.refresh_from_db()
        self.assertEqual(self.element.locators_version, 0)

    def test_changed_locator_bumps_version(self):
        response = self.client.patch(
            self.url, {'value': '//button[@id="login-2"]'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.element.refresh_from_db()
        self.assertEqual(self.element.locators_version, 1)
