import uuid
"""US-ENTRY-02 用例页「重新录制」覆盖迭代测试。

覆盖：rerecord 端点（属性继承/host 三级回退/绑定/权限）、apply 覆盖删除旧文件、
cleanup_recorded_scripts 存量清理命令（孤儿归档/明文脱敏/dry-run）。
"""
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import close_old_connections, connections
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep, TestCase as UiTestCase

def _op() -> str:
    """#128 D1 批二：每个创建/重录请求携带唯一 operation_id（D-3 无 id 400）。"""
    return str(uuid.uuid4())



class RerecordTest(TestCase):
    """用例页「重新录制」（US-ENTRY-02 迭代正门）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(
            name='P', owner=self.user, environments=['https://env1.example.com'])
        self.case = UiTestCase.objects.create(
            project=self.project, name='登录', created_by=self.user,
            retry_counts=4, screenshot_all=False)
        self.url = f'/api/v1/ui/cases/{self.case.id}/rerecord/'

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_rerecord_inherits_attrs_and_binds(self, mock_start):
        """继承用例属性（host body 优先 + screenshot_all/retry_count）+ bound_case 绑定（BR-2）"""
        mock_start.return_value = True
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {'operation_id': _op(), 'host': 'https://env9.example.com'}, format='json')
        self.assertEqual(response.status_code, 201)
        s = RecordSession.objects.get(id=response.data['data']['id'])
        self.assertEqual(s.host, 'https://env9.example.com')   # body.host 优先
        self.assertEqual(s.screenshot_all, False)              # 继承用例
        self.assertEqual(s.retry_count, 4)                     # 继承用例 retry_counts
        self.assertEqual(s.bound_case_id, self.case.id)        # 绑定本用例
        self.assertEqual(s.name, '登录-重录')
        self.assertEqual(s.mode, 'manual')                     # 默认人工

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_rerecord_host_fallback_bound_session(self, mock_start):
        """host 回退：body 空 → 取最新绑定会话的 host（BR-2 属性来源链路）"""
        mock_start.return_value = True
        RecordSession.objects.create(
            project=self.project, name='旧会话', host='https://old.example.com',
            status='generated', created_by=self.user, bound_case=self.case)
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['data']['host'], 'https://old.example.com')

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_rerecord_host_fallback_project_env(self, mock_start):
        """host 回退：无绑定会话 → 项目首个环境"""
        mock_start.return_value = True
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['data']['host'], 'https://env1.example.com')

    def test_rerecord_no_host_400(self):
        """三级回退都为空 → 400"""
        self.project.environments = []
        self.project.save(update_fields=['environments'])
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_rerecord_bad_mode_400(self):
        """mode 非法 → 400"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {'operation_id': _op(), 'mode': 'xx'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_rerecord_non_member_403(self):
        """非项目成员 403"""
        self.client.force_authenticate(user=self.other)
        response = self.client.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 403)

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_rerecord_start_failure_500_keeps_session(self, mock_start):
        """浏览器启动失败 → 500，会话保留 recording 供重试（对齐创建会话口径）"""
        mock_start.return_value = False
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 500)
        s = RecordSession.objects.get(id=response.data['data']['id'])
        self.assertEqual(s.status, 'recording')
        self.assertEqual(s.bound_case_id, self.case.id)


