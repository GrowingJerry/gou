"""独立监控调度进程：python manage.py run_scheduler

每 30s 与数据库对账（ProjectConfig.monitor_enabled 增删监控任务）并写心跳。
web 侧通过 monitor/status 接口读取心跳判断调度器存活。
"""
import logging
import time

from django.core.management.base import BaseCommand

from apps.ui_auto.scheduler import start_scheduler, stop_scheduler, sync_jobs

logger = logging.getLogger(__name__)

SYNC_INTERVAL_SECONDS = 30


class Command(BaseCommand):
    help = '启动 APScheduler 监控调度进程（独立运行，Ctrl+C 停止）'

    def handle(self, *args, **options):
        self.stdout.write('监控调度进程启动中...')
        start_scheduler()
        self.stdout.write(f'调度器已启动，每 {SYNC_INTERVAL_SECONDS}s 对账一次')
        try:
            while True:
                time.sleep(SYNC_INTERVAL_SECONDS)
                sync_jobs()
        except KeyboardInterrupt:
            self.stdout.write('正在停止调度器...')
            stop_scheduler()
            self.stdout.write('调度器已停止')
