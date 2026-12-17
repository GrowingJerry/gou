"""APScheduler 监控调度核心（P4-J1）。

职责：监控任务的注册/移除/对账/心跳。
- 任务注册来源是数据库 ProjectConfig.monitor_enabled（DB 是唯一事实源）；
- run_scheduler 独立进程每 30s 调 sync_jobs() 对账并写心跳（SchedulerHeartbeat 表）；
- web 进程只读写 DB，不直接操作本模块调度器实例（跨进程，操作无意义）。
"""
import datetime
import logging
import time

from apscheduler.jobstores.base import JobLookupError
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from django.conf import settings
from django.utils import timezone

from apps.ui_auto.models import ProjectConfig, SchedulerHeartbeat

logger = logging.getLogger(__name__)

JOB_PREFIX = 'monitor_'
HEARTBEAT_KEY = 'scheduler'
# US-ELEM-02：孤儿元素日级清理任务 id（项目监控任务用 monitor_ 前缀区分）
ORPHAN_CLEANUP_JOB_ID = 'element_orphan_cleanup'
# #96：下载产物日级清理任务 id
ARTIFACT_CLEANUP_JOB_ID = 'artifact_cleanup'
# US-METRICS-01：指标预聚合（日/小时）与启动回填任务 id
METRICS_DAILY_JOB_ID = 'metrics_daily'
METRICS_HOURLY_JOB_ID = 'metrics_hourly'
METRICS_BACKFILL_JOB_ID = 'metrics_startup_backfill'

# 全局调度器实例（仅在 run_scheduler 进程中 start；测试中按需 start/stop）
scheduler = BackgroundScheduler()


def _job_id(project_id: int) -> str:
    return f'{JOB_PREFIX}{project_id}'


def monitor_task(project_id: int):
    """监控任务执行体：把项目下 join_monitor 用例真实派发执行（create_run + enqueue）。

    结果异步回传，告警由 transition_status 终态钩子（email_notifier.handle_run_finished）
    统一判定——本函数不做结果统计。
    """
    from django.core.exceptions import ValidationError

    from apps.core.token_service import generate_token
    from apps.ui_auto.models import TestCase
    from apps.ui_auto.services import pre_case_runner
    from apps.ui_auto.services.execution import ExecutionService
    from apps.ui_auto.services.execution_queue import executor

    logger.info(f'监控任务触发: project_id={project_id}')
    try:
        config = ProjectConfig.objects.get(project_id=project_id)
    except ProjectConfig.DoesNotExist:
        logger.warning(f'项目 {project_id} 配置不存在，移除监控任务')
        remove_job(project_id)
        return
    if not config.monitor_enabled:
        logger.warning(f'项目 {project_id} 监控已关闭，任务将被移除')
        remove_job(project_id)
        return

    cases = TestCase.objects.filter(project_id=project_id, join_monitor=True)
    if not cases.exists():
        logger.info(f'项目 {project_id} 无监控用例（join_monitor=True），本轮跳过')
        return
    if not config.monitor_host:
        logger.warning(f'项目 {project_id} 未配置 monitor_host，本轮跳过执行')
        return

    dispatched = 0
    for case in cases:
        def run_fn(case=case, injected_vars=None, pre_session_state=None, chain_vars=None):
            """原「create_run + 现签临时 Token + enqueue」段（供前置全过后跑本用例）。
            injected_vars/pre_session_state/chain_vars：#40/#41/#105 编排注入上下文（无前置时 None）。"""
            # #54：监控调度 run 打标 scheduler——告警状态机只认该来源
            run = ExecutionService.create_run(case.id, config.monitor_host,
                                              trigger_type='scheduler')
            # 现签临时 Token（#53 绑定本 run，终态即吊销；不影响已下发的长期 Token），
            # 客户端凭它回传结果
            token = generate_token(project_id, subsystem='ui', deactivate_existing=False,
                                   run_id=run.id)
            executor.enqueue(run.id, case.id, config.monitor_host,
                             retry_count=case.retry_counts, token=token,
                             viewport=case.viewport,  # US-ENV-02：监控调度同口径视口下发
                             injected_vars=injected_vars, pre_session_state=pre_session_state,
                             chain_vars=chain_vars)
            return run
        try:
            # US-REUSE-01：绑定了前置用例时先按序跑前置，全部成功才跑本用例
            pre_case_runner.run_with_pre_cases(case, config.monitor_host, None, run_fn,
                                               trigger_type='scheduler')
        except ValidationError as e:
            logger.warning(f'用例 {case.id} 本轮跳过（{e}）')  # 上一轮尚未结束，幂等跳过
            continue
        except Exception:
            # 单用例异常不中断整轮派发（后续用例不受影响）
            logger.exception(f'用例 {case.id} 派发异常，本轮跳过该用例')
            continue
        dispatched += 1
    logger.info(f'监控任务派发完成: project_id={project_id}, 派发={dispatched}/{cases.count()}')


