"""跨平台进程治理（P4-J2，基于 psutil，替代 wmic/taskkill，兼容麒麟 V10）。

安全口径：
- 默认只清**孤儿进程**（父进程已退出，ppid 查无此进程）——防止误杀 web/调度进程
  正在执行的合法客户端任务；
- 项目删除等确需全量清理的场景，显式传 orphans_only=False；
- 项目归属识别：解析客户端 cmdline 中的 --case-id N，反查 TestCase.project_id。
"""
import logging

import psutil

from apps.ui_auto.models import TestCase

logger = logging.getLogger(__name__)

CLIENT_SCRIPT_MARK = 'tools.py'  # 客户端入口脚本标识
DEFAULT_TIMEOUT = 5


def find_processes_by_cmd(keywords: list[str]) -> list[psutil.Process]:
    """按命令行关键字查找进程（所有关键字全部命中才算匹配）。"""
    matched = []
    for proc in psutil.process_iter(['pid', 'cmdline']):
        try:
            cmdline = ' '.join(proc.info['cmdline'] or [])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if all(kw in cmdline for kw in keywords):
            matched.append(proc)
    return matched


def _extract_case_id(proc: psutil.Process) -> int | None:
    """从进程 cmdline 解析 --case-id 的值。"""
    try:
        args = proc.info['cmdline'] or []
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None
    for i, arg in enumerate(args):
        if arg == '--case-id' and i + 1 < len(args):
            try:
                return int(args[i + 1])
            except ValueError:
                return None
        if arg.startswith('--case-id='):
            try:
                return int(arg.split('=', 1)[1])
            except ValueError:
                return None
    return None


def find_client_processes(project_id: int = None) -> list[psutil.Process]:
    """查找客户端（tools.py）进程；指定 project_id 时按 --case-id 反查归属过滤。"""
    processes = find_processes_by_cmd([CLIENT_SCRIPT_MARK, '--case-id'])
    if project_id is None:
        return processes
    case_ids = {
        _extract_case_id(p) for p in processes
    }
    case_ids.discard(None)
    if not case_ids:
        return []
    owned = set(
        TestCase.objects.filter(id__in=case_ids, project_id=project_id)
        .values_list('id', flat=True)
    )
    return [p for p in processes if _extract_case_id(p) in owned]


def is_orphan(proc: psutil.Process) -> bool:
    """父进程是否已不存在（孤儿进程）。"""
    try:
        return not psutil.pid_exists(proc.ppid())
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False  # 无法判定时不误杀


def terminate_processes(processes: list[psutil.Process], timeout: int = DEFAULT_TIMEOUT) -> int:
    """优雅终止（terminate→wait），超时升级 kill。返回成功终止数量。"""
    killed = 0
    for proc in processes:
        try:
            proc.terminate()
            proc.wait(timeout=timeout)
            killed += 1
            logger.info(f'进程已终止: pid={proc.pid}')
        except psutil.NoSuchProcess:
            killed += 1  # 已自行退出，视同成功
        except psutil.TimeoutExpired:
            try:
                proc.kill()
                killed += 1
                logger.info(f'进程已强制杀死: pid={proc.pid}')
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        except psutil.AccessDenied:
            logger.warning(f'无权限终止进程: pid={proc.pid}')
    return killed


def cleanup_stale_client_processes(project_id: int = None,
                                   orphans_only: bool = True) -> dict:
    """清理残留客户端进程。

    orphans_only=True（默认）：只清父进程已退出的孤儿，避免误杀进行中的合法任务；
    orphans_only=False：清理匹配的全部进程（项目删除等确需全量清理的场景）。
    返回 {'killed': N, 'pids': [...]}。
    """
    processes = find_client_processes(project_id)
    if orphans_only:
        processes = [p for p in processes if is_orphan(p)]
    if not processes:
        return {'killed': 0, 'pids': []}

    pids = [p.pid for p in processes]
    logger.info(f'发现残留客户端进程: {pids}（project_id={project_id}, orphans_only={orphans_only}）')
    killed = terminate_processes(processes)
    logger.info(f'已清理 {killed}/{len(pids)} 个残留进程')
    return {'killed': killed, 'pids': pids}
