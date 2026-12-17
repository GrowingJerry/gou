"""US-AGENT-01：录制会话 sweeper 的 run_scheduler/APScheduler 注册。"""
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.ui_auto import scheduler as scheduler_module


class SessionSweeperScheduleTest(SimpleTestCase):
    @patch('apps.ui_auto.scheduler.sync_jobs')
    @patch('apps.ui_auto.scheduler.scheduler')
    def test_session_sweeper_registered_every_ten_minutes(self, mock_scheduler, mock_sync_jobs):
        mock_scheduler.running = False
        with patch(
                'apps.ui_auto.services.process_manager.cleanup_stale_client_processes',
                return_value={'killed': 0, 'pids': []}):
            scheduler_module.start_scheduler()

        mock_scheduler.start.assert_called_once_with()
        mock_sync_jobs.assert_called_once_with()
        # US-AGENT-03 起 start_scheduler 还注册 Agent 心跳扫描任务，按 id 精确取 sweeper 调用
        sweeper_calls = [call for call in mock_scheduler.add_job.call_args_list
                         if call.kwargs.get('id') == 'session_sweeper']
        self.assertEqual(len(sweeper_calls), 1)
        args, kwargs = sweeper_calls[0]
        self.assertEqual(args[0].__name__, 'sweep_redisless_recordings')
        self.assertEqual(args[1], 'interval')
        self.assertEqual(kwargs['minutes'], 10)
        self.assertEqual(kwargs['id'], 'session_sweeper')
        self.assertTrue(kwargs['replace_existing'])
