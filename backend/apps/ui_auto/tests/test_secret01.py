"""US-SECRET-01 敏感值生命周期测试。

覆盖：secrets 字段/序列化仅键名、保存期占位符替换（行模式+值兜底）、
save-as-case/apply 叠加 secrets、客户端下发端点（401/403/404/200）。
"""
import hashlib
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import ApiToken, Project
from apps.ui_auto.models import RecordSession, RecordStep, TestCase as UiTestCase
from apps.ui_auto.services.secrets import (
    apply_secret_placeholders, sanitize_secrets,
)

SCRIPT_WITH_SENSITIVE = (
    'def run(page, client=None):\n'
    "    find_element(page, {'method': 'css selector', 'value': '#u'}).fill('admin')\n"
    "    find_element(page, {'method': 'css selector', 'value': '#p'}).fill('***')  # TODO: 录制时已脱敏（掩码为 ***），请手工填入真实密码\n"
    '    return True\n'
)


class SanitizeSecretsTest(TestCase):
    """请求体 secrets 归一化。"""

    def test_non_dict_returns_empty(self):
        self.assertEqual(sanitize_secrets('x'), {})
        self.assertEqual(sanitize_secrets(None), {})
        self.assertEqual(sanitize_secrets([1]), {})

    def test_key_sanitized_and_empty_dropped(self):
        out = sanitize_secrets({'登录密码': ' abc ', 'bad:key': 'v', '': 'v', 'k': '  '})
        # 冒号剔除后成合法键 badkey；空键丢弃；空值丢弃；值去空白
        self.assertEqual(out, {'登录密码': 'abc', 'badkey': 'v'})

    def test_colon_brace_stripped_from_key(self):
        out = sanitize_secrets({'a:b{c}': 'v'})
        self.assertEqual(out, {'abc': 'v'})


class ApplyPlaceholdersTest(TestCase):
    """保存期权威替换（BR-2 不落明文）。"""

    def test_sensitive_line_replaced_with_placeholder(self):
        out = apply_secret_placeholders(SCRIPT_WITH_SENSITIVE, {'登录密码': 'Admin@123456'})
        self.assertIn("{{SECRET:登录密码}}", out)
        self.assertNotIn("'***'", out.split('请手工填入')[0])  # 敏感行值已是占位符
        # 普通行不动
        self.assertIn(".fill('admin')", out)

    def test_value_fallback_replaces_anywhere(self):
        """真实值出现在未标记位置（用户手填）也一并清除。"""
        script = SCRIPT_WITH_SENSITIVE + "    # 备注: Admin@123456\n"
        out = apply_secret_placeholders(script, {'登录密码': 'Admin@123456'})
        self.assertNotIn('Admin@123456', out)

    def test_empty_secrets_keeps_masked_form(self):
        """AC-1：未填密码 → *** + TODO 原样保留。"""
        out = apply_secret_placeholders(SCRIPT_WITH_SENSITIVE, {})
        self.assertEqual(out, SCRIPT_WITH_SENSITIVE)

    def test_placeholder_form_is_valid_python(self):
        import ast
        out = apply_secret_placeholders(SCRIPT_WITH_SENSITIVE, {'登录密码': 'Admin@123456'})
        ast.parse(out)  # 不抛即通过


