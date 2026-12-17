"""进程治理单元测试（P4-J2，psutil 全 mock，不触碰真实进程）。"""
from unittest.mock import MagicMock, patch

import psutil
from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.services.process_manager import (
    cleanup_stale_client_processes, find_client_processes,
    find_processes_by_cmd, is_orphan, terminate_processes,
)


def _mock_proc(pid, cmdline, ppid=1000):
    proc = MagicMock(spec=psutil.Process)
    proc.pid = pid
    proc.info = {'pid': pid, 'cmdline': cmdline}
    proc.ppid.return_value = ppid
    return proc


class FindProcessTest(TestCase):
    """进程查找：关键字匹配 / --case-id 反查归属。"""

    def test_find_by_keywords_all_matched(self):
        procs = [
            _mock_proc(1, ['python', 'tools.py', '--case-id', '1']),
            _mock_proc(2, ['python', 'manage.py', 'runserver']),
        ]
        with patch('psutil.process_iter', return_value=procs):
            result = find_processes_by_cmd(['tools.py', '--case-id'])
            self.assertEqual([p.pid for p in result], [1])

    def test_find_by_keywords_requires_all(self):
        procs = [_mock_proc(1, ['python', 'tools.py'])]  # 缺 --case-id
        with patch('psutil.process_iter', return_value=procs):
            self.assertEqual(find_processes_by_cmd(['tools.py', '--case-id']), [])

    def test_find_skips_dead_or_denied(self):
        from unittest.mock import PropertyMock
        proc = MagicMock(spec=psutil.Process)
        type(proc).info = PropertyMock(side_effect=psutil.NoSuchProcess(1))
        with patch('psutil.process_iter', return_value=[proc]):
            self.assertEqual(find_processes_by_cmd(['tools.py']), [])


class FindClientByProjectTest(TestCase):
    """--case-id 反查 project 归属过滤。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P1', owner=self.user)
        self.other_project = Project.objects.create(name='P2', owner=self.user)
        self.case1 = UiTestCase.objects.create(project=self.project, name='C1', created_by=self.user)
        self.case2 = UiTestCase.objects.create(project=self.other_project, name='C2', created_by=self.user)

    def test_filter_by_project_id(self):
        procs = [
            _mock_proc(1, ['python', 'tools.py', '--case-id', str(self.case1.id)]),
            _mock_proc(2, ['python', 'tools.py', '--case-id', str(self.case2.id)]),
        ]
        with patch('psutil.process_iter', return_value=procs):
            mine = find_client_processes(self.project.id)
            self.assertEqual([p.pid for p in mine], [1])
            all_procs = find_client_processes()
            self.assertEqual(len(all_procs), 2)

    def test_case_id_equals_form(self):
        """--case-id=N 形式也能解析"""
        procs = [_mock_proc(1, ['python', 'tools.py', f'--case-id={self.case1.id}'])]
        with patch('psutil.process_iter', return_value=procs):
            self.assertEqual(len(find_client_processes(self.project.id)), 1)


class OrphanTest(TestCase):
    def test_is_orphan_true_when_parent_gone(self):
        proc = _mock_proc(1, ['python', 'tools.py'], ppid=99999)
        with patch('psutil.pid_exists', return_value=False):
            self.assertTrue(is_orphan(proc))

    def test_is_orphan_false_when_parent_alive(self):
        proc = _mock_proc(1, ['python', 'tools.py'], ppid=1000)
        with patch('psutil.pid_exists', return_value=True):
            self.assertFalse(is_orphan(proc))


class TerminateTest(TestCase):
    def test_terminate_success(self):
        proc = _mock_proc(1, ['python', 'tools.py'])
        self.assertEqual(terminate_processes([proc]), 1)
        proc.terminate.assert_called_once()
        proc.kill.assert_not_called()

    def test_terminate_timeout_escalates_kill(self):
        proc = _mock_proc(1, ['python', 'tools.py'])
        proc.wait.side_effect = psutil.TimeoutExpired(5)
        self.assertEqual(terminate_processes([proc]), 1)
        proc.kill.assert_called_once()

    def test_terminate_already_gone_counts_success(self):
        proc = _mock_proc(1, ['python', 'tools.py'])
        proc.terminate.side_effect = psutil.NoSuchProcess(1)
        self.assertEqual(terminate_processes([proc]), 1)


class CleanupTest(TestCase):
    """cleanup_stale_client_processes：孤儿口径。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P1', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='C1', created_by=self.user)

    def _two_procs(self):
        orphan = _mock_proc(1, ['python', 'tools.py', '--case-id', str(self.case.id)], ppid=99999)
        alive_child = _mock_proc(2, ['python', 'tools.py', '--case-id', str(self.case.id)], ppid=1000)
        return orphan, alive_child

    def test_orphans_only_skips_alive_parent(self):
        orphan, alive_child = self._two_procs()

        def fake_pid_exists(pid):
            return pid != 99999  # 99999 已死 → proc1 是孤儿；1000 活着 → proc2 不是

        with patch('psutil.process_iter', return_value=[orphan, alive_child]), \
                patch('psutil.pid_exists', side_effect=fake_pid_exists):
            result = cleanup_stale_client_processes()
            self.assertEqual(result['pids'], [1])  # 只清孤儿
            orphan.terminate.assert_called_once()
            alive_child.terminate.assert_not_called()

    def test_orphans_only_false_kills_all(self):
        orphan, alive_child = self._two_procs()
        with patch('psutil.process_iter', return_value=[orphan, alive_child]):
            result = cleanup_stale_client_processes(orphans_only=False)
            self.assertEqual(sorted(result['pids']), [1, 2])
            orphan.terminate.assert_called_once()
            alive_child.terminate.assert_called_once()