def add_job(project_id: int):
    """为项目添加（或按最新配置重置）监控任务。"""
    try:
        config = ProjectConfig.objects.get(project_id=project_id)
    except ProjectConfig.DoesNotExist:
        logger.warning(f'项目 {project_id} 配置不存在，无法添加任务')
        return
    if not config.monitor_enabled:
        logger.info(f'项目 {project_id} monitor_enabled=False，跳过添加')
        return

    interval = config.monitor_interval_minutes or 30
    scheduler.add_job(
        monitor_task,
        'interval',
        minutes=interval,
        id=_job_id(project_id),
        args=[project_id],
        replace_existing=True,
        # 首次触发提前到 10s 后：E2E/联调可快速看到任务跑起来，之后按 interval 周期执行
        next_run_time=timezone.now() + datetime.timedelta(seconds=10),
    )
    logger.info(f'监控任务已添加: project_id={project_id}, interval={interval}分钟')


def remove_job(project_id: int):
    """移除项目监控任务（不存在则忽略）。"""
    try:
        scheduler.remove_job(_job_id(project_id))
        logger.info(f'监控任务已移除: project_id={project_id}')
    except JobLookupError:
        logger.debug(f'监控任务不存在，无需移除: project_id={project_id}')


def _current_monitor_job_ids() -> set[int]:
    ids = set()
    for job in scheduler.get_jobs():
        if job.id.startswith(JOB_PREFIX):
            try:
                ids.add(int(job.id[len(JOB_PREFIX):]))
            except ValueError:
                continue
    return ids


def sync_jobs():
    """对账：以 DB 为准增删调度任务，并同步 interval 变更；最后写心跳。"""
    enabled_map = dict(
        ProjectConfig.objects.filter(monitor_enabled=True)
        .values_list('project_id', 'monitor_interval_minutes')
    )
    enabled_ids = set(enabled_map)
    current_ids = _current_monitor_job_ids()

    for pid in enabled_ids - current_ids:
        add_job(pid)
    for pid in current_ids - enabled_ids:
        remove_job(pid)

    # 交集项目：interval 变更需 replace 任务才生效（否则旧任务按老间隔跑到进程重启）
    for pid in enabled_ids & current_ids:
        job = scheduler.get_job(_job_id(pid))
        if job is None:
            continue
        expected = datetime.timedelta(minutes=enabled_map[pid] or 30)
        if getattr(job.trigger, 'interval', None) != expected:
            logger.info(f'监控任务间隔变更: project_id={pid}, '
                        f'{getattr(job.trigger, "interval", None)} → {expected}')
            add_job(pid)  # replace_existing=True 覆盖旧任务

    update_heartbeat(len(_current_monitor_job_ids()))
    logger.debug(f'调度对账完成: enabled={len(enabled_ids)}, running={len(current_ids & enabled_ids)}')


def element_orphan_cleanup_job():
    """US-ELEM-02：日级孤儿元素清理（每轮最多 200 个/项目，单轮异常只记日志）。

    业务实现在 element_admin（懒导入：服务层依赖 models/元素修复，避免模块级反向依赖）。
    """
    try:
        from apps.ui_auto.services.element_admin import run_scheduled_orphan_cleanup
        return run_scheduled_orphan_cleanup()
    except Exception as e:  # noqa: BLE001 单轮失败不中断调度，下轮重试
        logger.exception(f'孤儿元素定时清理异常（忽略，下轮重试）: {e}')
        return None


def artifact_cleanup_job():
    """#96：下载产物日级清理（默认保留 7 天）；单轮异常只记日志，不中断调度。"""
    try:
        from apps.ui_auto.services import file_service
        return file_service.cleanup_artifacts()
    except Exception as e:  # noqa: BLE001 单轮失败不中断调度，下轮重试
        logger.exception(f'下载产物定时清理异常（忽略，下轮重试）: {e}')
        return None


