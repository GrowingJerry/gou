"""US-REPORT-01 报告时间线回看 + 步骤截图服务测试。

覆盖：timeline 端点（正常步骤流/半行与坏行容错/缺文件 has_trace=false/0 条降级/404/403）、
截图服务端点（200+Content-Type/含 .. 或路径分隔符 400/越界真实路径 404/不存在 404/403/404）。

落盘造数口径：视图按 settings.BASE_DIR/client_runtime/reports/run_<report_id>/ 读盘，
本文件通过 TempBaseDirMixin 把 BASE_DIR 指向临时目录造数，不写仓库、不与并发批次/真实 run 目录碰撞。
"""
import base64
import json
import os
import shutil
import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate


class TempBaseDirMixin:
    """把 settings.BASE_DIR 指向临时目录：视图按 BASE_DIR 拼 run 目录，测试不得写仓库，
    并发批次之间也不得共享同一 run_<id> 目录（曾因残留目录触发「先人工清理」硬失败）。"""

    @classmethod
    def setUpClass(cls):
        cls._tmp_base = tempfile.mkdtemp(prefix='report01-')
        cls._base_override = override_settings(BASE_DIR=cls._tmp_base)
        cls._base_override.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls._base_override.disable()
        shutil.rmtree(cls._tmp_base, ignore_errors=True)

from apps.core.models import Project
from apps.ui_auto import views
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport

# 1px PNG 真实字节（验证字节透传与 Content-Type）
PNG_BYTES = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk'
    'YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==')


def _step(seq, action='click', target='#btn', result='成功', ok=True, screenshot='',
          time='10:00:01'):
    """对齐 html_runner._append_step_jsonl 的记录结构。"""
    return {'seq': seq, 'action': action, 'target': target, 'result': result,
            'ok': ok, 'screenshot': screenshot, 'time': time}


