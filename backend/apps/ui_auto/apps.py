import logging
import os
import sys

from django.apps import AppConfig

logger = logging.getLogger(__name__)

_MAINTENANCE_COMMANDS = {
    'check', 'showmigrations', 'makemigrations', 'migrate', 'collectstatic', 'provision_platform_admin',
    'provision_test_accounts', 'send_due_todo_reminders',
}


def _restore_windows_event_loop_policy():
    """Windows 事件循环策略兼容：daphne 导入时把全局策略切到 SelectorEventLoop
    （Twisted 不支持 Proactor），但 Playwright 同步 API 的子进程传输只在 Proactor 可用
    （否则录制/执行/体检浏览器整链路 NotImplementedError）。

    独立 ASGI 服务进程（daphne）保持其 Selector 选择；其余
    （runserver/waitress/scheduler/qcluster/测试）恢复 Proactor。
    """
    if sys.platform != 'win32':
        return
    argv0 = os.path.basename(sys.argv[0]).lower() if sys.argv else ''
    # 仅 ASGI 服务进程保持 daphne 的 Selector；runserver 已回归 WSGI，
    # 本地 Playwright 必须使用 Proactor 才能创建子进程。
    if 'daphne' in argv0:
        return
    import asyncio

    policy_cls = getattr(asyncio, 'WindowsProactorEventLoopPolicy', None)
    if policy_cls is not None:
        asyncio.set_event_loop_policy(policy_cls())


class UiAutoConfig(AppConfig):
    name = 'apps.ui_auto'

    def ready(self):
        _restore_windows_event_loop_policy()
        import apps.ui_auto.signals  # noqa: F401 注册 post_save 监听
        # 管理命令不代表服务重启，尤其不能在初始化账号时中止另一进程的录制。
        if 'test' in sys.argv or (len(sys.argv) > 1 and sys.argv[1] in _MAINTENANCE_COMMANDS):
            return
        # 非恢复进程（如独立 ASGI 服务）仍可显式关闭。
        if os.environ.get('UI_AUTO_SKIP_STARTUP_RECOVERY') == '1':
            return
        # US-AGENT-01：启动恢复剧本（每进程一次，不挂首次 enqueue 以免重复入队）——
        # DB 事实源重建 Redis 队列 + recording 会话标记失效（stopped）
        from apps.ui_auto.services.execution_queue import executor
        try:
            executor.recover_on_startup()
        except Exception as e:
            logger.error(f'启动恢复剧本异常（不影响应用启动）: {e}')
        # US-SUITE-03：批量拾取由 web 进程线程驱动，重启后 queued/running 已无线程，
        # 置 paused 可续跑；只在 web 进程执行，避免 scheduler/asgi 误暂停在跑任务
        argv0 = os.path.basename(sys.argv[0]).lower() if sys.argv else ''
        if 'waitress' in argv0 or 'runserver' in argv0:
            from apps.ui_auto.services import batch_pick_service
            try:
                batch_pick_service.recover_on_startup()
            except Exception as e:
                logger.error(f'批量拾取启动恢复异常（不影响应用启动）: {e}')
