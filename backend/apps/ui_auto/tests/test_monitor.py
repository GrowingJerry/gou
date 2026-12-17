"""监控调度核心单元测试（P4-J1）+ 监控派发测试（P4-J2）。

调度器测试注意：
- ProjectConfig 由 post_save 信号自动创建（OneToOne），测试只能改字段不能 create；
- get_job 只能查到已 start 的调度器中的任务，故 setUp 统一 start_scheduler()；
- get_job 对缺失任务返回 None 而非抛异常（remove_job 才抛 JobLookupError）；
- 任务 next_run_time=now+10s、interval≥1min，测试期间不会真实触发；
- tearDown 清空任务并停止调度器，避免跨用例污染。
"""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import ProjectConfig, SchedulerHeartbeat
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport
from apps.ui_auto.scheduler import (
    add_job, get_heartbeat, monitor_task, remove_job, scheduler,
    start_scheduler, stop_scheduler, sync_jobs,
)
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import executor


class SchedulerTest(TestCase):
    """调度任务增删 / 对账 / 心跳。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        # 信号已自动创建配置，直接改字段
        self.config = ProjectConfig.objects.get(project=self.project)
        start_scheduler()

    def tearDown(self):
        scheduler.remove_all_jobs()
        stop_scheduler()

    def _set_enabled(self, enabled: bool):
        self.config.monitor_enabled = enabled
        self.config.save(update_fields=['monitor_enabled'])

    def test_add_remove_job(self):
        """add_job 注册任务 / remove_job 摘除任务"""
        self._set_enabled(True)
        add_job(self.project.id)
        job = scheduler.get_job(f'monitor_{self.project.id}')
        self.assertIsNotNone(job)
        self.assertEqual(list(job.args), [self.project.id])

        remove_job(self.project.id)
        # get_job 对缺失任务返回 None（源码 675 行捕获 JobLookupError）；remove_job 才会抛
        self.assertIsNone(scheduler.get_job(f'monitor_{self.project.id}'))

    def test_add_job_skips_when_disabled(self):
        """monitor_enabled=False 时 add_job 不注册"""
        self._set_enabled(False)
        add_job(self.project.id)
        self.assertIsNone(scheduler.get_job(f'monitor_{self.project.id}'))

    def test_sync_jobs_reconcile(self):
        """对账：DB 开启则补任务，DB 关闭则摘任务"""
        self._set_enabled(True)
        sync_jobs()
        self.assertIsNotNone(scheduler.get_job(f'monitor_{self.project.id}'))

        self._set_enabled(False)
        sync_jobs()
        self.assertIsNone(scheduler.get_job(f'monitor_{self.project.id}'))

    def test_sync_jobs_updates_interval(self):
        """对账：interval 变更后 replace 任务，新间隔生效"""
        import datetime
        self.config.monitor_interval_minutes = 30
        self.config.save(update_fields=['monitor_interval_minutes'])
        self._set_enabled(True)
        sync_jobs()
        job = scheduler.get_job(f'monitor_{self.project.id}')
        self.assertEqual(job.trigger.interval, datetime.timedelta(minutes=30))

        self.config.monitor_interval_minutes = 60
        self.config.save(update_fields=['monitor_interval_minutes'])
        sync_jobs()
        job = scheduler.get_job(f'monitor_{self.project.id}')
        self.assertEqual(job.trigger.interval, datetime.timedelta(minutes=60))

    def test_sync_jobs_writes_heartbeat(self):
        """对账后心跳落库，job_count 与在册任务数一致"""
        self._set_enabled(True)
        sync_jobs()
        row = SchedulerHeartbeat.objects.get(key='scheduler')
        self.assertIsNotNone(row.last_beat)
        self.assertEqual(row.job_count, 1)

        self._set_enabled(False)
        sync_jobs()
        row.refresh_from_db()
        self.assertEqual(row.job_count, 0)

    def test_get_heartbeat_none_when_absent(self):
        """无心跳记录时返回 None（setUp 的 start_scheduler 已写过心跳，先清掉再断言）"""
        SchedulerHeartbeat.objects.all().delete()
        self.assertIsNone(get_heartbeat())

    def test_monitor_task_removes_when_disabled(self):
        """任务触发时发现监控已关闭 → 自我摘除"""
        self._set_enabled(True)
        add_job(self.project.id)
        self.assertIsNotNone(scheduler.get_job(f'monitor_{self.project.id}'))

        self._set_enabled(False)
        monitor_task(self.project.id)  # 直接调用执行体
        self.assertIsNone(scheduler.get_job(f'monitor_{self.project.id}'))


class MonitorAPITest(TestCase):
    """监控启停/状态/配置 API（web 进程只写库，不碰调度器）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.config = ProjectConfig.objects.get(project=self.project)
        self.toggle_url = f'/api/v1/ui/projects/{self.project.id}/monitor/toggle/'
        self.status_url = f'/api/v1/ui/projects/{self.project.id}/monitor/status/'
        self.config_url = f'/api/v1/ui/projects/{self.project.id}/monitor/config/'

    def test_toggle_start_and_stop(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.toggle_url, {'action': 'start'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.config.refresh_from_db()
        self.assertTrue(self.config.monitor_enabled)
        self.assertTrue(response.data['data']['monitor_enabled'])

        response = self.client.post(self.toggle_url, {'action': 'stop'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.config.refresh_from_db()
        self.assertFalse(self.config.monitor_enabled)

    def test_toggle_invalid_action(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.toggle_url, {'action': 'pause'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_toggle_other_user_forbidden(self):
        self.client.force_authenticate(user=self.other)
        response = self.client.post(self.toggle_url, {'action': 'start'}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_status_fields_and_scheduler_offline(self):
        """status 返回三字段；无心跳时 scheduler_alive=False"""
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.status_url)
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertIn('monitor_enabled', data)
        self.assertIn('interval_minutes', data)
        self.assertIn('scheduler_alive', data)
        self.assertFalse(data['scheduler_alive'])  # 测试库无心跳
        self.assertIsNone(data['last_heartbeat'])

    def test_status_other_user_forbidden(self):
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.status_url)
        self.assertEqual(response.status_code, 403)

    def test_config_update(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.put(self.config_url, {
            'interval_minutes': 60,
            'monitor_email': 'a@example.com,b@example.com',
            'monitor_host': 'https://monitor.example.com',
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.config.refresh_from_db()
        self.assertEqual(self.config.monitor_interval_minutes, 60)
        self.assertEqual(self.config.monitor_email, 'a@example.com,b@example.com')
        self.assertEqual(self.config.monitor_host, 'https://monitor.example.com')

    def test_config_invalid_interval(self):
        self.client.force_authenticate(user=self.user)
        for bad in ('abc', 0, -5):
            response = self.client.put(self.config_url, {'interval_minutes': bad}, format='json')
            self.assertEqual(response.status_code, 400, f'interval={bad} 应返回 400')


class MonitorTaskDispatchTest(TestCase):
    """monitor_task 真实派发执行（P4-J2）：create_run + 现签 token + enqueue。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.config = ProjectConfig.objects.get(project=self.project)
        self.config.monitor_enabled = True
        self.config.monitor_host = 'https://example.com'
        self.config.save(update_fields=['monitor_enabled', 'monitor_host'])
        self.case = UiTestCase.objects.create(
            project=self.project, name='监控用例', join_monitor=True,
            retry_counts=2, created_by=self.user)
        self.normal_case = UiTestCase.objects.create(
            project=self.project, name='普通用例', join_monitor=False, created_by=self.user)

    def test_dispatch_enqueues_monitor_cases(self):
        """派发：创建 run + enqueue（仅 join_monitor 用例），token 现签"""
        with patch.object(executor, 'enqueue') as mock_enqueue:
            monitor_task(self.project.id)
            mock_enqueue.assert_called_once()
            args, kwargs = mock_enqueue.call_args
            run_id, case_id, host = args[0], args[1], args[2]
            self.assertEqual(case_id, self.case.id)
            self.assertEqual(host, 'https://example.com')
            self.assertEqual(kwargs.get('retry_count', args[3] if len(args) > 3 else None), 2)
            self.assertTrue(kwargs.get('token') or (len(args) > 4 and args[4]))
        # run 记录已创建且为 queued
        run = TestReport.objects.get(id=run_id)
        self.assertEqual(run.status, 'queued')
        self.assertEqual(run.host, 'https://example.com')

    def test_dispatch_skips_idempotent_conflict(self):
        """上一轮 run 未结束（queued/running）→ 本轮幂等跳过，不重复派发"""
        ExecutionService.create_run(self.case.id, 'https://example.com')  # 占用 queued
        with patch.object(executor, 'enqueue') as mock_enqueue:
            monitor_task(self.project.id)
            mock_enqueue.assert_not_called()

    def test_dispatch_skips_when_no_monitor_cases(self):
        """无 join_monitor 用例：不派发"""
        self.case.delete()
        with patch.object(executor, 'enqueue') as mock_enqueue:
            monitor_task(self.project.id)
            mock_enqueue.assert_not_called()

    def test_dispatch_skips_when_host_empty(self):
        """monitor_host 为空：不派发"""
        self.config.monitor_host = ''
        self.config.save(update_fields=['monitor_host'])
        with patch.object(executor, 'enqueue') as mock_enqueue:
            monitor_task(self.project.id)
            mock_enqueue.assert_not_called()

    def test_dispatch_error_isolated_per_case(self):
        """单用例派发异常不中断整轮：后续用例照常派发"""
        case2 = UiTestCase.objects.create(
            project=self.project, name='监控用例2', join_monitor=True, created_by=self.user)
        real_create_run = ExecutionService.create_run

        def fake_create_run(case_id, host, **kwargs):
            if case_id == self.case.id:
                raise Exception('模拟 DB 抖动')
            return real_create_run(case_id, host, **kwargs)

        with patch.object(ExecutionService, 'create_run', side_effect=fake_create_run), \
                patch.object(executor, 'enqueue') as mock_enqueue:
            monitor_task(self.project.id)
            mock_enqueue.assert_called_once()
            self.assertEqual(mock_enqueue.call_args[0][1], case2.id)