class ReportTimelineTest(TempBaseDirMixin, TestCase):
    """GET /ui/reports/<id>/timeline/"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='C',
                                              created_by=self.user)
        self.report = TestReport.objects.create(
            project=self.project, case=self.case, host='https://e.com',
            status='success', total=2, passed=2, failed=0)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.url = f'/api/v1/ui/reports/{self.report.id}/timeline/'
        self.run_dir = (Path(settings.BASE_DIR) / 'client_runtime' / 'reports'
                        / f'run_{self.report.id}')
        # 防呆：真实位置已存在同名目录时硬失败（避免误写/误删历史数据）
        self.assertFalse(self.run_dir.exists(), f'{self.run_dir} 已存在，先人工清理')

    def tearDown(self):
        shutil.rmtree(self.run_dir, ignore_errors=True)

    def _write_jsonl_text(self, text):
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / 'steps.jsonl').write_text(text, encoding='utf-8')

    def test_timeline_success(self):
        """正常步骤流：has_trace=true，steps 为 jsonl 原样行（含 screenshot 路径透传）"""
        records = [
            _step(1, action='open', target='https://e.com', result='打开成功',
                  screenshot=''),
            _step(2, action='click', target='css selector=#su', result='失败：超时',
                  ok=False,
                  screenshot=str(self.run_dir / 'screenshots' / 'step_1.png')),
        ]
        self._write_jsonl_text(''.join(json.dumps(r, ensure_ascii=False) + '\n'
                                       for r in records))
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertTrue(data['has_trace'])
        # US-METRICS-03：响应新增 action_label；US-ELEM-04：新增 locator_desc；
        # 其余字段仍为 jsonl 原样
        bare = [{k: v for k, v in step.items()
                 if k not in ('action_label', 'locator_desc')}
                for step in data['steps']]
        self.assertEqual(bare, records)
        self.assertEqual(data['steps'][0]['action_label'], '打开页面 https://e.com')
        self.assertEqual(data['steps'][1]['action_label'], '点击「#su」')
        # locator_desc：URL 无定位语义降级「自定义定位」；css selector=#su 规则化
        self.assertEqual(data['steps'][0]['locator_desc'], '自定义定位')
        self.assertEqual(data['steps'][1]['locator_desc'], 'ID「su」')

    def test_timeline_half_line_and_bad_line_skipped(self):
        """末尾半行（进行中写入）与中间坏行跳过，有效行保留"""
        good = _step(1)
        self._write_jsonl_text(
            json.dumps(good, ensure_ascii=False) + '\n'
            + '{"seq": 2, "action": "cl'  # 半行：截断的 JSON，无换行结尾
        )
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertTrue(data['has_trace'])
        self.assertEqual([{k: v for k, v in step.items()
                           if k not in ('action_label', 'locator_desc')}
                          for step in data['steps']], [good])
        self.assertEqual(data['steps'][0]['action_label'], '点击「#btn」')
        self.assertEqual(data['steps'][0]['locator_desc'], 'ID「btn」')

        # 中间夹坏行 + 空行
        good2 = _step(2, action='input')
        self._write_jsonl_text(
            json.dumps(good, ensure_ascii=False) + '\n'
            + 'not a json\n\n'
            + json.dumps(good2, ensure_ascii=False) + '\n'
        )
        response = self.client.get(self.url)
        self.assertEqual(
            [{k: v for k, v in step.items()
              if k not in ('action_label', 'locator_desc')}
             for step in response.data['data']['steps']], [good, good2])

    def test_timeline_missing_file_has_trace_false(self):
        """steps.jsonl 不存在 → has_trace=false + 空 steps（不报错）"""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertFalse(data['has_trace'])
        self.assertEqual(data['steps'], [])

    def test_timeline_zero_steps_degrades(self):
        """文件存在但解析后 0 条（全坏行/仅空行）→ has_trace=false 降级"""
        self._write_jsonl_text('\nnot a json\n')
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertFalse(data['has_trace'])
        self.assertEqual(data['steps'], [])

    def test_timeline_report_not_found_404(self):
        """报告不存在 → 404"""
        response = self.client.get('/api/v1/ui/reports/999999/timeline/')
        self.assertEqual(response.status_code, 404)

    def test_timeline_other_user_403(self):
        """非项目成员 → 403"""
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)


class ReportRunScreenshotTest(TempBaseDirMixin, TestCase):
    """GET /ui/reports/<id>/screenshots/<filename>"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='C',
                                              created_by=self.user)
        self.report = TestReport.objects.create(
            project=self.project, case=self.case, host='https://e.com',
            status='success', total=2, passed=2, failed=0)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.run_dir = (Path(settings.BASE_DIR) / 'client_runtime' / 'reports'
                        / f'run_{self.report.id}')
        # 防呆：真实位置已存在同名目录时硬失败（避免误写/误删历史数据）
        self.assertFalse(self.run_dir.exists(), f'{self.run_dir} 已存在，先人工清理')

    def tearDown(self):
        shutil.rmtree(self.run_dir, ignore_errors=True)

    def _url(self, filename):
        return f'/api/v1/ui/reports/{self.report.id}/screenshots/{filename}'

    def _make_shot(self, name='step_a.png', content=PNG_BYTES):
        shot_dir = self.run_dir / 'screenshots'
        shot_dir.mkdir(parents=True, exist_ok=True)
        (shot_dir / name).write_bytes(content)
        return shot_dir

    def test_screenshot_success(self):
        """正常返回：200 + Content-Type image/png + 字节原样透传"""
        self._make_shot()
        response = self.client.get(self._url('step_a.png'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertEqual(b''.join(response.streaming_content), PNG_BYTES)

    def test_screenshot_dotdot_400(self):
        """filename 含 .. → 400（URL 层可达的纯 `..` 段）"""
        self._make_shot()
        response = self.client.get(self._url('..'))
        self.assertEqual(response.status_code, 400)

    def test_screenshot_separator_and_dotdot_400(self):
        """含路径分隔符（/ 或 \\）或 .. 的 filename → 400。

        前向 / 会被 URL 路由切分（<str:filename> 不匹配、HTTP 层 404），
        故用 RequestFactory 直调视图覆盖全部分隔符形态。
        """
        self._make_shot()
        factory = APIRequestFactory()
        for bad in ('sub/evil.png', 'sub\\evil.png', '..', '../steps.jsonl',
                    '..\\steps.jsonl'):
            request = factory.get(self._url('x.png'))
            force_authenticate(request, user=self.user)
            response = views.report_run_screenshot(
                request, report_id=self.report.id, filename=bad)
            self.assertEqual(response.status_code, 400, bad)

    def test_screenshot_outside_traversal_404(self):
        """软链指向 screenshots/ 之外的真实文件 → 真实路径越界 → 404。

        Windows 无软链权限（非开发者模式）时跳过。
        """
        outside = self.run_dir / 'secret.png'  # run 根目录（screenshots 之外）
        self.run_dir.mkdir(parents=True, exist_ok=True)
        outside.write_bytes(PNG_BYTES)
        shot_dir = self._make_shot()
        try:
            os.symlink(outside, shot_dir / 'evil.png')
        except (OSError, NotImplementedError):
            self.skipTest('当前环境无创建软链权限')
        response = self.client.get(self._url('evil.png'))
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(PNG_BYTES, b''.join(response.streaming_content)
                         if response.streaming else response.content)

    def test_screenshot_not_found_404(self):
        """文件不存在（含 screenshots 目录未生成）→ 404"""
        self._make_shot()
        response = self.client.get(self._url('no_such.png'))
        self.assertEqual(response.status_code, 404)
        # 目录都未生成
        shutil.rmtree(self.run_dir)
        response = self.client.get(self._url('step_a.png'))
        self.assertEqual(response.status_code, 404)

    def test_screenshot_report_not_found_404(self):
        """报告不存在 → 404"""
        response = self.client.get('/api/v1/ui/reports/999999/screenshots/a.png')
        self.assertEqual(response.status_code, 404)

    def test_screenshot_other_user_403(self):
        """非项目成员 → 403（即使文件真实存在）"""
        self._make_shot()
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self._url('step_a.png'))
        self.assertEqual(response.status_code, 403)


class ReportHtmlScreenshotZoomTest(TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='report-html-zoom-')
        self.override = override_settings(REPORT_ROOT=self.root)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.user = User.objects.create_user(username='zoom-user', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='C', created_by=self.user)
        self.report = TestReport.objects.create(
            project=self.project, case=self.case, host='https://e.com', html_path='report.html')
        Path(self.root, 'report.html').write_text(
            '<!DOCTYPE html><html><head></head><body><h2>执行步骤</h2>'
            '<table><tr><td><img src="data:image/png;base64,AA==" /></td></tr></table>'
            '</body></html>', encoding='utf-8')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_existing_html_gets_css_zoom_without_duplicating_image(self):
        response = self.client.get(f'/api/v1/ui/reports/{self.report.id}/html/')
        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')
        self.assertIn('report-shot-zoom', content)
        self.assertIn('href="#report-step-shot-1"', content)
        self.assertIn('report-shot-close', content)
        self.assertIn('position:fixed', content)
        self.assertEqual(content.count('data:image/png;base64,AA=='), 1)
        self.assertNotIn('<script', content)
        self.assertEqual(response['Content-Security-Policy'], 'sandbox allow-same-origin')
