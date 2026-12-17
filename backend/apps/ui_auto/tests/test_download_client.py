"""客户端下载接口单元测试（P4-K1）。

注意：ProjectConfig 由 post_save 信号自动创建（OneToOne），测试不能 create。
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from io import BytesIO

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import ApiToken, PlatformAccount, Project
from apps.core.token_service import generate_token


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


class DownloadClientTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        PlatformAccount.objects.create(user=self.user, role=PlatformAccount.Role.SUPERVISOR)
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.url = f'/api/v1/ui/projects/{self.project.id}/client/download/'
        self.client = APIClient()

    def _download_zip(self, response) -> zipfile.ZipFile:
        return zipfile.ZipFile(BytesIO(response.content), 'r')

    def test_download_unauthenticated(self):
        """未登录返回 403（DRF 口径）"""
        response = APIClient().get(self.url)
        self.assertEqual(response.status_code, 403)

    def test_download_other_user_forbidden(self):
        """非项目成员返回 403"""
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)

    def test_project_member_cannot_download_a_platform_token(self):
        self.project.members.add(self.other)
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)

    def test_download_success_package_content(self):
        """成功下载：zip 结构完整，注入配置符合 tools.py 契约"""
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/zip')
        self.assertIn(f'filename="client_{self.project.id}.zip"', response['Content-Disposition'])

        with self._download_zip(response) as zf:
            names = zf.namelist()
            # 模板结构完整
            self.assertIn('client_config.json', names)
            self.assertIn('public/tools.py', names)
            self.assertIn('public/recorder.js', names)
            self.assertIn('cases/demo_case.py', names)
            self.assertIn('client_runtime/__init__.py', names)
            self.assertIn('client_runtime/__main__.py', names)
            self.assertIn('agent_runtime/__init__.py', names)
            self.assertIn('agent_runtime/runtime.py', names)
            self.assertIn('requirements-client.txt', names)
            requirements = zf.read('requirements-client.txt').decode('utf-8')
            for dependency in ('playwright==', 'requests==', 'websockets==', 'psutil=='):
                self.assertIn(dependency, requirements)
            # 关键字驱动 xlsx 示例随包下发（A7 补充）
            self.assertIn('cases/demo_keyword.xlsx', names)
            # 配置键按 tools.py 契约
            config = json.loads(zf.read('client_config.json').decode('utf-8'))
            self.assertEqual(config['server'], settings.PLATFORM_BASE_URL)
            self.assertEqual(config['case_id'], 0)
            self.assertIn('host', config)
            self.assertEqual(config['retry'], 1)
            self.assertEqual(config['screenshot_mode'], 'failure')  # 文档化截图键随包下发
            self.assertNotEqual(config['token'], 'your-client-token-here')
            self.assertGreater(len(config['token']), 20)

            with tempfile.TemporaryDirectory() as temp_dir:
                zf.extractall(temp_dir)
                env = os.environ.copy()
                env.pop('PYTHONPATH', None)
                # 统一子进程输出编码：父进程 text=True 默认按本地编码（Windows 常为 GBK）
                # 解码，若外部设了 PYTHONIOENCODING=utf-8 会让读线程 UnicodeDecodeError
                # 并静默返回 stdout=None。两端都钉 utf-8，行为与宿主环境解耦。
                env['PYTHONIOENCODING'] = 'utf-8'
                completed = subprocess.run(
                    [sys.executable, '-m', 'client_runtime', '--help'],
                    cwd=temp_dir,
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding='utf-8',
                    timeout=30,
                    check=False,
                )
                self.assertEqual(
                    completed.returncode, 0,
                    msg=f'{completed.stdout}\n{completed.stderr}',
                )
                self.assertIn('--mode', completed.stdout)

                # --help 不会导入浏览器模块，必须单独验证真实 Agent 启动依赖可导入。
                browser_import = subprocess.run(
                    [sys.executable, '-c', 'import agent_runtime.browser'],
                    cwd=temp_dir,
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding='utf-8',
                    timeout=30,
                    check=False,
                )
                self.assertEqual(
                    browser_import.returncode, 0,
                    msg=f'{browser_import.stdout}\n{browser_import.stderr}',
                )

    def test_download_token_rolls_and_injected_token_is_valid(self):
        """下载滚动签发：旧 Token 吊销，zip 内明文 Token 与库中活跃哈希一致"""
        old_raw = generate_token(self.project.id, subsystem='ui', created_by=self.user)
        old_obj = ApiToken.objects.get(token_hash=_hash(old_raw))
        self.assertTrue(old_obj.is_active)

        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)

        old_obj.refresh_from_db()
        self.assertFalse(old_obj.is_active)  # 旧 Token 已吊销

        with self._download_zip(response) as zf:
            config = json.loads(zf.read('client_config.json').decode('utf-8'))
        injected_hash = _hash(config['token'])
        active = ApiToken.objects.get(project=self.project, subsystem='ui', is_active=True)
        self.assertEqual(injected_hash, active.token_hash)  # 注入的明文就是库里的有效 Token

    def test_download_excludes_dev_artifacts(self):
        """打包排除 __pycache__ / .pytest_cache / *.pyc / reports/（运行残留目录）"""
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.url)
        with self._download_zip(response) as zf:
            for name in zf.namelist():
                self.assertNotIn('__pycache__', name)
                self.assertNotIn('.pytest_cache', name)
                self.assertFalse(name.endswith('.pyc'))
                self.assertFalse(name.startswith('reports/') or '/reports/' in name,
                                 f'reports/ 残留被打入包内: {name}')

    def test_download_package_failure_returns_500(self):
        """打包异常（文件锁/权限等）兜底为友好 500，不暴露堆栈"""
        from unittest.mock import patch
        self.client.force_authenticate(user=self.user)
        with patch('apps.ui_auto.views.zipfile.ZipFile', side_effect=OSError('文件被占用')):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.data['code'], 500)
        self.assertIn('打包失败', response.data['message'])
