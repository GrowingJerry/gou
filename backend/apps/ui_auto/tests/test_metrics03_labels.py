"""US-METRICS-03 服务端中文化测试：enrich_steps / 时间线 / 试跑 / Word / 映射端点。"""
import json
import shutil
import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase, SimpleTestCase, override_settings
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.core.token_service import generate_token
from apps.ui_auto.models import Element, TestCase as UiTestCase, TestReport
from apps.ui_auto.services.report_labels import enrich_steps


def _step(seq, action='click', target='#btn', result='成功', ok=True,
          element_name='', value=''):
    step = {'seq': seq, 'action': action, 'target': target, 'result': result,
            'ok': ok, 'screenshot': '', 'time': f'10:00:{seq:02d}'}
    if element_name:
        step['element_name'] = element_name
    if value:
        step['value'] = value
    return step


class LabelBase(TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix='uitest_metrics03_')
        self._override = override_settings(
            BASE_DIR=Path(self._tmp), REPORT_ROOT=Path(self._tmp) / 'reports')
        self._override.enable()
        self.user = User.objects.create_user(username='metrics03', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='C',
                                              created_by=self.user)
        self.report = TestReport.objects.create(
            project=self.project, case=self.case, status='success',
            total=1, passed=1, failed=0)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def tearDown(self):
        self._override.disable()
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _run_dir(self, report_id=None):
        return (Path(settings.BASE_DIR) / 'client_runtime' / 'reports'
                / f'run_{report_id or self.report.id}')

    def _write_steps(self, records):
        run_dir = self._run_dir()
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / 'steps.jsonl').write_text(
            '\n'.join(json.dumps(r, ensure_ascii=False) for r in records),
            encoding='utf-8')


class EnrichStepsTest(LabelBase):
    def test_prefers_client_element_name(self):
        steps = enrich_steps(self.project.id, [_step(1, element_name='登录按钮')])
        self.assertEqual(steps[0]['action_label'], '点击「登录按钮」')

    def test_inline_step_uses_locator_summary_not_element_library(self):
        """服务端不按定位值回查元素名：避免 Web 与离线 HTML 文案漂移（AC-5）。"""
        Element.objects.create(project=self.project, name='提交按钮',
                               method='css selector', value='#submit')
        steps = enrich_steps(self.project.id, [
            _step(1, target='css selector=#submit'),
            _step(2, action='assert_visible', target='css selector=#submit'),
        ])
        self.assertEqual(steps[0]['action_label'], '点击「#submit」')
        self.assertEqual(steps[1]['action_label'], '断言「#submit」可见')

    def test_input_value_from_masked_result(self):
        steps = enrich_steps(self.project.id, [
            _step(1, action='input', target='css selector=#pwd', result='成功「***」'),
        ])
        self.assertEqual(steps[0]['action_label'], '在「#pwd」输入「***」')

    def test_playwright_fill_action_alias(self):
        """客户端 _LoggingLocator 记录名是 fill（非 input），句式必须收敛。"""
        steps = enrich_steps(self.project.id, [
            _step(1, action='fill', target='css selector=#pwd', result='成功「***」',
                  element_name='密码输入框'),
        ])
        self.assertEqual(steps[0]['action_label'], '在「密码输入框」输入「***」')

    def test_unknown_action_keeps_original_and_empty_list(self):
        steps = enrich_steps(self.project.id, [_step(1, action='custom_action')])
        self.assertEqual(steps[0]['action_label'], 'custom_action')
        self.assertEqual(enrich_steps(self.project.id, []), [])

    def test_key_press_keeps_key_name(self):
        """容错包装行结果只有「成功（第 N 次尝试）」，键名靠 value 带出。"""
        steps = enrich_steps(self.project.id, [
            _step(1, action='key_press', target='焦点 css selector=#pwd',
                  result='成功（第 1 次尝试）', value='Tab'),
        ])
        self.assertEqual(steps[0]['action_label'], '按键「Tab」')

    def test_assert_text_keeps_expectation(self):
        steps = enrich_steps(self.project.id, [
            _step(1, action='assert_text', target='css selector=.title',
                  result='成功（第 1 次尝试）', value='欢迎'),
        ])
        self.assertEqual(steps[0]['action_label'], '断言「.title」文本包含「欢迎」')


