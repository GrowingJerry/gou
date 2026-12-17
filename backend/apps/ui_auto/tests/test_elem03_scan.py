"""US-ELEM-03：扫描建库（采集/命名/暂存/确认入库/取消/存储降级）。

覆盖：URL 与登录态校验、异步扫描轮询（ready/failed/空结果/truncated）、项目级并发 409、
规则与 AI 命名（成功/keep=false 剔除/异常与非法输出降级/批量上限）、暂存 GET/PATCH/
跨项目 404/已确认拒改、确认入库（source=scan、严格撞库跳过、同名后缀、幂等、逐条失败
隔离）、取消（扫描中丢弃/就绪删除/重复幂等/90s 中断）、fakeredis 与进程兜底两条存储路径。
真机用例默认 skip：RUN_ELEMENT_SCAN_INTEGRATION=1 时用本地 http 服务 events-demo.html
（+ 临时隐藏元素对照页）实跑 headless 采集，断言定位链注入与可见性过滤。
"""
import json
import os
import shutil
import tempfile
import threading
import time
from datetime import timedelta
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock, skipUnless

import fakeredis
from django.conf import settings
from django.contrib.auth.models import User
from django.db import IntegrityError
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import AuthProfile, Element
from apps.ui_auto.services import element_scan, redis_runtime

SHOP_URL = 'https://shop.example.com/login'

# 项目创建信号会预建 clients/client_<id>/，重定向临时目录避免污染仓库运行目录
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_elem03_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


def sample_items():
    """采集结果样本（两条：按钮 + 输入框；字段与 collect_elements 产出同形）。"""
    return [
        {'key': 1, 'method': 'css selector', 'value': '#fm-submit', 'elem_index': 0,
         'locators': [{'method': 'xpath', 'value': '//button[@id="fm-submit"]'}],
         'tag_html': '<button id="fm-submit" type="submit">登录</button>',
         'role': '', 'text': '登录', 'tag': 'button'},
        {'key': 2, 'method': 'css selector', 'value': '#fm-user', 'elem_index': 0,
         'locators': [{'method': 'role', 'value': 'textbox:用户名'}],
         'tag_html': '<input id="fm-user" placeholder="用户名">',
         'role': '', 'text': '', 'tag': 'input'},
    ]