class SaveEndpointSecretsTest(TestCase):
    """save-as-case / apply 叠加 secrets（BR-2/BR-8）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='登录录制', host='https://e.com',
            status='stopped', mode='manual', created_by=self.user)
        RecordStep.objects.create(session=self.session, seq=1, action='open',
                                  value='https://e.com')
        self.case_dir = Path(settings.CLIENT_ROOT) / f'client_{self.project.id}' / 'cases'
        self.save_url = f'/api/v1/ui/record-sessions/{self.session.id}/save-as-case/'

    def tearDown(self):
        if self.case_dir.exists():
            for f in self.case_dir.glob('recorded_*.py'):
                f.unlink(missing_ok=True)

    def test_save_as_case_with_secrets(self):
        """敏感行写占位符落盘 + secrets 入库 + 响应/详情不含值"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.save_url, {
            'name': '登录用例',
            'script': SCRIPT_WITH_SENSITIVE,
            'secrets': {'登录密码': 'Admin@123456'},
        }, format='json')
        self.assertEqual(response.status_code, 200)
        case = UiTestCase.objects.get(name='登录用例')
        # 磁盘脚本：占位符形态、无明文
        text = (self.case_dir / case.script_name).read_text(encoding='utf-8')
        self.assertIn('{{SECRET:登录密码}}', text)
        self.assertNotIn('Admin@123456', text)
        # secrets 入库
        self.assertEqual(case.secrets, {'登录密码': 'Admin@123456'})
        # 保存响应不含值
        self.assertNotIn('Admin@123456', str(response.data))
        # 用例详情/列表：仅键名（BR-2 序列化剔除值）
        detail = self.client.get(f'/api/v1/ui/projects/{self.project.id}/cases/')
        row = detail.data['data']['results'][0]
        self.assertEqual(row['secret_keys'], ['登录密码'])
        self.assertNotIn('Admin@123456', str(detail.data))

    def test_save_as_case_without_secrets_keeps_masked(self):
        """AC-1：未填密码 → *** 保留 + secrets 为空"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.save_url, {
            'name': '登录用例', 'script': SCRIPT_WITH_SENSITIVE,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        case = UiTestCase.objects.get(name='登录用例')
        text = (self.case_dir / case.script_name).read_text(encoding='utf-8')
        self.assertIn("'***'", text)
        self.assertNotIn('{{SECRET:', text)
        self.assertEqual(case.secrets, {})

    def test_apply_with_secrets_overwrites(self):
        """apply 覆盖保存：占位符落盘 + secrets 覆盖更新（AC-4 无历史版本）"""
        case = UiTestCase.objects.create(project=self.project, name='已有', created_by=self.user,
                                         secrets={'登录密码': 'old_pw'})
        self.client.force_authenticate(user=self.user)
        response = self.client.post(
            f'/api/v1/ui/record-sessions/{self.session.id}/apply/',
            {'case_id': case.id, 'script': SCRIPT_WITH_SENSITIVE,
             'secrets': {'登录密码': 'New@123'}}, format='json')
        self.assertEqual(response.status_code, 200)
        case.refresh_from_db()
        self.assertEqual(case.secrets, {'登录密码': 'New@123'})  # 覆盖非合并
        text = (self.case_dir / case.script_name).read_text(encoding='utf-8')
        self.assertNotIn('New@123', text)
        self.assertIn('{{SECRET:登录密码}}', text)

    def test_apply_without_secrets_keeps_existing(self):
        """覆盖保存未重填：case.secrets 保持不动（脚本回退 *** 形态）"""
        case = UiTestCase.objects.create(project=self.project, name='已有', created_by=self.user,
                                         secrets={'登录密码': 'old_pw'})
        self.client.force_authenticate(user=self.user)
        response = self.client.post(
            f'/api/v1/ui/record-sessions/{self.session.id}/apply/',
            {'case_id': case.id, 'script': SCRIPT_WITH_SENSITIVE}, format='json')
        self.assertEqual(response.status_code, 200)
        case.refresh_from_db()
        self.assertEqual(case.secrets, {'登录密码': 'old_pw'})  # 未传不动
        text = (self.case_dir / case.script_name).read_text(encoding='utf-8')
        self.assertIn("'***'", text)


class ClientCaseSecretsAPITest(TestCase):
    """客户端下发端点（BR-3 唯一出口）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.other_project = Project.objects.create(name='Q', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='C',
                                              created_by=self.user,
                                              secrets={'登录密码': 'Admin@123456'})
        self.raw_token = 'test-token-secret'
        token_hash = hashlib.sha256(self.raw_token.encode()).hexdigest()
        ApiToken.objects.create(
            token_hash=token_hash, project=self.project, subsystem='ui',
            is_active=True, expired_at=timezone.now() + timezone.timedelta(days=90))
        self.client = APIClient()
        self.url = f'/api/v1/ui/client/cases/{self.case.id}/secrets/'

    def test_no_token_401(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 401)

    def test_wrong_project_403(self):
        other_case = UiTestCase.objects.create(project=self.other_project, name='X',
                                               created_by=self.user)
        self.client.defaults['HTTP_X_CLIENT_TOKEN'] = self.raw_token
        response = self.client.get(f'/api/v1/ui/client/cases/{other_case.id}/secrets/')
        self.assertEqual(response.status_code, 403)

    def test_not_found_404(self):
        self.client.defaults['HTTP_X_CLIENT_TOKEN'] = self.raw_token
        response = self.client.get('/api/v1/ui/client/cases/99999/secrets/')
        self.assertEqual(response.status_code, 404)

    def test_returns_values_for_executor(self):
        """Token 通道返回真实值（执行器内存渲染的唯一来源）"""
        self.client.defaults['HTTP_X_CLIENT_TOKEN'] = self.raw_token
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['secrets'], {'登录密码': 'Admin@123456'})
