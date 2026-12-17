"""US-METRICS-02 #91-C：截图同画面分组（时间线/试跑端点）测试。

纯函数规则在客户端 `public/tests/test_shots_group.py` 覆盖（三面共用同一实现），
本文件验证两个服务端消费面的响应标记与向后兼容。
"""
import json
import shutil
import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport

PNG_A = b'\x89PNG\r\n\x1a\n same-frame'
PNG_B = b'\x89PNG\r\n\x1a\n other-frame'


def _step(seq, result='成功', screenshot='', ok=True):
    return {'seq': seq, 'action': 'click', 'target': f'#t{seq}', 'result': result,
            'ok': ok, 'screenshot': screenshot, 'time': f'10:00:{seq:02d}'}


class ShotGroupEndpointBase(TestCase):
    """BASE_DIR 重定向到临时目录（AGENTS.md §3：测试不得写仓库运行目录）。"""

    def setUp(self):
        self._tmp_root = tempfile.mkdtemp(prefix='uitest_metrics02_')
        self._override = override_settings(BASE_DIR=Path(self._tmp_root))
        self._override.enable()
        self.user = User.objects.create_user(username='metrics02', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='C',
                                              created_by=self.user)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.run_dir = None

    def _init_run_dir(self, report_id):
        self.run_dir = (Path(settings.BASE_DIR) / 'client_runtime' / 'reports'
                        / f'run_{report_id}')
        self.assertFalse(self.run_dir.exists(), f'{self.run_dir} 已存在，先人工清理')

    def tearDown(self):
        self._override.disable()
        shutil.rmtree(self._tmp_root, ignore_errors=True)

    def _write_steps(self, records):
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / 'steps.jsonl').write_text(
            '\n'.join(json.dumps(r, ensure_ascii=False) for r in records),
            encoding='utf-8')

    def _shot(self, name, data):
        self.run_dir.mkdir(parents=True, exist_ok=True)
        path = self.run_dir / name
        path.write_bytes(data)
        return str(path)


class ReportTimelineGroupTest(ShotGroupEndpointBase):
    def setUp(self):
        super().setUp()
        self.report = TestReport.objects.create(
            project=self.project, case=self.case, status='success',
            total=10, passed=9, failed=1)
        self._init_run_dir(self.report.id)

    def _url(self):
        return f'/api/v1/ui/reports/{self.report.id}/timeline/'

    def test_anchor_two_groups_failure_standalone(self):
        """#91 验收锚：7 成功同画面 + 1 失败 + 2 成功异画面 → 2 组、失败行独立。"""
        same = self._shot('a.png', PNG_A)
        other = self._shot('b.png', PNG_B)
        records = [_step(i, screenshot=same) for i in range(1, 8)]
        records.append(_step(8, result='失败：找不到元素', screenshot=same, ok=False))
        records += [_step(9, screenshot=other), _step(10, screenshot=other)]
        self._write_steps(records)

        steps = self.client.get(self._url()).json()['data']['steps']
        self.assertEqual(steps[0]['group'], {'head': True, 'size': 7, 'start': 1, 'end': 7})
        self.assertNotIn('group', steps[7])  # 失败行永不携带
        self.assertEqual(steps[8]['group'], {'head': True, 'size': 2, 'start': 9, 'end': 10})
        heads = [s for s in steps if (s.get('group') or {}).get('head')]
        self.assertEqual(len(heads), 2)

    def test_all_unique_no_group_field(self):
        """全异图 run：响应与旧结构一致（无任何 group 字段）。"""
        records = [_step(1, screenshot=self._shot('u1.png', PNG_A)),
                   _step(2, screenshot=self._shot('u2.png', PNG_B)),
                   _step(3, screenshot=self._shot('u3.png', PNG_A + b'x'))]
        self._write_steps(records)
        steps = self.client.get(self._url()).json()['data']['steps']
        self.assertTrue(all('group' not in step for step in steps))

    def test_missing_screenshot_file_treated_as_no_image(self):
        """截图文件丢失 → 按无图处理，不断组也不判同。"""
        good = self._shot('ok.png', PNG_A)
        records = [_step(1, screenshot=good),
                   _step(2, screenshot=str(self.run_dir / 'gone.png')),
                   _step(3, screenshot='')]
        self._write_steps(records)
        steps = self.client.get(self._url()).json()['data']['steps']
        self.assertTrue(all('group' not in step for step in steps))


class DryRunGroupTest(ShotGroupEndpointBase):
    def setUp(self):
        super().setUp()
        self.case.is_temp = True
        self.case.save(update_fields=['is_temp'])
        self.report = TestReport.objects.create(
            project=self.project, case=self.case, status='success',
            total=3, passed=3, failed=0)
        self._init_run_dir(self.report.id)

    def test_dry_run_steps_carry_group_marks(self):
        same = self._shot('d.png', PNG_A)
        self._write_steps([_step(1, screenshot=same), _step(2, screenshot=same),
                           _step(3, screenshot=same)])
        data = self.client.get(f'/api/v1/ui/dry-runs/{self.report.id}/').json()['data']
        self.assertEqual(data['steps'][0]['group'],
                         {'head': True, 'size': 3, 'start': 1, 'end': 3})
        self.assertFalse(data['steps'][1]['group']['head'])
