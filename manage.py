#!/usr/bin/env python
"""Django 管理入口（仓库根便捷入口，指向 backend/）。

与 backend/manage.py 等价，可在仓库根目录直接执行：
    python manage.py runserver / test / run_scheduler ...
"""
import os
import sys

if __name__ == "__main__":
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "backend"))
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Couldn't import Django. Are you sure it's installed?"
        ) from exc
    execute_from_command_line(sys.argv)