class ApplyOverwriteDeleteTest(TestCase):
    """覆盖保存文件策略（US-ENTRY-02 BR-4）：旧 recorded_ 文件删除，用户上传文件保留。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user,
                                              environments=['https://e.com'])
        self.case = UiTestCase.objects.create(project=self.project, name='C',
                                              created_by=self.user)
        self.old_session = RecordSession.objects.create(
            project=self.project, name='旧', host='https://e.com', status='generated',
            created_by=self.user, bound_case=self.case)
        self.new_session = RecordSession.objects.create(
            project=self.project, name='新', host='https://e.com', status='stopped',
            created_by=self.user, bound_case=self.case)
        RecordStep.objects.create(session=self.new_session, seq=1, action='open',
                                  value='https://e.com')
        self.case_dir = Path(settings.CLIENT_ROOT) / f'client_{self.project.id}' / 'cases'
        self.case_dir.mkdir(parents=True, exist_ok=True)
        self.apply_url = f'/api/v1/ui/record-sessions/{self.new_session.id}/apply/'

    def tearDown(self):
        for f in self.case_dir.glob('recorded_*.py'):
            f.unlink(missing_ok=True)
        (self.case_dir / 'uploaded_manual.py').unlink(missing_ok=True)

    def _point_case_to(self, filename):
        """造旧指向：用例 script_name 指向已落盘的 filename。"""
        (self.case_dir / filename).write_text('# old\n', encoding='utf-8')
        self.case.script_name = filename
        self.case.save(update_fields=['script_name'])

    def test_apply_overwrite_deletes_old_recorded(self):
        """覆盖保存：新文件落盘 + 指向更新 + 旧 recorded_ 文件删除（AC-3/4）"""
        old_name = f'recorded_{self.old_session.id}_{self.case.id}.py'
        self._point_case_to(old_name)
        self.client.force_authenticate(user=self.user)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.apply_url, {'operation_id': _op(), 'case_id': self.case.id}, format='json')
        self.assertEqual(response.status_code, 200)
        new_name = response.data['data']['script_name']
        self.assertNotEqual(new_name, old_name)
        self.case.refresh_from_db()
        self.assertEqual(self.case.script_name, new_name)          # 指向新文件
        self.assertTrue((self.case_dir / new_name).exists())       # 新文件落盘
        self.assertFalse((self.case_dir / old_name).exists())      # 旧文件已删

    def test_apply_overwrite_keeps_uploaded_script(self):
        """用户上传的脚本（非 recorded_ 前缀）覆盖时保留不删（BR-4 红线）"""
        self._point_case_to('uploaded_manual.py')
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.apply_url, {'operation_id': _op(), 'case_id': self.case.id}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue((self.case_dir / 'uploaded_manual.py').exists())  # 保留

    def test_apply_first_write_no_old_file(self):
        """用例从未有脚本：首次写入，无旧文件可删，不报错（边界 1）"""
        self.assertEqual(self.case.script_name, '')
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.apply_url, {'operation_id': _op(), 'case_id': self.case.id}, format='json')
        self.assertEqual(response.status_code, 200)
        self.case.refresh_from_db()
        self.assertTrue(self.case.script_name.startswith('recorded_'))

    def test_repeated_apply_keeps_previous_script_when_binding_fails(self):
        name = f'recorded_{self.new_session.id}_{self.case.id}.py'
        self._point_case_to(name)
        self.client.force_authenticate(user=self.user)
        with patch.object(RecordSession, 'save', side_effect=RuntimeError('binding unavailable')):
            response = self.client.post(self.apply_url, {'case_id': self.case.id, 'script': '# revised\n'}, format='json')
        self.assertEqual(response.status_code, 500)
        self.case.refresh_from_db()
        self.assertEqual(self.case.script_name, name)
        self.assertEqual(list(self.case_dir.glob('recorded_*.py')), [self.case_dir / name])
        self.assertEqual((self.case_dir / name).read_text(), '# old\n')

    def test_apply_preserves_a_script_still_used_by_another_case(self):
        name = f'recorded_{self.old_session.id}_{self.case.id}.py'
        self._point_case_to(name)
        other = UiTestCase.objects.create(project=self.project, name='共享历史脚本', script_name=name, created_by=self.user)
        self.client.force_authenticate(user=self.user)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.apply_url, {'case_id': self.case.id, 'script': '# revised\n'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual((self.case_dir / other.script_name).read_text(), '# old\n')


class ConcurrentScriptApplyTest(TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_two_saves_leave_one_complete_script_pointed_to_by_the_case(self):
        user = User.objects.create_user('record-editor')
        project = Project.objects.create(name='回填并发验证', owner=user)
        case = UiTestCase.objects.create(project=project, name='原用例', created_by=user)
        session = RecordSession.objects.create(project=project, name='同一会话', status='stopped', created_by=user)
        barrier = Barrier(2, timeout=10)

        def submit(text):
            close_old_connections()
            try:
                client = APIClient()
                client.force_authenticate(user=user)
                barrier.wait()
                response = client.post(f'/api/v1/ui/record-sessions/{session.pk}/apply/',
                                       {'case_id': case.pk, 'script': text}, format='json')
                return response.status_code, response.data.get('data', {}).get('script_name'), text
            finally:
                connections.close_all()

        with tempfile.TemporaryDirectory() as root, override_settings(CLIENT_ROOT=root), ThreadPoolExecutor(2) as pool:
            results = list(pool.map(submit, ['# revision A\n', '# revision B\n']))
            self.assertEqual([status for status, _, _ in results], [200, 200])
            revisions = {name: text for _, name, text in results}
            self.assertEqual(len(revisions), 2)
            case.refresh_from_db()
            directory = Path(root) / f'client_{project.pk}' / 'cases'
            self.assertEqual([p.name for p in directory.glob('*.py')], [case.script_name])
            self.assertEqual((directory / case.script_name).read_text(), revisions[case.script_name])


class CleanupRecordedScriptsCommandTest(TestCase):
    """存量清理命令（US-ENTRY-02 BR-7）：孤儿归档 + 明文密码脱敏 + dry-run。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='C',
                                              created_by=self.user)
        self.pwd_element = Element.objects.create(
            project=self.project, name='密码框',
            method='css selector', value='input[type=password]')
        # 隔离：临时 CLIENT_ROOT，命令不得触碰真实 clients/ 目录（P4-C 教训同族）
        self.tmp_root = tempfile.mkdtemp()
        self.override = override_settings(CLIENT_ROOT=self.tmp_root)
        self.override.enable()
        self.case_dir = Path(self.tmp_root) / f'client_{self.project.id}' / 'cases'
        self.case_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.override.disable()
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    def _write(self, name, content):
        p = self.case_dir / name
        p.write_text(content, encoding='utf-8')
        return p

    def _run_cmd(self, *args):
        out = StringIO()
        call_command('cleanup_recorded_scripts', *args, stdout=out)
        return out.getvalue()

    def test_orphan_archived(self):
        """孤儿脚本（无用例指向）归档到 _archive/，不直接删除（BR-7 可回滚）"""
        orphan = self._write(f'recorded_999_{self.case.id}.py', '# orphan\n')
        out = self._run_cmd()
        self.assertFalse(orphan.exists())
        self.assertTrue((self.case_dir / '_archive' / orphan.name).exists())
        self.assertIn('归档 1 个', out)

    def test_pointed_script_not_archived(self):
        """有用例指向的脚本不归档"""
        name = f'recorded_1_{self.case.id}.py'
        self._write(name, '# ok\n')
        self.case.script_name = name
        self.case.save(update_fields=['script_name'])
        self._run_cmd()
        self.assertTrue((self.case_dir / name).exists())
        self.assertFalse((self.case_dir / '_archive').exists())

    def test_plaintext_password_desensitized(self):
        """明文密码行 → *** + TODO 注释（healed_fill 元素 ID 密码上下文）"""
        name = f'recorded_2_{self.case.id}.py'
        content = (
            'def run(page, client=None):\n'
            f"    healed_fill(page, client, {self.pwd_element.id}, 'Test@123456', retries=2)\n"
            '    return True\n'
        )
        self._write(name, content)
        self.case.script_name = name
        self.case.save(update_fields=['script_name'])
        out = self._run_cmd()
        text = (self.case_dir / name).read_text(encoding='utf-8')
        self.assertIn("'***'", text)
        self.assertIn('请手工填入真实密码', text)
        self.assertNotIn('Test@123456', text)
        self.assertIn('脱敏 1 个', out)

    def test_masked_and_variable_untouched(self):
        """已掩码 *** / f-string 变量 / 无密码上下文的行不动"""
        name = f'recorded_3_{self.case.id}.py'
        content = (
            'def run(page, client=None):\n'
            f"    healed_fill(page, client, {self.pwd_element.id}, '***')\n"
            "    find_element(page, {'method': 'css selector', 'value': 'input'}).fill(f'{pwd}')\n"
            "    find_element(page, {'method': 'css selector', 'value': '#name'}).fill('admin')\n"
            '    return True\n'
        )
        self._write(name, content)
        self.case.script_name = name
        self.case.save(update_fields=['script_name'])
        out = self._run_cmd()
        self.assertEqual((self.case_dir / name).read_text(encoding='utf-8'), content)  # 原文不动
        self.assertIn('脱敏 0 个', out)

    def test_preview_lists_only_locations_for_sensitive_lines(self):
        name = f'recorded_2_{self.case.id}.py'
        marker = 'synthetic-input-for-preview'
        path = self._write(name, f"healed_fill(page, client, {self.pwd_element.id}, '{marker}')\n")
        self.case.script_name = name
        self.case.save(update_fields=['script_name'])
        output = self._run_cmd('--dry-run')
        self.assertIn(f'{name}:1', output)
        self.assertNotIn(marker, output)
        self.assertIn(marker, path.read_text())

    def test_inline_dict_password_desensitized(self):
        """内联 dict 定位且定位值含「密码」+ 明文填值 → 脱敏"""
        name = f'recorded_4_{self.case.id}.py'
        content = (
            'def run(page, client=None):\n'
            "    find_element(page, {'method': 'css selector', 'value': 'input[placeholder=\"请输入密码\"]'}).fill('abc123')\n"
            '    return True\n'
        )
        self._write(name, content)
        self.case.script_name = name
        self.case.save(update_fields=['script_name'])
        self._run_cmd()
        text = (self.case_dir / name).read_text(encoding='utf-8')
        self.assertIn("'***'", text)
        self.assertNotIn('abc123', text)

    def test_dry_run_no_action(self):
        """--dry-run：只输出清单，不归档不脱敏"""
        orphan = self._write(f'recorded_5_{self.case.id}.py', '# orphan\n')
        out = self._run_cmd('--dry-run')
        self.assertTrue(orphan.exists())                          # 未归档
        self.assertFalse((self.case_dir / '_archive').exists())
        self.assertIn('预演', out)
        self.assertIn('归档 1 个', out)                           # 清单可见
