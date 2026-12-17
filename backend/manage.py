#!/usr/bin/env python
"""Django's command-line utility for administrative tasks."""
import os
import sys


def main():
    """Run administrative tasks."""
    # 测试隔离（US-PLAN-03 审核 P1）：默认不连开发机真 Redis，避免测试任务泄漏进
    # exec:queue 造成「队列已有该 run」假失败；显式设置 REDIS_URL 可覆盖。
    if len(sys.argv) > 1 and sys.argv[1] == 'test':
        os.environ.setdefault('REDIS_URL', 'redis://127.0.0.1:1/15')
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Couldn't import Django. Are you sure it's installed and "
            "available on your PYTHONPATH environment variable? Did you "
            "forget to activate a virtual environment?"
        ) from exc
    execute_from_command_line(sys.argv)


if __name__ == '__main__':
    main()