class ThreeFaceConsistencyTest(LabelBase):
    """AC-5：客户端 HTML 操作列 == 服务端 action_label（同一步骤数据逐字比对）。

    三面共用 ``step_labels.label_for_step``，本测试守的是「接线」——HTML 渲染有没有把
    元素名/展示值带进句式和 jsonl，服务端有没有另写一套上下文规则。
    """

    def test_html_operation_column_equals_server_labels(self):
        import re
        from client_runtime.public.html_runner import HTMLReportGenerator

        steps = [
            _step(1, action='open', target='https://e.com/login', result='打开成功'),
            _step(2, target='#login', element_name='登录按钮'),
            _step(3, action='key_press', target='焦点 css selector=#pwd',
                  result='成功（第 1 次尝试）', value='Tab'),
            _step(4, action='assert_text', target='css selector=.title',
                  result='成功（第 1 次尝试）', value='欢迎'),
            _step(5, action='input', target='css selector=#pwd', result='成功「***」'),
            _step(6, action='assert_visible', target='css selector=#ok',
                  element_name='提交按钮'),
        ]
        server_labels = [s['action_label'] for s in enrich_steps(self.project.id, steps)]

        generator = HTMLReportGenerator(report_dir=str(Path(self._tmp) / 'html'))
        for step in steps:
            generator.add_step(step['action'], step['target'], step['result'],
                               element_name=step.get('element_name', ''),
                               value=step.get('value', ''))
        html_text = Path(generator.generate('C', 6, 6, 0)).read_text(encoding='utf-8')
        cells = re.findall(r'<td>(.*?)</td>', html_text)
        # 每行 5 个单元格：时间 / 操作 / 目标 / 结果 / 截图
        self.assertEqual(cells[1::5], server_labels)


class ClientPackageExcludeTest(SimpleTestCase):
    def test_step_labels_cache_never_packed_into_client_zip(self):
        """缓存带旧词条被打包 → 新客户端开机即被钉死（US-METRICS-03 高风险项）。"""
        from apps.ui_auto.views import _is_excluded
        self.assertTrue(_is_excluded(Path('client_runtime/.step_labels_cache.json')))
        self.assertFalse(_is_excluded(Path('client_runtime/public/tools.py')))


class TimelineLabelTest(LabelBase):
    def test_timeline_carries_action_label(self):
        self._write_steps([
            _step(1, action='open', target='https://e.com', result='打开成功'),
            _step(2, target='#login', element_name='登录按钮'),
        ])
        data = self.client.get(
            f'/api/v1/ui/reports/{self.report.id}/timeline/').json()['data']
        self.assertEqual(data['steps'][0]['action_label'], '打开页面 https://e.com')
        self.assertEqual(data['steps'][1]['action_label'], '点击「登录按钮」')


class DryRunLabelTest(LabelBase):
    def test_dry_run_carries_action_label(self):
        self.case.is_temp = True
        self.case.save(update_fields=['is_temp'])
        self._write_steps([_step(1, target='#btn', element_name='提交')])
        data = self.client.get(
            f'/api/v1/ui/dry-runs/{self.report.id}/').json()['data']
        self.assertEqual(data['steps'][0]['action_label'], '点击「提交」')


class LabelsEndpointTest(LabelBase):
    def test_returns_payload_with_token(self):
        token = generate_token(self.project.id, subsystem='ui')
        client = APIClient()
        client.defaults['HTTP_X_CLIENT_TOKEN'] = token
        response = client.get('/api/v1/ui/client/step-labels/')
        self.assertEqual(response.status_code, 200)
        data = response.json()['data']
        self.assertTrue(data['version'])
        self.assertEqual(data['labels']['click'], '点击')

    def test_missing_token_401(self):
        response = APIClient().get('/api/v1/ui/client/step-labels/')
        self.assertEqual(response.status_code, 401)


class WordLabelTest(LabelBase):
    REPORT_HTML = '''<html><body><table>
<tr><th>时间</th><th>操作</th><th>目标</th><th>结果</th><th>截图</th></tr>
<tr><td>10:00:01</td><td>click</td><td>#login</td><td>成功</td><td>-</td></tr>
</table></body></html>'''

    def test_word_overrides_action_column_with_step_labels(self):
        project_dir = Path(settings.REPORT_ROOT) / f'project_{self.project.id}'
        project_dir.mkdir(parents=True, exist_ok=True)
        html_file = project_dir / 'report.html'
        html_file.write_text(self.REPORT_HTML, encoding='utf-8')
        self.report.html_path = f'project_{self.project.id}/report.html'
        self.report.save(update_fields=['html_path'])
        self._write_steps([_step(1, target='#login', element_name='登录按钮')])

        response = self.client.get(f'/api/v1/ui/reports/{self.report.id}/export/')
        self.assertEqual(response.status_code, 200)
        from io import BytesIO
        from docx import Document
        doc = Document(BytesIO(b''.join(response.streaming_content)))
        operation = doc.tables[1].rows[1].cells[1].text
        self.assertEqual(operation, '点击「登录按钮」')
        # AC-5：Word 与时间线同一口径（三面收敛）
        timeline_label = self.client.get(
            f'/api/v1/ui/reports/{self.report.id}/timeline/'
        ).json()['data']['steps'][0]['action_label']
        self.assertEqual(operation, timeline_label)