def named_items():
    """已命名样本（ready 暂存区形态）。"""
    items = sample_items()
    items[0]['name'] = '按钮-登录'
    items[0]['selected'] = True
    items[1]['name'] = '输入框-用户名'
    items[1]['selected'] = True
    return items


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class Elem03Base(TestCase):
    """公共夹具：Redis 默认走进程兜底（单测不连开发/生产 Redis）。"""

    redis_available = False

    def setUp(self):
        element_scan.reset_for_tests()
        redis_runtime.reset_for_tests()
        self._patches = [
            mock.patch.object(redis_runtime, 'is_available',
                              return_value=self.redis_available),
            # 单测绝不触达真实 AI Provider（命名降级为规则名）；AI 用例自行嵌套覆盖
            mock.patch.object(element_scan, 'get_current',
                              side_effect=RuntimeError('ai disabled in tests')),
        ]
        if self.redis_available:
            self.server = fakeredis.FakeServer()
            self.fake = fakeredis.FakeStrictRedis(server=self.server)
            self._patches.append(
                mock.patch.object(redis_runtime, 'get_client', return_value=self.fake))
        for patch in self._patches:
            patch.start()

        self.client = APIClient()
        self.user = User.objects.create_user(username='elem03_owner', password='12345')
        self.other = User.objects.create_user(username='elem03_other', password='12345')
        self.project = Project.objects.create(name='扫描项目', owner=self.user)
        self.project.environments = [SHOP_URL]  # #96 同族：扫描目标必须在项目环境白名单内
        self.project.save(update_fields=['environments'])
        self.client.force_authenticate(user=self.user)

    def tearDown(self):
        element_scan.reset_for_tests()
        for patch in reversed(self._patches):
            patch.stop()
        redis_runtime.reset_for_tests()

    # ---- 夹具 ----
    def _scan_url(self, scan_id=''):
        base = f'/api/v1/ui/projects/{self.project.id}/elements/scan/'
        return base if not scan_id else f'{base}{scan_id}/'

    def _profile(self, host=SHOP_URL, project=None, name='登录态', **kwargs):
        return AuthProfile.objects.create(
            project=project or self.project, host=host, name=name,
            storage_state=kwargs.pop('storage_state', {'cookies': [{'name': 'sid'}]}),
            last_refreshed_at=timezone.now(), **kwargs)

    def _ready_scan(self, items=None, **overrides):
        scan = element_scan.create_scan(self.project, self.user, SHOP_URL)
        scan.update({
            'status': 'ready', 'items': items if items is not None else named_items(),
            'page_title': '登录页', 'naming_source': 'rule', 'truncated': False,
        })
        scan.update(overrides)
        scan['total'] = len(scan['items'])
        return element_scan.save_scan(scan)

    def _wait_scan(self, scan_id, timeout=5.0):
        """轮询 GET 到非 scanning（异步线程用例收口，避免线程越过 patch 生命周期）。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            response = self.client.get(self._scan_url(scan_id))
            self.assertEqual(response.status_code, 200)
            data = response.data['data']
            if data['status'] != 'scanning':
                return data
            time.sleep(0.02)
        self.fail('扫描未在超时内进入终态')


class ScanTargetTest(Elem03Base):
    """URL / 登录态校验（resolve_scan_target + 接口 400/403/404）。"""

    def test_invalid_url_rejected(self):
        for bad in ('', 'not-a-url', 'ftp://shop.example.com/login', 'https:///x'):
            with self.assertRaises(ValueError):
                element_scan.resolve_scan_target(self.project, bad)
            response = self.client.post(self._scan_url(), {'url': bad}, format='json')
            self.assertEqual(response.status_code, 400)
        # 非对象请求体按空处理（不因 .get 抛 500）
        self.assertEqual(
            self.client.post(self._scan_url(), [], format='json').status_code, 400)

    def test_url_outside_project_environments_rejected(self):
        """SSRF 收紧：目标必须与项目环境配置同源"""
        outside = 'https://evil.example.net/login'
        with self.assertRaises(ValueError):
            element_scan.resolve_scan_target(self.project, outside)
        response = self.client.post(self._scan_url(), {'url': outside}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('项目环境配置', response.data['message'])

        self.project.environments = []
        self.project.save(update_fields=['environments'])
        with self.assertRaises(ValueError):
            element_scan.resolve_scan_target(self.project, SHOP_URL)

    def test_cross_project_profile_rejected(self):
        other_project = Project.objects.create(name='别的项目', owner=self.user)
        profile = self._profile(project=other_project)
        with self.assertRaises(ValueError):
            element_scan.resolve_scan_target(self.project, SHOP_URL, profile.id)
        response = self.client.post(
            self._scan_url(), {'url': SHOP_URL, 'auth_profile_id': profile.id},
            format='json')
        self.assertEqual(response.status_code, 400)

    def test_host_mismatch_rejected(self):
        profile = self._profile(host='https://other.example.com')
        with self.assertRaises(ValueError):
            element_scan.resolve_scan_target(self.project, SHOP_URL, profile.id)
        response = self.client.post(
            self._scan_url(), {'url': SHOP_URL, 'auth_profile_id': profile.id},
            format='json')
        self.assertEqual(response.status_code, 400)

    def test_matched_profile_returns_storage_state(self):
        self.project.ignore_https_errors = True
        self.project.save(update_fields=['ignore_https_errors'])
        profile = self._profile(host='https://shop.example.com/')
        target = element_scan.resolve_scan_target(self.project, SHOP_URL, profile.id)
        self.assertEqual(target['url'], SHOP_URL)
        self.assertEqual(target['storage_state'], profile.storage_state)
        self.assertTrue(target['ignore_https_errors'])

    def test_missing_profile_rejected(self):
        with self.assertRaises(ValueError):
            element_scan.resolve_scan_target(self.project, SHOP_URL, 999999)

    def test_missing_project_404_and_non_member_403(self):
        response = self.client.post(
            '/api/v1/ui/projects/999999/elements/scan/', {'url': SHOP_URL},
            format='json')
        self.assertEqual(response.status_code, 404)

        self.client.force_authenticate(user=self.other)
        self.assertEqual(
            self.client.post(self._scan_url(), {'url': SHOP_URL}, format='json').status_code,
            403)
        self.assertEqual(self.client.get(self._scan_url('abc')).status_code, 403)


class ScanFlowTest(Elem03Base):
    """异步扫描：202 + 轮询 ready、空结果、truncated 透传、并发 409。"""

    def test_start_returns_202_and_ready_with_items(self):
        profile = self._profile()
        collected = {'page_title': '登录页', 'truncated': False, 'items': sample_items()}
        with mock.patch.object(element_scan, 'collect_elements',
                               return_value=collected) as collect:
            response = self.client.post(
                self._scan_url(), {'url': SHOP_URL, 'auth_profile_id': profile.id},
                format='json')
            self.assertEqual(response.status_code, 202)
            data = response.data['data']
            self.assertEqual(data['status'], 'scanning')
            payload = self._wait_scan(data['scan_id'])

        collect.assert_called_once_with(
            SHOP_URL, profile.storage_state, bool(self.project.ignore_https_errors),
            should_stop=mock.ANY)
        self.assertEqual(payload['status'], 'ready')
        self.assertEqual(payload['page_title'], '登录页')
        self.assertEqual(payload['naming_source'], 'rule')
        self.assertEqual(payload['total'], 2)
        self.assertFalse(payload['truncated'])
        self.assertIsNone(payload['result'])
        self.assertEqual([item['value'] for item in payload['items']],
                         ['#fm-submit', '#fm-user'])
        self.assertTrue(all(item['selected'] for item in payload['items']))
        self.assertTrue(all(item['name'] for item in payload['items']))
        self.assertNotIn('auth_profile_id', payload)

    def test_empty_result_ready_with_zero_items(self):
        collected = {'page_title': '', 'truncated': False, 'items': []}
        with mock.patch.object(element_scan, 'collect_elements', return_value=collected):
            response = self.client.post(self._scan_url(), {'url': SHOP_URL}, format='json')
            payload = self._wait_scan(response.data['data']['scan_id'])
        self.assertEqual(payload['status'], 'ready')
        self.assertEqual(payload['items'], [])
        self.assertEqual(payload['total'], 0)
        self.assertEqual(payload['naming_source'], 'rule')

    def test_truncated_passthrough(self):
        collected = {'page_title': '大页面', 'truncated': True, 'items': sample_items()}
        with mock.patch.object(element_scan, 'collect_elements', return_value=collected):
            response = self.client.post(self._scan_url(), {'url': SHOP_URL}, format='json')
            payload = self._wait_scan(response.data['data']['scan_id'])
        self.assertTrue(payload['truncated'])

    def test_collect_failure_marks_failed_without_leaking_url(self):
        error = RuntimeError(f'net::ERR_NAME_NOT_RESOLVED at {SHOP_URL}?token=secret')
        with mock.patch.object(element_scan, 'collect_elements', side_effect=error):
            response = self.client.post(self._scan_url(), {'url': SHOP_URL}, format='json')
            payload = self._wait_scan(response.data['data']['scan_id'])
        self.assertEqual(payload['status'], 'failed')
        self.assertIn('ERR_NAME_NOT_RESOLVED', payload['error'])
        self.assertNotIn('token=secret', payload['error'])
        self.assertNotIn('shop.example.com', payload['error'])

    def test_same_project_second_scan_conflict_409(self):
        lock = element_scan._project_lock(self.project.id)
        self.assertTrue(lock.acquire(timeout=0))
        try:
            with mock.patch.object(element_scan, 'SCAN_LOCK_TIMEOUT', 0.05):
                response = self.client.post(self._scan_url(), {'url': SHOP_URL},
                                            format='json')
        finally:
            lock.release()
        self.assertEqual(response.status_code, 409)
        self.assertIn('已有扫描进行中', response.data['message'])

    def test_lock_released_after_scan(self):
        collected = {'page_title': '登录页', 'truncated': False, 'items': sample_items()}
        with mock.patch.object(element_scan, 'collect_elements', return_value=collected):
            response = self.client.post(self._scan_url(), {'url': SHOP_URL}, format='json')
            self._wait_scan(response.data['data']['scan_id'])
        self.assertFalse(element_scan._project_lock(self.project.id).locked())
        with mock.patch.object(element_scan, 'collect_elements', return_value=collected):
            again = self.client.post(self._scan_url(), {'url': SHOP_URL}, format='json')
            self._wait_scan(again.data['data']['scan_id'])
        self.assertEqual(again.status_code, 202)

    def test_global_slot_exhausted_conflict_409(self):
        """全局并发上限：同项目锁之外再限浏览器总数，超限 409 且失败方不占锁（N-3）"""
        gate = threading.Event()
        collected = {'page_title': '登录页', 'truncated': False, 'items': sample_items()}
        other = Project.objects.create(name='扫描项目2', owner=self.user)
        other.environments = [SHOP_URL]
        other.save(update_fields=['environments'])

        def blocking(*args, **kwargs):
            gate.wait(5)
            return collected

        with mock.patch.object(element_scan, 'MAX_CONCURRENT_SCANS', 1), \
                mock.patch.object(element_scan, 'collect_elements', side_effect=blocking):
            first = element_scan.start_scan(self.project, self.user, SHOP_URL)
            # 第二个项目项目锁互不相干，但全局槽已满 → 繁忙 409
            with self.assertRaises(element_scan.ScanConflict) as ctx:
                element_scan.start_scan(other, self.user, SHOP_URL)
            self.assertIn('繁忙', str(ctx.exception))
            self.assertFalse(element_scan._project_lock(other.id).locked())

        gate.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and element_scan._active_scans:
            time.sleep(0.02)
        self.assertEqual(element_scan._active_scans, 0)
        self.assertIsNotNone(element_scan.get_scan(self.project.id, first['scan_id']))


class ScanNamingTest(Elem03Base):
    """命名：规则链 / AI 批量成功与剔除 / 不可用、异常、非法输出降级 / 批量上限。"""

    def _items(self):
        return [
            {'key': 1, 'method': 'css selector', 'value': '#a', 'tag': 'button',
             'role': '', 'text': '登录', 'tag_html': '<button id="a">登录</button>'},
            {'key': 2, 'method': 'css selector', 'value': '#b', 'tag': 'a',
             'role': 'link', 'text': '', 'tag_html': '<a href="/x" aria-label="帮助中心"></a>'},
            {'key': 3, 'method': 'css selector', 'value': '#c', 'tag': 'input',
             'role': '', 'text': '', 'tag_html': '<input name="q">'},
            {'key': 4, 'method': 'css selector', 'value': '#d', 'tag': 'div',
             'role': '', 'text': '', 'tag_html': '<div contenteditable="true"></div>'},
        ]

    def test_rule_naming_chain(self):
        with mock.patch.object(element_scan, 'get_current',
                               side_effect=RuntimeError('no ai')):
            result = element_scan.suggest_names(self._items(), '登录页')
        self.assertEqual(result['naming_source'], 'rule')
        self.assertEqual([item['name'] for item in result['items']],
                         ['按钮-登录', '链接-帮助中心', '输入框-序号3', '可编辑区-序号4'])
        self.assertTrue(all(item['selected'] for item in result['items']))

    def test_ai_names_applied_and_keep_false_dropped(self):
        provider = mock.MagicMock(name='provider')
        provider.is_available.return_value = (True, '')
        provider.generate.return_value = json.dumps([
            {'index': 0, 'name': '登录按钮', 'keep': True},
            {'index': 1, 'name': '帮助链接', 'keep': False},
        ], ensure_ascii=False)
        with mock.patch.object(element_scan, 'get_current', return_value=provider):
            result = element_scan.suggest_names(self._items(), '登录页')
        self.assertEqual(result['naming_source'], 'ai')
        # index 1 被 keep=false 剔除；index 2/3 未返回 → 规则命名混合
        self.assertEqual([item['key'] for item in result['items']], [1, 3, 4])
        self.assertEqual(result['items'][0]['name'], '登录按钮')
        self.assertEqual(result['items'][1]['name'], '输入框-序号3')
        # 逐条命名来源：AI 命中项 ai，混合项 rule（#96 同族：不让规则项被标成 AI）
        self.assertEqual(result['items'][0]['naming_source'], 'ai')
        self.assertEqual(result['items'][1]['naming_source'], 'rule')
        prompt = provider.generate.call_args[0][0]
        self.assertIn('登录页', prompt)
        self.assertEqual(provider.generate.call_count, 1)  # 单次批量调用

    def test_ai_unavailable_falls_back_to_rule(self):
        provider = mock.MagicMock(name='provider')
        provider.is_available.return_value = (False, '未配置密钥')
        with mock.patch.object(element_scan, 'get_current', return_value=provider):
            result = element_scan.suggest_names(self._items(), '登录页')
        self.assertEqual(result['naming_source'], 'rule')
        provider.generate.assert_not_called()

    def test_ai_exception_and_invalid_output_fall_back(self):
        for broken in (RuntimeError('超时'), '完全不是 JSON', '{"index": 0}'):
            provider = mock.MagicMock(name='provider')
            provider.is_available.return_value = (True, '')
            if isinstance(broken, Exception):
                provider.generate.side_effect = broken
            else:
                provider.generate.return_value = broken
            with mock.patch.object(element_scan, 'get_current', return_value=provider), \
                    self.subTest(broken=broken):
                result = element_scan.suggest_names(self._items(), '登录页')
                self.assertEqual(result['naming_source'], 'rule')
                self.assertEqual(len(result['items']), 4)

    def test_ai_slow_call_degrades_without_blocking_scan(self):
        """AI 超过 AI_NAME_TIMEOUT_SECONDS 立即降级规则命名，不拖垮整轮扫描（N-2）"""
        provider = mock.MagicMock(name='provider')
        provider.is_available.return_value = (True, '')
        provider.generate.side_effect = lambda *a, **kw: (time.sleep(1), '[]')[1]
        started = time.monotonic()
        with mock.patch.object(element_scan, 'AI_NAME_TIMEOUT_SECONDS', 0.1), \
                mock.patch.object(element_scan, 'get_current', return_value=provider):
            result = element_scan.suggest_names(self._items(), '登录页')
        elapsed = time.monotonic() - started
        self.assertEqual(result['naming_source'], 'rule')
        self.assertEqual(len(result['items']), 4)
        self.assertLess(elapsed, 0.9)

    def test_ai_prompt_budget_truncates_oversized_page(self):
        """提示词超预算时只送能装下的元素，其余规则命名（N-8）"""
        provider = mock.MagicMock(name='provider')
        provider.is_available.return_value = (True, '')
        provider.generate.return_value = json.dumps(
            [{'index': 0, 'name': 'AI登录按钮', 'keep': True}], ensure_ascii=False)
        items = [dict(item) for item in self._items()]
        with mock.patch.object(element_scan, 'AI_PROMPT_MAX_CHARS', 300), \
                mock.patch.object(element_scan, 'get_current', return_value=provider):
            result = element_scan.suggest_names(items, '登录页')
        rows = provider.generate.call_args[1]['context']['elements']
        self.assertLess(len(rows), len(items))
        self.assertGreaterEqual(len(rows), 1)
        self.assertEqual(result['items'][0]['name'], 'AI登录按钮')
        self.assertEqual(len(result['items']), len(items))

    def test_ai_illegal_name_entry_falls_back_per_item(self):
        provider = mock.MagicMock(name='provider')
        provider.is_available.return_value = (True, '')
        provider.generate.return_value = json.dumps([
            {'index': 0, 'name': '<script>x</script>', 'keep': True},
            {'index': 1, 'name': '   ', 'keep': True},
            {'index': 2, 'name': '搜索框', 'keep': True},
        ], ensure_ascii=False)
        with mock.patch.object(element_scan, 'get_current', return_value=provider):
            result = element_scan.suggest_names(self._items(), '登录页')
        self.assertEqual(result['naming_source'], 'ai')
        self.assertEqual(result['items'][0]['name'], '按钮-登录')
        self.assertEqual(result['items'][1]['name'], '链接-帮助中心')
        self.assertEqual(result['items'][2]['name'], '搜索框')

    def test_ai_skipped_when_over_batch_limit(self):
        items = [dict(item, key=index + 1) for index, item in
                 enumerate([self._items()[0]] * (element_scan.AI_NAME_LIMIT + 1))]
        provider = mock.MagicMock(name='provider')
        provider.is_available.return_value = (True, '')
        with mock.patch.object(element_scan, 'get_current', return_value=provider):
            result = element_scan.suggest_names(items, '登录页')
        self.assertEqual(result['naming_source'], 'rule')
        provider.generate.assert_not_called()
        self.assertEqual(len(result['items']), element_scan.AI_NAME_LIMIT + 1)
        names = [item['name'] for item in result['items']]
        self.assertEqual(len(names), len(set(names)))  # 规则命名同批去重后缀


class ScanStagingTest(Elem03Base):
    """暂存：GET 读取、PATCH 勾选/改名/删除、跨项目 404、已确认 400。"""

    def test_get_returns_staging_payload(self):
        scan = self._ready_scan()
        response = self.client.get(self._scan_url(scan['scan_id']))
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['status'], 'ready')
        self.assertEqual(data['page_title'], '登录页')
        self.assertEqual(data['total'], 2)
        self.assertEqual(data['items'][0]['locators'],
                         [{'method': 'xpath', 'value': '//button[@id="fm-submit"]'}])
        self.assertNotIn('created_by', data)

    def test_patch_select_rename_delete(self):
        scan = self._ready_scan()
        response = self.client.patch(self._scan_url(scan['scan_id']), {'items': [
            {'key': 1, 'selected': False, 'name': '提交按钮'},
            {'key': 2, 'deleted': True},
        ]}, format='json')
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['total'], 1)
        self.assertEqual(len(data['items']), 1)
        self.assertFalse(data['items'][0]['selected'])
        self.assertEqual(data['items'][0]['name'], '提交按钮')
        # 落暂存（跨请求可读）
        reread = self.client.get(self._scan_url(scan['scan_id'])).data['data']
        self.assertEqual(reread['total'], 1)

    def test_patch_blank_name_keeps_old(self):
        scan = self._ready_scan()
        self.client.patch(self._scan_url(scan['scan_id']),
                          {'items': [{'key': 1, 'name': '   '}]}, format='json')
        staged = element_scan.get_scan(self.project.id, scan['scan_id'])
        self.assertEqual(staged['items'][0]['name'], '按钮-登录')

    def test_patch_bad_items_type_400(self):
        scan = self._ready_scan()
        response = self.client.patch(self._scan_url(scan['scan_id']),
                                     {'items': 'oops'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_patch_non_object_body_400(self):
        scan = self._ready_scan()
        response = self.client.patch(self._scan_url(scan['scan_id']), [1, 2], format='json')
        self.assertEqual(response.status_code, 400)

    def test_cross_project_scan_404(self):
        scan = self._ready_scan()
        outsider_project = Project.objects.create(name='别的项目', owner=self.other)
        url = f'/api/v1/ui/projects/{outsider_project.id}/elements/scan/{scan["scan_id"]}/'
        self.client.force_authenticate(user=self.other)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.patch(url, {'items': []}, format='json').status_code, 404)
        self.assertEqual(self.client.post(url + 'confirm/').status_code, 404)

    def test_missing_scan_404(self):
        self.assertEqual(self.client.get(self._scan_url('nope')).status_code, 404)

    def test_patch_after_confirm_400(self):
        scan = self._ready_scan()
        confirmed = self.client.post(self._scan_url(scan['scan_id']) + 'confirm/')
        self.assertEqual(confirmed.status_code, 200)
        response = self.client.patch(self._scan_url(scan['scan_id']),
                                     {'items': [{'key': 1, 'selected': False}]}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_stale_scan_auto_failed(self):
        scan = element_scan.create_scan(self.project, self.user, SHOP_URL)
        scan['updated_at'] = (timezone.now() - timedelta(
            seconds=element_scan.SCAN_STALE_SECONDS + 10)).isoformat()
        element_scan._write(element_scan._scan_key(self.project.id, scan['scan_id']), scan)
        data = self.client.get(self._scan_url(scan['scan_id'])).data['data']
        self.assertEqual(data['status'], 'failed')
        self.assertEqual(data['error'], element_scan.SCAN_INTERRUPTED_MESSAGE)

    def test_stale_scan_releases_project_lock(self):
        """stale 置 failed 同时回收项目锁与 owner，避免重试永远 409（N-5）"""
        scan = element_scan.create_scan(self.project, self.user, SHOP_URL)
        scan['updated_at'] = (timezone.now() - timedelta(
            seconds=element_scan.SCAN_STALE_SECONDS + 10)).isoformat()
        element_scan._write(element_scan._scan_key(self.project.id, scan['scan_id']), scan)
        lock = element_scan._project_lock(self.project.id)
        lock.acquire()  # 模拟中断线程遗留的持锁状态
        element_scan._set_scan_owner(self.project.id, scan['scan_id'])
        data = self.client.get(self._scan_url(scan['scan_id'])).data['data']
        self.assertEqual(data['status'], 'failed')
        self.assertFalse(lock.locked())
        self.assertNotIn(scan['scan_id'], element_scan._scan_owner.values())


class ScanConfirmTest(Elem03Base):
    """确认入库：创建字段、严格撞库跳过、同名后缀、幂等、逐条失败隔离。"""

    def test_confirm_creates_scan_elements(self):
        scan = self._ready_scan()
        response = self.client.post(self._scan_url(scan['scan_id']) + 'confirm/')
        self.assertEqual(response.status_code, 200)
        result = response.data['data']
        self.assertEqual(len(result['created']), 2)
        self.assertEqual(result['skipped'], [])
        self.assertEqual(result['failed'], [])
        self.assertFalse(result['idempotent'])

        element = Element.objects.get(project=self.project, value='#fm-submit')
        self.assertEqual(element.name, '按钮-登录')
        self.assertEqual(element.page, '登录页')
        self.assertEqual(element.method, 'css selector')
        self.assertEqual(element.source, 'scan')
        self.assertTrue(element.auto_created)
        self.assertEqual(element.created_by_id, self.user.id)
        self.assertEqual(element.locators,
                         [{'method': 'xpath', 'value': '//button[@id="fm-submit"]'}])
        self.assertIn('fm-submit', element.tag_html)

    def test_unselected_items_skipped(self):
        items = named_items()
        items[1]['selected'] = False
        scan = self._ready_scan(items=items)
        result = self.client.post(self._scan_url(scan['scan_id']) + 'confirm/').data['data']
        self.assertEqual(len(result['created']), 1)
        self.assertEqual(Element.objects.count(), 1)

    def test_exact_locator_skipped_with_existing_reference(self):
        existing = Element.objects.create(
            project=self.project, name='库里的提交按钮',
            method='css selector', value='#fm-submit')
        scan = self._ready_scan()
        result = self.client.post(self._scan_url(scan['scan_id']) + 'confirm/').data['data']
        self.assertEqual(len(result['created']), 1)
        self.assertEqual(len(result['skipped']), 1)
        self.assertEqual(result['skipped'][0]['existing_id'], existing.id)
        self.assertEqual(result['skipped'][0]['existing_name'], '库里的提交按钮')
        self.assertFalse(Element.objects.filter(
            project=self.project, value='#fm-submit').exclude(id=existing.id).exists())

    def test_same_name_gets_suffix(self):
        Element.objects.create(project=self.project, name='按钮-登录',
                               method='css selector', value='#legacy')
        scan = self._ready_scan()
        result = self.client.post(self._scan_url(scan['scan_id']) + 'confirm/').data['data']
        names = {row['element_id']: row['name'] for row in result['created']}
        created = Element.objects.get(project=self.project, value='#fm-submit')
        self.assertEqual(created.name, '按钮-登录-2')
        self.assertEqual(names[created.id], '按钮-登录-2')

    def test_confirm_twice_is_idempotent(self):
        scan = self._ready_scan()
        first = self.client.post(self._scan_url(scan['scan_id']) + 'confirm/').data['data']
        second = self.client.post(self._scan_url(scan['scan_id']) + 'confirm/').data['data']
        self.assertFalse(first['idempotent'])
        self.assertTrue(second['idempotent'])
        self.assertEqual(first['created'], second['created'])
        self.assertEqual(Element.objects.count(), len(first['created']))
        staged = element_scan.get_scan(self.project.id, scan['scan_id'])
        self.assertEqual(staged['status'], 'confirmed')
        self.assertIsNotNone(staged['result'])

    def test_confirm_item_failure_isolated(self):
        scan = self._ready_scan()
        real_create = Element.objects.create

        def flaky_create(**kwargs):
            if kwargs.get('value') == '#fm-submit':
                raise IntegrityError('boom')
            return real_create(**kwargs)

        with mock.patch.object(Element.objects, 'create', side_effect=flaky_create):
            result = element_scan.confirm_scan(scan, self.user)
        self.assertEqual(len(result['created']), 1)
        self.assertEqual(len(result['failed']), 1)
        self.assertEqual(result['failed'][0]['key'], 1)
        self.assertTrue(Element.objects.filter(value='#fm-user').exists())

    def test_confirm_non_integrity_exception_isolated(self):
        """单条非 IntegrityError 也不得中断整批（N-7）"""
        scan = self._ready_scan()
        with mock.patch.object(Element.objects, 'create',
                               side_effect=RuntimeError('db down')):
            result = element_scan.confirm_scan(scan, self.user)
        self.assertEqual(result['created'], [])
        self.assertEqual(len(result['failed']), len(named_items()))
        self.assertTrue(all('写入异常' in row['reason'] for row in result['failed']))
        self.assertEqual(Element.objects.count(), 0)

    def test_confirm_before_ready_400(self):
        scan = element_scan.create_scan(self.project, self.user, SHOP_URL)
        response = self.client.post(self._scan_url(scan['scan_id']) + 'confirm/')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Element.objects.count(), 0)

    def test_confirm_empty_selection_returns_empty_result(self):
        items = named_items()
        for item in items:
            item['selected'] = False
        scan = self._ready_scan(items=items)
        result = self.client.post(self._scan_url(scan['scan_id']) + 'confirm/').data['data']
        self.assertEqual(result['created'], [])
        self.assertEqual(Element.objects.count(), 0)


class ScanCancelTest(Elem03Base):
    """取消：扫描中置标志并由线程丢弃、就绪删除暂存、重复取消幂等。"""

    def test_cancel_scanning_marks_flag_then_worker_discards(self):
        collected = {'page_title': '登录页', 'truncated': False, 'items': sample_items()}
        scan = element_scan.create_scan(self.project, self.user, SHOP_URL)
        response = self.client.post(self._scan_url(scan['scan_id']) + 'cancel/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['data']['cancelled'])
        staged = element_scan.get_scan(self.project.id, scan['scan_id'])
        self.assertEqual(staged['status'], 'scanning')
        self.assertTrue(staged['cancelled'])

        with mock.patch.object(element_scan, 'collect_elements', return_value=collected):
            element_scan._run_scan(
                self.project.id, scan['scan_id'],
                {'url': SHOP_URL, 'storage_state': None, 'ignore_https_errors': False})
        self.assertIsNone(element_scan.get_scan(self.project.id, scan['scan_id']))

    def test_late_write_cannot_resurrect_cancelled_staging(self):
        """取消与 ready 写回竞态：迟到写回不得复活已取消暂存（N-6）"""
        scan = element_scan.create_scan(self.project, self.user, SHOP_URL)
        scan['cancelled'] = True
        element_scan.save_scan(scan)

        late = dict(scan, status='ready', cancelled=False, items=named_items())
        saved = element_scan.save_scan(late)
        self.assertTrue(saved['cancelled'])
        self.assertEqual(saved['status'], 'scanning')
        stored = element_scan.get_scan(self.project.id, scan['scan_id'])
        self.assertTrue(stored['cancelled'])
        self.assertEqual(stored['items'], [])

    def test_cancel_during_ready_write_leaves_no_zombie_staging(self):
        """写回 ready 期间被取消：按取消口径删除暂存，不留 scanning 僵尸（N-6）"""
        collected = {'page_title': '登录页', 'truncated': False, 'items': sample_items()}
        real_save = element_scan.save_scan

        def racing_save(scan):
            if scan.get('status') == 'ready':
                current = element_scan.get_scan(self.project.id, scan['scan_id'])
                current['cancelled'] = True
                real_save(current)
            return real_save(scan)

        with mock.patch.object(element_scan, 'collect_elements', return_value=collected), \
                mock.patch.object(element_scan, 'save_scan', side_effect=racing_save):
            scan = element_scan.start_scan(self.project, self.user, SHOP_URL)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and element_scan._active_scans:
                time.sleep(0.02)
        self.assertIsNone(element_scan.get_scan(self.project.id, scan['scan_id']))

    def test_cancel_ready_discards_staging(self):
        scan = self._ready_scan()
        response = self.client.post(self._scan_url(scan['scan_id']) + 'cancel/')
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(element_scan.get_scan(self.project.id, scan['scan_id']))
        self.assertEqual(self.client.get(self._scan_url(scan['scan_id'])).status_code, 404)

    def test_repeat_cancel_idempotent(self):
        scan = self._ready_scan()
        self.assertEqual(self.client.post(self._scan_url(scan['scan_id']) + 'cancel/'
                                          ).status_code, 200)
        again = self.client.post(self._scan_url(scan['scan_id']) + 'cancel/')
        self.assertEqual(again.status_code, 200)
        self.assertTrue(again.data['data']['cancelled'])

    def test_cancel_missing_scan_idempotent(self):
        response = self.client.post(self._scan_url('nope') + 'cancel/')
        self.assertEqual(response.status_code, 200)

    def test_cancel_frees_project_lock(self):
        scan = self._ready_scan()
        self.client.post(self._scan_url(scan['scan_id']) + 'cancel/')
        collected = {'page_title': '登录页', 'truncated': False, 'items': sample_items()}
        with mock.patch.object(element_scan, 'collect_elements', return_value=collected):
            response = self.client.post(self._scan_url(), {'url': SHOP_URL}, format='json')
            self._wait_scan(response.data['data']['scan_id'])
        self.assertEqual(response.status_code, 202)

    def test_cancel_scanning_releases_lock_for_immediate_rescan(self):
        """扫描中取消：立即放锁可重扫；旧线程结束不得释放新扫描的锁（owner 校验）"""
        gate = threading.Event()
        collected = {'page_title': '登录页', 'truncated': False, 'items': sample_items()}

        def blocking(*args, **kwargs):
            gate.wait(5)
            return collected

        with mock.patch.object(element_scan, 'collect_elements', side_effect=blocking):
            scan = element_scan.start_scan(self.project, self.user, SHOP_URL)
            self.assertTrue(element_scan._project_lock(self.project.id).locked())

            self.client.post(self._scan_url(scan['scan_id']) + 'cancel/')
            self.assertFalse(element_scan._project_lock(self.project.id).locked())

            with mock.patch.object(element_scan, 'collect_elements', return_value=collected):
                again = self.client.post(self._scan_url(), {'url': SHOP_URL}, format='json')
                self.assertEqual(again.status_code, 202)
                self._wait_scan(again.data['data']['scan_id'])
                self.assertFalse(element_scan._project_lock(self.project.id).locked())

        gate.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and scan['scan_id'] in element_scan._scan_owner.values():
            time.sleep(0.02)
        self.assertFalse(element_scan._project_lock(self.project.id).locked())


class ScanStoreTest(Elem03Base):
    """存储：Redis 暂存键（fakeredis）与 Redis 不可用时的进程兜底。"""

    def test_memory_fallback_when_redis_unavailable(self):
        with mock.patch.object(redis_runtime, 'get_client') as get_client:
            scan = self._ready_scan()
            stored = element_scan.get_scan(self.project.id, scan['scan_id'])
        get_client.assert_not_called()
        self.assertEqual(stored['status'], 'ready')
        self.assertEqual(stored['total'], 2)
        element_scan.delete_scan(self.project.id, scan['scan_id'])
        self.assertIsNone(element_scan.get_scan(self.project.id, scan['scan_id']))

    def test_memory_entries_expire(self):
        scan = self._ready_scan()
        key = element_scan._scan_key(self.project.id, scan['scan_id'])
        with element_scan._MEMORY_LOCK:
            element_scan._MEMORY[key] = (time.time() - 1, scan)
        self.assertIsNone(element_scan.get_scan(self.project.id, scan['scan_id']))

    def test_redis_read_failure_degrades_to_memory(self):
        scan = self._ready_scan()
        with mock.patch.object(redis_runtime, 'is_available', return_value=True), \
                mock.patch.object(redis_runtime, 'get_client') as get_client:
            get_client.return_value.get.side_effect = ConnectionError('down')
            stored = element_scan.get_scan(self.project.id, scan['scan_id'])
            get_client.assert_called_once()
        self.assertEqual(stored['scan_id'], scan['scan_id'])


class ScanRedisStoreTest(Elem03Base):
    """Redis 路径（fakeredis 隔离实例）：键名/JSON/TTL 与跨请求读取。"""

    redis_available = True

    def test_scan_written_to_redis_with_ttl(self):
        scan = self._ready_scan()
        key = f'element_scan:{self.project.id}:{scan["scan_id"]}'
        raw = self.fake.get(key)
        self.assertIsNotNone(raw)
        stored = json.loads(raw)
        self.assertEqual(stored['status'], 'ready')
        self.assertEqual(stored['items'][0]['value'], '#fm-submit')
        ttl = self.fake.ttl(key)
        self.assertTrue(0 < ttl <= element_scan.SCAN_TTL_SECONDS)

        response = self.client.get(self._scan_url(scan['scan_id']))
        self.assertEqual(response.data['data']['total'], 2)

    def test_delete_removes_redis_key(self):
        scan = self._ready_scan()
        key = f'element_scan:{self.project.id}:{scan["scan_id"]}'
        element_scan.delete_scan(self.project.id, scan['scan_id'])
        self.assertIsNone(self.fake.get(key))
        self.assertIsNone(element_scan.get_scan(self.project.id, scan['scan_id']))

    def test_cross_project_key_namespace(self):
        scan = self._ready_scan()
        self.assertIsNone(self.fake.get(f'element_scan:999999:{scan["scan_id"]}'))


class CollectElementsUnitTest(Elem03Base):
    """采集器（mock playwright）：注入顺序、可见性白名单产出解析、标题回退。"""

    def _mock_playwright(self, raw):
        page = mock.MagicMock(name='page')
        page.evaluate.side_effect = [None, raw]
        context = mock.MagicMock(name='context')
        context.new_page.return_value = page
        browser = mock.MagicMock(name='browser')
        browser.new_context.return_value = context
        playwright = mock.MagicMock(name='playwright')
        playwright.chromium.launch.return_value = browser
        cm = mock.MagicMock(name='sync_playwright_cm')
        cm.start.return_value = playwright
        return cm, page, context, playwright

    def test_collect_parses_items_and_closes_browser(self):
        raw = {'page_title': '登录页', 'truncated': True, 'error': '',
               'items': [
                   {'method': 'css selector', 'value': '#a', 'elem_index': 0,
                    'locators': [], 'tag_html': '<button id="a">A</button>',
                    'role': '', 'text': 'A', 'tag': 'button'},
                   {'method': '', 'value': '#skip', 'tag': 'button'},
                   'not-a-dict',
               ]}
        cm, page, context, playwright = self._mock_playwright(raw)
        with mock.patch.object(element_scan, 'sync_playwright', return_value=cm):
            result = element_scan.collect_elements(
                SHOP_URL, storage_state={'cookies': []}, ignore_https_errors=True)
        self.assertEqual(result['page_title'], '登录页')
        self.assertTrue(result['truncated'])
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(result['items'][0]['key'], 1)
        page.goto.assert_called_once()
        self.assertEqual(page.evaluate.call_count, 2)
        context.close.assert_called_once()
        playwright.stop.assert_called_once()

    def test_collect_falls_back_to_host_when_title_missing(self):
        raw = {'page_title': '', 'truncated': False, 'error': '', 'items': []}
        cm, page, context, playwright = self._mock_playwright(raw)
        with mock.patch.object(element_scan, 'sync_playwright', return_value=cm):
            result = element_scan.collect_elements(SHOP_URL)
        self.assertEqual(result['page_title'], 'shop.example.com')

    def test_collect_raises_when_selector_chain_missing(self):
        raw = {'page_title': '', 'truncated': False, 'error': 'selector_chain', 'items': []}
        cm, page, context, playwright = self._mock_playwright(raw)
        with mock.patch.object(element_scan, 'sync_playwright', return_value=cm):
            with self.assertRaises(RuntimeError):
                element_scan.collect_elements(SHOP_URL)

    def test_collect_rejects_expired_login_state(self):
        """AC 边界 1：带登录态访问受保护页被重定向回登录页 → 采集失败"""
        raw = {'page_title': '登录页', 'truncated': False, 'error': '', 'items': []}
        cm, page, context, playwright = self._mock_playwright(raw)
        with mock.patch.object(element_scan, 'sync_playwright', return_value=cm), \
                mock.patch.object(element_scan, '_login_expired', return_value=True):
            with self.assertRaises(RuntimeError) as ctx:
                element_scan.collect_elements(
                    'https://shop.example.com/portal', storage_state={'cookies': []})
        self.assertIn('登录态已失效', str(ctx.exception))
        context.close.assert_called_once()

    def test_login_page_target_with_profile_is_allowed(self):
        """N-4：目标本身就是登录路由（选登录态建登录表单）不得判失效"""
        raw = {'page_title': '登录页', 'truncated': False, 'error': '', 'items': []}
        cm, page, context, playwright = self._mock_playwright(raw)
        with mock.patch.object(element_scan, 'sync_playwright', return_value=cm), \
                mock.patch.object(element_scan, '_login_expired', return_value=True):
            result = element_scan.collect_elements(
                SHOP_URL, storage_state={'cookies': []})
        self.assertEqual(result['page_title'], '登录页')
        context.close.assert_called_once()

    def test_login_expired_helper_waits_then_rechecks(self):
        page = mock.MagicMock()
        page.url = 'https://shop.example.com/login'
        with mock.patch.object(element_scan, '_looks_like_login_page',
                               side_effect=[True, False]), \
                mock.patch.object(element_scan, '_wait_login_redirect',
                                  return_value=True) as wait:
            self.assertFalse(element_scan._login_expired(page))
        wait.assert_called_once()


# ---------------- 真机（默认 skip） ----------------

_RUN_INTEGRATION = os.environ.get('RUN_ELEMENT_SCAN_INTEGRATION') == '1'
_PUBLIC_DIR = Path(settings.BASE_DIR).parent / 'frontend' / 'public'


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def _serve(directory):
    """本地静态服务（127.0.0.1 随机端口），返回 (server, thread, base_url)。"""
    handler = partial(_QuietHandler, directory=str(directory))
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True,
                              name='element-scan-http')
    thread.start()
    return server, thread, f'http://127.0.0.1:{server.server_address[1]}'


@skipUnless(_RUN_INTEGRATION, '真机扫描用例默认跳过（RUN_ELEMENT_SCAN_INTEGRATION=1 开启）')
class ElementScanIntegrationTest(SimpleTestCase):
    """events-demo.html 实跑：定位链注入生效、隐藏/非交互元素不入库。"""

    HIDDEN_PAGE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><title>隐藏元素对照页</title></head>
<body>
  <button id="visible-btn">可见按钮</button>
  <a id="visible-link" href="#">可见链接</a>
  <button id="hidden-display" style="display:none">display none</button>
  <button id="hidden-visibility" style="visibility:hidden">visibility hidden</button>
  <div style="display:none"><button id="hidden-wrapper">父级隐藏</button></div>
  <input id="hidden-input" style="display:none">
  <span id="not-interactive">非白名单元素</span>
</body></html>
"""

    def test_collect_real_events_demo_page(self):
        self.assertTrue(_PUBLIC_DIR.exists(), f'演示页目录不存在: {_PUBLIC_DIR}')
        server, thread, base = _serve(_PUBLIC_DIR)
        try:
            result = element_scan.collect_elements(f'{base}/events-demo.html')
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        values = [item['value'] for item in result['items']]
        self.assertIn('事件面录制演示页（US-RECORD-04）', result['page_title'])
        for expected in ('#fm-submit', '#fm-user', '#del-btn', '#alert-btn'):
            self.assertIn(expected, values)
        # 非白名单 span 不采集
        self.assertNotIn('#tree-root', values)
        submit = next(item for item in result['items'] if item['value'] == '#fm-submit')
        self.assertEqual(submit['tag'], 'button')
        self.assertTrue(submit['locators'])          # generateCandidates 生效
        self.assertIn('fm-submit', submit['tag_html'])  # outerHTML 快照
        self.assertFalse(result['truncated'])
        # 定位唯一（按 method+value 去重）
        self.assertEqual(len(values), len(set(values)))

    def test_collect_skips_hidden_elements(self):
        tmpdir = tempfile.mkdtemp(prefix='uitest_elem03_page_')
        try:
            (Path(tmpdir) / 'hidden.html').write_text(
                self.HIDDEN_PAGE, encoding='utf-8')
            server, thread, base = _serve(tmpdir)
            try:
                result = element_scan.collect_elements(f'{base}/hidden.html')
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

        values = [item['value'] for item in result['items']]
        self.assertIn('#visible-btn', values)
        self.assertIn('#visible-link', values)
        for hidden in ('#hidden-display', '#hidden-visibility', '#hidden-wrapper',
                       '#hidden-input', '#not-interactive'):
            self.assertNotIn(hidden, values)
        self.assertEqual(result['page_title'], '隐藏元素对照页')

    def test_collect_caps_items_at_limit(self):
        total = element_scan.SCAN_MAX_ITEMS + 5
        buttons = ''.join(f'<button id="b{i}">B{i}</button>' for i in range(total))
        tmpdir = tempfile.mkdtemp(prefix='uitest_elem03_page_')
        try:
            (Path(tmpdir) / 'many.html').write_text(
                f'<!DOCTYPE html><html><head><title>大量元素</title></head>'
                f'<body>{buttons}</body></html>', encoding='utf-8')
            server, thread, base = _serve(tmpdir)
            try:
                result = element_scan.collect_elements(f'{base}/many.html')
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

        self.assertEqual(len(result['items']), element_scan.SCAN_MAX_ITEMS)
        self.assertTrue(result['truncated'])
        self.assertEqual(result['items'][0]['value'], '#b0')
