#!/usr/bin/env python
"""监控状态验证脚本（P4-L5 配套运维工具）。

用法：python scripts/verify_monitor.py --project-id <id>
输出：项目监控配置 + 调度器心跳（DB 表）+ 在册监控任务数。

注意：调度器实例运行在 run_scheduler 独立进程，本脚本（web 侧）无法直接
查询其内存中的 job 对象，改以 DB 心跳表的 last_beat/job_count 判定存活。
"""
import argparse
import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR / 'backend'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')

import django  # noqa: E402

django.setup()

from django.utils import timezone  # noqa: E402

from apps.ui_auto.models import ProjectConfig, SchedulerHeartbeat  # noqa: E402

FRESH_SECONDS = 120


def verify_monitor(project_id: int) -> bool:
    ok = True
    try:
        config = ProjectConfig.objects.get(project_id=project_id)
    except ProjectConfig.DoesNotExist:
        print(f'[FAIL] 项目 {project_id} 无监控配置')
        return False

    print(f'项目 {project_id} 监控状态:')
    print(f'  启用: {config.monitor_enabled}')
    print(f'  周期: {config.monitor_interval_minutes} 分钟')
    print(f'  邮箱: {config.monitor_email or "(未配置)"}')
    print(f'  主机: {config.monitor_host or "(未配置)"}')
    print(f'  连续失败计数: {config.monitor_consecutive_failures}')

    hb = SchedulerHeartbeat.objects.filter(key='scheduler').first()
    if hb is None:
        print('  [FAIL] 调度器心跳未检测到（run_scheduler 未运行？）')
        return False
    age = int((timezone.now() - hb.last_beat).total_seconds())
    alive = age < FRESH_SECONDS
    ok = ok and alive
    mark = 'OK' if alive else 'WARN'
    print(f'  调度器心跳: [{mark}] 最后 {hb.last_beat:%Y-%m-%d %H:%M:%S}（{age}s 前），'
          f'在册监控任务 {hb.job_count} 个')
    return ok


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='监控状态验证')
    parser.add_argument('--project-id', type=int, required=True)
    args = parser.parse_args()
    sys.exit(0 if verify_monitor(args.project_id) else 1)