def scan_offline_agents_job():
    """US-AGENT-03 L-2：心跳超时扫描——online/busy 且 AGENT_OFFLINE_AFTER 秒无心跳置 offline。

    挂 run_scheduler/APScheduler 周期执行（默认 30s）；单轮异常不中断调度。
    同轮追加派发未就绪看门狗（P1），两段各自 try/except 互不影响；
    返回值仍是本轮的离线 Agent id 列表（既有调用口径不变）。
    """
    from apps.ui_auto.services import agent_service
    offline_ids = []
    try:
        offline_ids = agent_service.scan_offline_agents()
    except Exception as e:
        logger.warning(f'Agent 心跳超时扫描异常（忽略，下轮重试）: {e}')
    if offline_ids:
        logger.info(f'Agent 心跳超时扫描完成: 置离线 {len(offline_ids)} 个')
    try:
        stuck_ids = agent_service.scan_stuck_dispatches()
        if stuck_ids:
            logger.info(f'Agent 派发未就绪扫描完成: 收口 {len(stuck_ids)} 个会话')
    except Exception as e:
        logger.warning(f'Agent 派发未就绪扫描异常（忽略，下轮重试）: {e}')
    try:
        # WP2：Agent 前置 attempt 截止/清理扫描（不永久等 prep_ack）
        settled = agent_service.scan_prep_attempts()
        if settled:
            logger.info(f'Agent 前置 attempt 扫描完成: 收口 {len(settled)} 个会话')
    except Exception as e:
        logger.warning(f'Agent 前置 attempt 扫描异常（忽略，下轮重试）: {e}')
    return offline_ids


def update_heartbeat(job_count: int = 0):
    """写调度器心跳（DB，跨进程可见）。"""
    SchedulerHeartbeat.objects.update_or_create(
        key=HEARTBEAT_KEY,
        defaults={'last_beat': timezone.now(), 'job_count': job_count},
    )


def get_heartbeat() -> datetime.datetime | None:
    """读取最近一次心跳时间，无记录返回 None。"""
    row = SchedulerHeartbeat.objects.filter(key=HEARTBEAT_KEY).first()
    return row.last_beat if row else None


def _project_ids():
    from apps.core.models import Project
    return list(Project.objects.values_list('id', flat=True))


def metrics_daily_job():
    """US-METRICS-01 日任务：全项目日聚合（91 天窗口重算 + 日键滚动清理）。"""
    from apps.ui_auto.services import metrics_service
    project_ids = _project_ids()
    done = 0
    for project_id in project_ids:
        try:
            metrics_service.aggregate_project(project_id)
            done += 1
        except Exception as e:  # noqa: BLE001 单项目失败不阻断其余项目（AC 边界 4）
            logger.warning(f'指标日任务单项目失败（跳过）: project={project_id}, '
                           f'err={e.__class__.__name__}: {e}')
    logger.info(f'指标日任务完成: projects={done}/{len(project_ids)}')
    return done


def metrics_hourly_job():
    """US-METRICS-01 小时任务：全项目健康榜 + 三档稳定性榜 + meta 刷新。"""
    from apps.ui_auto.services import metrics_service
    project_ids = _project_ids()
    done = 0
    for project_id in project_ids:
        try:
            metrics_service.aggregate_rollups(project_id)
            done += 1
        except Exception as e:  # noqa: BLE001
            logger.warning(f'指标小时任务单项目失败（跳过）: project={project_id}, '
                           f'err={e.__class__.__name__}: {e}')
    logger.info(f'指标小时任务完成: projects={done}/{len(project_ids)}')
    return done


def metrics_startup_backfill_job():
    """拍板 #31 恢复剧本：调度器启动后 best-effort 全项目全档回填，异常只告警。"""
    from apps.ui_auto.services import metrics_service
    project_ids = _project_ids()
    started = time.monotonic()
    done = 0
    for project_id in project_ids:
        try:
            metrics_service.aggregate_all(project_id)
            done += 1
        except Exception as e:  # noqa: BLE001 回填失败不影响调度器启动（下轮任务重试）
            logger.warning(f'指标回填单项目失败（跳过）: project={project_id}, '
                           f'err={e.__class__.__name__}: {e}')
    logger.info(f'指标缓存回填完成: projects={done}/{len(project_ids)}, '
                f'elapsed={time.monotonic() - started:.1f}s')
    return done


