"""AppConfig 启动恢复与管理命令隔离。"""
import os
import sys
from unittest.mock import patch

from django.apps import apps
from django.test import SimpleTestCase, TestCase


class UiAutoStartupRecoveryTest(SimpleTestCase):
    @patch('apps.ui_auto.services.execution_queue.executor.recover_on_startup')
    def test_test_command_skips_startup_recovery(self, recover_on_startup):
        with patch.object(sys, 'argv', ['manage.py', 'test', 'apps.ui_auto']):
            apps.get_app_config('ui_auto').ready()

        recover_on_startup.assert_not_called()

    @patch('apps.ui_auto.services.execution_queue.executor.recover_on_startup')
    def test_non_test_command_runs_startup_recovery(self, recover_on_startup):
        with patch.object(sys, 'argv', ['manage.py', 'runserver']):
            apps.get_app_config('ui_auto').ready()

        recover_on_startup.assert_called_once_with()


class MaintenanceStartupTest(TestCase):
    def test_schema_checks_and_account_provision_do_not_read_or_recover_live_jobs(self):
        with patch.dict(os.environ, {'UI_AUTO_SKIP_STARTUP_RECOVERY': '0'}), \
                patch('apps.ui_auto.services.redis_runtime.is_available', return_value=False):
            commands = ('check', 'showmigrations', 'makemigrations', 'migrate', 'collectstatic', 'provision_platform_admin')
            for command in commands:
                with self.subTest(command=command), patch.object(sys, 'argv', ['manage.py', command]), \
                        self.assertNumQueries(0):
                    apps.get_app_config('ui_auto').ready()