def start_scheduler():
    """启动调度器（由 run_scheduler 管理命令调用；测试可复用）。"""
    if scheduler.running:
        logger.info('APScheduler 已在运行')
        return
    # 启动前清理孤儿客户端进程（只清父进程已退出的，不误杀进行中的合法任务）；
    # 清理失败不阻断调度器启动
    try:
        from apps.ui_auto.services.process_manager import cleanup_stale_client_processes
        result = cleanup_stale_client_processes()
        if result['killed']:
            logger.info(f"调度器启动前清理残留进程: {result['pids']}")
    except Exception as e:
        logger.warning(f'启动前进程清理异常（忽略，继续启动）: {e}')
    scheduler.start()
    logger.info('APScheduler 已启动')
    sync_jobs()  # 启动即对账一次，恢复 DB 中已开启的监控任务
    # US-AGENT-01：会话 TTL 过期兜底回收（run_scheduler/APScheduler 周期任务）
    from apps.ui_auto.services.recorder_service import RecordSessionService
    scheduler.add_job(
        RecordSessionService().sweep_redisless_recordings,
        'interval',
        minutes=10,
        id='session_sweeper',
        replace_existing=True,
        next_run_time=timezone.now() + datetime.timedelta(seconds=15),
    )
    # US-AGENT-03 L-2：Agent 心跳超时扫描（主动扫表，不用 Redis keyspace 通知）
    scheduler.add_job(
        scan_offline_agents_job,
        'interval',
        seconds=int(getattr(settings, 'AGENT_HEARTBEAT_SCAN_INTERVAL', 30)),
        id='agent_offline_scan',
        replace_existing=True,
        next_run_time=timezone.now() + datetime.timedelta(
            seconds=getattr(settings, 'AGENT_HEARTBEAT_SCAN_INTERVAL', 30)),
    )
    # #128 D1 批二：录制创建 operation 截止扫描（认领三信号 + 本地补偿 + 终态 7 天清理）
    from apps.ui_auto.services import record_operation_service
    scheduler.add_job(
        record_operation_service.scan_operations,
        'interval',
        seconds=int(getattr(settings, 'RECORD_OPERATION_SCAN_INTERVAL', 60)),
        id='record_operation_scan',
        replace_existing=True,
        next_run_time=timezone.now() + datetime.timedelta(seconds=30),
    )
    # #128 D2：合并 operation 仅接管过期 pending，不重复执行存活或终态
    from apps.ui_auto.services import element_merge
    scheduler.add_job(
        element_merge.scan_expired_operations,
        'interval',
        seconds=int(getattr(settings, 'ELEMENT_MERGE_SCAN_INTERVAL', 30)),
        id='element_merge_operation_scan',
        replace_existing=True,
        next_run_time=timezone.now() + datetime.timedelta(seconds=30),
    )
    # US-ELEM-02：孤儿元素日级清理（低峰 03:17；手动入口走同一服务函数）
    scheduler.add_job(
        element_orphan_cleanup_job,
        CronTrigger(hour=3, minute=17),
        id=ORPHAN_CLEANUP_JOB_ID,
        replace_existing=True,
    )
    # #96 PR-1：下载产物日级清理（7 天保留，低峰 03:37，与孤儿清理错峰）
    scheduler.add_job(
        artifact_cleanup_job,
        CronTrigger(hour=3, minute=37),
        id=ARTIFACT_CLEANUP_JOB_ID,
        replace_existing=True,
    )
    # US-METRICS-01：指标预聚合（日 00:10 / 小时 :05）+ 启动回填（拍板 #31，
    # 延后 20s 跑一次性任务，避免大项目回填阻塞调度器启动）
    scheduler.add_job(
        metrics_daily_job,
        CronTrigger(hour=0, minute=10),
        id=METRICS_DAILY_JOB_ID,
        replace_existing=True,
    )
    scheduler.add_job(
        metrics_hourly_job,
        CronTrigger(minute=5),
        id=METRICS_HOURLY_JOB_ID,
        replace_existing=True,
    )
    # 启动回填只在真实调度进程挂一次性任务：测试进程若也挂，长跑用例可能在 20s 后被
    # 一次性任务打断（且会触碰真实 Redis）；回填逻辑本身由 metrics_startup_backfill_job 单测覆盖
    if not getattr(settings, 'TESTING', False):
        scheduler.add_job(
            metrics_startup_backfill_job,
            'date',
            run_date=timezone.now() + datetime.timedelta(seconds=20),
            id=METRICS_BACKFILL_JOB_ID,
            replace_existing=True,
        )


def stop_scheduler():
    """停止调度器。"""
    if scheduler.running:
        scheduler.shutdown(wait=False)
        logger.info('APScheduler 已停止')
