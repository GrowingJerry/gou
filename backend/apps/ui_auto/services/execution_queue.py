"""执行队列服务：任务队列、并发预算（MAX_GLOBAL_RUNS）、进程拉起与超时监控。

启动方式：首次 enqueue 时惰性启动（不在 apps.ready() 拉线程，避免测试/migrate 起线程）。
"""
import json
import logging
import os
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path
from queue import Empty, Queue
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.ui_auto.models import TestReport
from apps.ui_auto.services.execution import ExecutionService

logger = logging.getLogger(__name__)

_QUEUE_KEY = 'exec:queue'
_PROCESSING_KEY = 'exec:processing'
_RUNNING_KEY = 'exec:running'
_RESERVATION_PREFIX = 'exec:running:claim:'
_MISSING = object()
# #105：链级变量在 TestReport.extracted_vars 中的预留键（拆出后不进 {{var.x}} 命名空间）
CHAIN_VARS_KEY = '__chain__'


def is_empty_chain_value(value) -> bool:
    """链级变量空值判定（2026-10-24 拍板）：None/空串/纯空白视为空。

    空值不生成 key、不覆盖前序同名值（防前置中途变量误抹）。
    """
    return value is None or (isinstance(value, str) and not value.strip())


def non_empty_chain_vars(values) -> dict:
    """过滤空值后的链级变量副本（同名以迭代顺序后者为准，调用方按 pre_cases 顺序合并）。"""
    return {k: v for k, v in (values or {}).items() if not is_empty_chain_value(v)}


def _host_origin(value: str) -> str:
    """host → scheme://netloc（无合法 netloc 返回空串）。

    #114：环境键值按完整地址配置；监控/自定义 host 带路径时用 origin 兜底需此归一。
    """
    try:
        parts = urlsplit(str(value or ''))
    except ValueError:
        return ''
    if not parts.scheme or not parts.netloc:
        return ''
    return f'{parts.scheme}://{parts.netloc}'


class _RunningTasks(dict):
    """运行登记表：pop/clear 与 Redis 计数释放保持同一出口。"""

    def __init__(self, on_remove):
        super().__init__()
        self._on_remove = on_remove

    def pop(self, key, default=_MISSING):
        entry = super().pop(key, _MISSING)
        if entry is _MISSING:
            if default is _MISSING:
                raise KeyError(key)
            return default
        self._on_remove(key, entry)
        return entry

    def clear(self):
        for key in list(self):
            self.pop(key)


class ExecutionQueue:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._initialized = True
        self.queue = Queue()
        self.running_tasks = self._new_running_tasks()
        self.max_concurrent = getattr(settings, 'MAX_GLOBAL_RUNS', 4)
        self.timeout_minutes = getattr(settings, 'EXECUTION_TIMEOUT_MINUTES', 30)
        self._worker_thread = None
        self._monitor_thread = None
        self._stop_event = threading.Event()
        self._startup_repaired = False  # 启动残留扫描每进程一次
        self._redis_outage_until = 0.0
        self._pending_releases = set()
        self._pending_release_lock = threading.Lock()
        self._deferred_releases = {}
        self._next_queue_recovery = 0.0

    def ensure_started(self):
        """惰性启动（首次 enqueue 时调用）；任一线程死亡则独立重启（看门狗）。

        首次启动做一次历史残留修复：重启后内存队列已空，超时滞留的
        queued/running 记录无人消费，按 cleanup_stale_runs 口径收敛终态。
        """
        self._stop_event.clear()
        if not getattr(self, '_startup_repaired', False):
            self._startup_repaired = True
            try:
                repaired = ExecutionService.cleanup_stale_runs(self.timeout_minutes)
                if repaired:
                    logger.info(f'启动扫描修复历史残留记录: {repaired} 条')
            except Exception as e:
                logger.error(f'启动残留扫描异常（不影响队列启动）: {e}')
        if not (self._worker_thread and self._worker_thread.is_alive()):
            self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
            self._worker_thread.start()
            logger.info('执行队列 worker 线程已启动')
        if not (self._monitor_thread and self._monitor_thread.is_alive()):
            self._monitor_thread = threading.Thread(target=self._monitor_loop, daemon=True)
            self._monitor_thread.start()
            logger.info('执行队列 monitor 线程已启动')

    def _new_running_tasks(self):
        return _RunningTasks(self._release_running_entry)

    def _use_redis(self) -> bool:
        """是否走 Redis 协调层（操作失败后的本地冷却期优先回退内存）。"""
        if time.monotonic() < getattr(self, '_redis_outage_until', 0.0):
            return False
        from apps.ui_auto.services.redis_runtime import is_available
        return is_available()

    def _degrade_redis(self, error):
        from apps.ui_auto.services.redis_runtime import mark_unavailable
        self._redis_outage_until = time.monotonic() + 60
        mark_unavailable()
        logger.warning(f'Redis 操作失败，本实例回退内存队列: {error}')

    def _reservation_ttl(self):
        return max(120, int((self.timeout_minutes + 5) * 60))

    def _watch_backoff(self, attempt):
        return self._stop_event.wait(min(0.01 * (2 ** attempt), 0.1))

    def _acquire_redis_slot(self, client, run_id=None):
        """原子对账并预留额度；EXEC 结果不确定时也保留 reservation 以便释放。"""
        from uuid import uuid4
        from redis.exceptions import WatchError
        reservation = f'{_RESERVATION_PREFIX}{uuid4().hex}'
        try:
            with client.pipeline() as pipe:
                for attempt in range(5):
                    try:
                        pipe.watch(_RUNNING_KEY)
                        current = int(pipe.get(_RUNNING_KEY) or 0)
                        active = len(pipe.keys(f'{_RESERVATION_PREFIX}*'))
                        if active >= self.max_concurrent:
                            if current != active:
                                pipe.multi()
                                pipe.set(_RUNNING_KEY, active)
                                pipe.execute()
                            else:
                                pipe.unwatch()
                            return None
                        payload = json.dumps({
                            'run_id': run_id,
                            'pid': os.getpid(),
                            'acquired_at': time.time(),
                        })
                        pipe.multi()
                        if current != active:
                            pipe.set(_RUNNING_KEY, active)
                        pipe.incr(_RUNNING_KEY)
                        pipe.set(reservation, payload, ex=self._reservation_ttl())
                        pipe.execute()
                        return reservation
                    except WatchError:
                        if self._watch_backoff(attempt):
                            break
                raise RuntimeError('Redis 预算预留竞争重试耗尽')
        except Exception:
            # EXEC 可能已在服务端提交；立即尝试释放，失败则进入 pending 重试。
            self._release_reservation(reservation)
            raise

    def _reconcile_redis_running(self, client):
        """以未过期 reservation 为事实源修正计数，清理重启/TTL 后的预算残留。"""
        from redis.exceptions import WatchError
        with client.pipeline() as pipe:
            for attempt in range(5):
                try:
                    pipe.watch(_RUNNING_KEY)
                    current = int(pipe.get(_RUNNING_KEY) or 0)
                    active = len(pipe.keys(f'{_RESERVATION_PREFIX}*'))
                    if current != active:
                        pipe.multi()
                        pipe.set(_RUNNING_KEY, active)
                        pipe.execute()
                    else:
                        pipe.unwatch()
                    return active
                except WatchError:
                    if self._watch_backoff(attempt):
                        break
        raise RuntimeError('Redis 运行计数对账竞争重试耗尽')

    def _release_redis_slot(self, client, reservation):
        """只有成功删除 reservation 才递减；重试有界，失败留给 pending。"""
        from redis.exceptions import WatchError
        with client.pipeline() as pipe:
            for attempt in range(5):
                try:
                    pipe.watch(_RUNNING_KEY, reservation)
                    if not pipe.get(reservation):
                        pipe.unwatch()
                        return False
                    running = int(pipe.get(_RUNNING_KEY) or 0)
                    pipe.multi()
                    pipe.delete(reservation)
                    if running > 0:
                        pipe.decr(_RUNNING_KEY)
                    else:
                        pipe.set(_RUNNING_KEY, 0)
                    pipe.execute()
                    return True
                except WatchError:
                    if self._watch_backoff(attempt):
                        break
        raise RuntimeError('Redis 计数释放竞争重试耗尽')

    def _flush_redis_releases(self, client):
        with self._pending_release_lock:
            pending = list(self._pending_releases)
        for reservation in pending:
            self._release_redis_slot(client, reservation)
            with self._pending_release_lock:
                self._pending_releases.discard(reservation)

    def _release_reservation(self, reservation):
        if not reservation:
            return
        with self._pending_release_lock:
            self._pending_releases.add(reservation)
        try:
            from apps.ui_auto.services.redis_runtime import get_client
            self._flush_redis_releases(get_client())
        except Exception as e:
            # 保留待释放 reservation，worker 在 Redis 恢复后重试。
            self._degrade_redis(e)

    def _defer_release(self, run_id, proc, reservation):
        with self._pending_release_lock:
            self._deferred_releases[reservation] = (run_id, proc)

    def _retry_deferred_releases(self):
        if not hasattr(self, '_deferred_releases'):
            return
        with self._pending_release_lock:
            deferred = list(self._deferred_releases.items())
        for reservation, (run_id, proc) in deferred:
            try:
                exit_code = proc.poll()
            except Exception as e:
                logger.warning(f'执行进程状态仍未知，保留运行计数: run_id={run_id}, {e}')
                continue
            if exit_code is None:
                continue
            with self._pending_release_lock:
                self._deferred_releases.pop(reservation, None)
            self._release_reservation(reservation)

    def _release_running_entry(self, run_id, entry):
        reservation = (entry or {}).get('_redis_reservation')
        if not reservation:
            return
        proc = entry.get('process')
        if proc is not None:
            try:
                if proc.poll() is None:
                    self._defer_release(run_id, proc, reservation)
                    return
            except Exception as e:
                logger.warning(f'执行进程状态未知，延迟释放计数: run_id={run_id}, {e}')
                self._defer_release(run_id, proc, reservation)
                return
        self._release_reservation(reservation)

    def _heartbeat_redis_reservations(self):
        reservations = [
            entry.get('_redis_reservation') for entry in self.running_tasks.values()
            if entry.get('_redis_reservation')
        ]
        if hasattr(self, '_deferred_releases'):
            with self._pending_release_lock:
                reservations.extend(self._deferred_releases)
        if not reservations or not self._use_redis():
            return
        try:
            from apps.ui_auto.services.redis_runtime import get_client
            client = get_client()
            for reservation in reservations:
                client.expire(reservation, self._reservation_ttl())
        except Exception as e:
            self._degrade_redis(e)

    def _memory_run_ids(self):
        run_ids = set()
        with self.queue.mutex:
            for task in self.queue.queue:
                try:
                    run_ids.add(task['run_id'])
                except (TypeError, KeyError):
                    continue
        return run_ids

    def _recover_queued_tasks(self):
        """从 DB 事实源补齐 queued；重复队列项由后续 DB 原子认领去重。"""
        from apps.core.token_service import generate_token

        existing = self._memory_run_ids()
        if self._use_redis():
            try:
                from apps.ui_auto.services.redis_runtime import get_client
                client = get_client()
                for raw in client.lrange(_QUEUE_KEY, 0, -1):
                    try:
                        existing.add(json.loads(raw)['run_id'])
                    except (TypeError, ValueError, KeyError):
                        continue
            except Exception as e:
                self._degrade_redis(e)
        queued = (TestReport.objects.filter(status='queued')
                  .select_related('case__project', 'created_by', 'suite_run__suite'))
        for report in queued.iterator():
            if report.id in existing:
                continue
            run_token = generate_token(
                report.project_id, subsystem='ui', created_by=report.created_by,
                deactivate_existing=False, run_id=report.id)
            case = report.case
            # US-SUITE-01：恢复时补回集级登录态（否则重启后静默退化为环境默认/匿名，
            # 违背 BR-4）；同时补齐既有的重试次数/视口/证书放行，避免恢复态与首发不一致
            suite_profile_id = None
            if report.suite_run_id and report.suite_run.suite.auth_profile_id:
                suite_profile_id = report.suite_run.suite.auth_profile_id
            self.enqueue(
                report.id, report.case_id, report.host, token=run_token,
                retry_count=case.retry_counts if case else 1,
                ignore_https_errors=bool(case and case.project.ignore_https_errors),
                viewport=case.viewport if case else None,
                suite_auth_profile_id=suite_profile_id)
            existing.add(report.id)
            logger.info(f'DB queued 恢复入队: run_id={report.id}')

    def _acknowledge_redis_task(self, task):
        raw = task.pop('_redis_raw_task', None)
        if raw is None:
            return
        try:
            from apps.ui_auto.services.redis_runtime import get_client
            get_client().lrem(_PROCESSING_KEY, 1, raw)
        except Exception as e:
            # DB 已 running/终态，恢复扫描可安全清理未确认的 processing 项。
            self._degrade_redis(e)

    def _recover_processing_tasks(self):
        """只恢复已被 BRPOPLPUSH 取走的任务，避免误补首次派发/编排中的 queued。"""
        if not self._use_redis():
            return
        from apps.ui_auto.services.redis_runtime import get_client
        client = get_client()
        existing = self._memory_run_ids()
        for raw in client.lrange(_QUEUE_KEY, 0, -1):
            try:
                existing.add(json.loads(raw)['run_id'])
            except (TypeError, ValueError, KeyError):
                continue
        for raw in client.lrange(_PROCESSING_KEY, 0, -1):
            try:
                run_id = json.loads(raw)['run_id']
            except (TypeError, ValueError, KeyError):
                client.lrem(_PROCESSING_KEY, 1, raw)
                continue
            status = TestReport.objects.filter(id=run_id).values_list('status', flat=True).first()
            if status == 'queued' and run_id not in existing:
                client.rpush(_QUEUE_KEY, raw)
                existing.add(run_id)
                logger.info(f'processing 响应丢失恢复入队: run_id={run_id}')
            # queued 已另有队列副本，或 running/终态/不存在：processing 均可安全确认。
            client.lrem(_PROCESSING_KEY, 1, raw)

    def _maybe_recover_processing_tasks(self):
        now = time.monotonic()
        if now < getattr(self, '_next_queue_recovery', 0.0):
            return
        self._next_queue_recovery = now + 30
        try:
            self._recover_processing_tasks()
        except Exception as e:
            self._degrade_redis(e)
            logger.error(f'周期恢复 processing 任务异常: {e}')

    def _has_pending_execution_work(self):
        if self.queue.qsize():
            return True
        if not self._use_redis():
            return False
        try:
            from apps.ui_auto.services.redis_runtime import get_client
            client = get_client()
            return bool(client.llen(_QUEUE_KEY) or client.llen(_PROCESSING_KEY))
        except Exception as e:
            self._degrade_redis(e)
            return False

    def recover_on_startup(self):
        """US-AGENT-01 启动恢复：计数对账 + DB queued 补队 + recording 会话失效。

        WP2：本地 worker 中断沿用既有收口；Agent 前置 attempt 不随平台进程重启释放，
        保留 attempt 等待重连，截止后由 ``agent_service.scan_prep_attempts`` 条件写收口。
        """
        from apps.ui_auto.models import RecordSession
        from apps.ui_auto.services import prep_attempt
        from apps.ui_auto.services.recorder_service import RecordSessionService

        if self._use_redis():
            try:
                from apps.ui_auto.services.redis_runtime import get_client
                self._reconcile_redis_running(get_client())
            except Exception as e:
                self._degrade_redis(e)
        try:
            self._recover_processing_tasks()
        except Exception as e:
            self._degrade_redis(e)
        self._recover_queued_tasks()
        # US-AGENT-03：Agent 托管会话不由平台进程回收（WS/心跳看门狗负责），
        # 只失效平台自建 recording/preparing 会话（preparing 不回收会永久卡在预备中）。
        # WP2 再按 prep_state.execution 明确排除 Agent 前置 attempt（等待重连/截止扫描）。
        for session in RecordSession.objects.filter(
                status__in=('recording', 'preparing'), agent__isnull=True):
            state = prep_attempt.state_of(session)
            if state.get('execution') == prep_attempt.EXECUTION_AGENT:
                logger.warning(f'启动恢复跳过 Agent 前置 attempt（等待重连/截止扫描）: '
                               f'session={session.id}, attempt={state.get("attempt_id")}')
                continue
            RecordSessionService().stop_session(session.id)
            # 平台重启后本地 worker 已不存在：中断的本地 attempt 由恢复动作显式标 lost
            # （不伪造 cleaned；浏览器可能仍是孤儿进程，不代表已正常关闭）
            row = (RecordSession.objects.filter(id=session.id)
                   .values('prep_state').first()) or {}
            state = prep_attempt.state_of(row.get('prep_state'))
            attempt_id = state.get('attempt_id')
            if (attempt_id
                    and state.get('execution') == prep_attempt.EXECUTION_LOCAL
                    and state.get('internal_phase') == prep_attempt.PHASE_CLEANUP_PENDING):
                prep_attempt.mark_cleanup(
                    session.id, attempt_id, prep_attempt.CLEANUP_LOST)
                logger.warning(f'启动恢复标记本地前置 attempt 现场丢失: '
                               f'session={session.id}, attempt={attempt_id}')
            logger.info(f'启动恢复录制会话标记失效（需重连）: session={session.id}, '
                        f'status={session.status}')
        # Agent 前置 attempt：进程重启后保留，仅对已过截止/可判定丢失的收口
        try:
            from apps.ui_auto.services import agent_service
            agent_service.scan_prep_attempts()
        except Exception as e:  # noqa: BLE001 单轮扫描失败不阻断启动恢复
            logger.warning(f'启动恢复 Agent 前置 attempt 扫描异常（忽略）: {e}')
        # 已有 queue/processing 可能全程无需 enqueue；仅确有工作时才启动线程。
        if self._has_pending_execution_work():
            self.ensure_started()

    def stop(self):
        """停止执行队列（测试用）。"""
        self._stop_event.set()
        for thread in (self._worker_thread, self._monitor_thread):
            if thread and thread.is_alive():
                thread.join(timeout=5)

    def enqueue(self, run_id: int, case_id: int, host: str, retry_count: int = 1,
                token: str = None, ignore_https_errors: bool = False, viewport: dict = None,
                injected_vars: dict = None, pre_session_state: dict = None,
                export_session_state: bool = False, suite_auth_profile_id: int = None,
                chain_vars: dict = None, chain_generate: bool = False):
        """将任务加入队列（惰性启动 worker）。

        injected_vars（#40）：编排链合并的前置提取变量，经 pre_context.json 临时文件下发；
        pre_session_state（#41）：最近成功前置的登录态导出，同文件下发；
        export_session_state（#41）：前置角色导出标记，同文件下发。
        chain_vars/chain_generate（#105）：链级变量与「前置角色可生成」标记，同文件下发。
        suite_auth_profile_id（US-SUITE-01 BR-4）：集级登录态，执行器解析链第二层。
        缺省 None/False 时不写文件、cmd 不带 --pre-context-file（零回归）。
        """
        self.ensure_started()
        task = {
            'run_id': run_id,
            'case_id': case_id,
            'host': host,
            'retry_count': retry_count,
            'token': token,
            'ignore_https_errors': ignore_https_errors,  # US-ENV-01：随任务下发执行器（BR-2 不落盘）
            'viewport': viewport,  # US-ENV-02：回放视口随任务下发（None=客户端默认 1920x1080）
            'injected_vars': injected_vars,
            'pre_session_state': pre_session_state,
            'export_session_state': export_session_state,
            'suite_auth_profile_id': suite_auth_profile_id,
            'chain_vars': chain_vars,          # #105 链级变量（前置 → 主用例）
            'chain_generate': chain_generate,  # #105 前置角色：首引用即生成
        }
        if self._use_redis():
            # US-AGENT-01：协调层 Redis 化（DB 仍是事实源，Redis 只放队列/计数器）
            payload = json.dumps(task, ensure_ascii=False)
            try:
                from apps.ui_auto.services.redis_runtime import get_client
                get_client().lpush(_QUEUE_KEY, payload)
            except Exception as e:
                # 热缓存可能仍显示可用；操作失败必须当场降级，不能让请求 500/报告滞留。
                self._degrade_redis(e)
                self.queue.put(task)
        else:
            self.queue.put(task)  # 降级：沿用进程内队列（零回归）
        logger.info(f'任务已入队: run_id={run_id}')

    def enqueue_orchestration(self, run_id: int, case_id: int, host: str, user_id: int = None,
                              trigger_type: str = 'manual', suite_auth_profile_id: int = None,
                              allow_duplicate: bool = False):
        """#39：主用例 run 已建（queued），前置链编排移交后台线程，收到请求即返回。

        线程模型跟随 worker/monitor：daemon 线程 + 线程体内吞异常（异常兜底置 failed）。
        trigger_type 与主报告同来源，透传到编排中创建的前置 run（#54）。
        suite_auth_profile_id（US-SUITE-01）：集级登录态，透传到前置与主用例两个派发点。
        allow_duplicate（US-SUITE-01 AC 边界 2）：集运行的前置也绕开「同用例执行中」守卫，
        否则并发第二个 SuiteRun 的前置会 409 重试后 blocked。
        """
        self.ensure_started()
        threading.Thread(
            target=self._run_orchestration,
            args=(run_id, case_id, host, user_id, trigger_type, suite_auth_profile_id,
                  allow_duplicate),
            daemon=True,
        ).start()
        logger.info(f'前置链编排已移交后台线程: run_id={run_id}, case_id={case_id}')

    def _run_orchestration(self, run_id: int, case_id: int, host: str, user_id: int = None,
                           trigger_type: str = 'manual', suite_auth_profile_id: int = None,
                           allow_duplicate: bool = False):
        """编排线程体：按序执行前置链，全过则铸 run 级 Token 入队本用例；
        任一前置未过 → 主报告置 blocked 并落 pre_runs 留痕（本用例不入队）。"""
        from django.contrib.auth.models import User

        from apps.core.token_service import generate_token
        from apps.ui_auto.models import TestCase
        # 局部导入：pre_case_runner 模块级引用本模块 executor，顶层导入会成环
        from apps.ui_auto.services import pre_case_runner

        pre_runs = []
        try:
            case = TestCase.objects.select_related('project').filter(id=case_id).first()
            report = TestReport.objects.filter(id=run_id).first()
            if not case or not report:
                logger.warning(f'编排终止：用例或运行记录不存在 run_id={run_id}, case_id={case_id}')
                return
            if report.status != 'queued':
                logger.info(f'编排跳过：run_id={run_id} 已是 {report.status}')
                return
            user = User.objects.filter(id=user_id).first() if user_id else None

            for pre_id in list(case.pre_cases or []):
                pre_case = TestCase.objects.filter(id=pre_id, project_id=case.project_id).first()
                if pre_case is None:
                    pre_runs.append({'run_id': None, 'case_id': pre_id, 'name': f'用例#{pre_id}',
                                     'status': 'failed', 'error': '前置用例不存在或已删除'})
                    self._block_orchestrated_run(run_id, pre_runs)
                    return
                # 单前置执行/409 重试/终态等待复用 pre_case_runner 既有口径
                entry, ok = pre_case_runner._execute_pre_case(
                    case, pre_case, host, user, trigger_type=trigger_type,
                    suite_auth_profile_id=suite_auth_profile_id,
                    allow_duplicate=allow_duplicate)
                pre_runs.append(entry)
                if not ok:
                    self._block_orchestrated_run(run_id, pre_runs)
                    return

            # 前置全过：铸 run 级 Token（#53 绑定本 run，终态即吊销）入队本用例
            # 审核 P6：编排链尾回查主报告状态——abort 撞窗时不再铸永不吊销的 Token
            current = TestReport.objects.filter(id=run_id).values_list('status', flat=True).first()
            if current != 'queued':
                logger.info(f'编排链尾主报告已非 queued（{current}），不铸 Token 不入队: run_id={run_id}')
                # abort 撞窗出口：已成功前置的登录态导出不再被消费，即焚防滞留
                self._burn_pre_session_exports(pre_runs)
                return
            # #40/#41/#105：收集成功前置 run 的提取变量、登录态导出与链级变量，随主用例任务下发
            injected_vars, pre_session_state, chain_vars = self._collect_pre_context(pre_runs)
            run_token = generate_token(case.project_id, subsystem='ui', created_by=user,
                                       deactivate_existing=False, run_id=run_id)
            self.enqueue(run_id, case.id, host, retry_count=case.retry_counts, token=run_token,
                         ignore_https_errors=case.project.ignore_https_errors,
                         viewport=case.viewport,  # US-ENV-02 录制视口下发（NULL=客户端回退默认）
                         injected_vars=injected_vars, pre_session_state=pre_session_state,
                         chain_vars=chain_vars,
                         suite_auth_profile_id=suite_auth_profile_id)
            # #41 安全口径：登录态导出含凭证，主用例派发后立即清空前置 run 的导出字段（即焚）
            self._burn_pre_session_exports(pre_runs)
            if pre_runs:
                # 留痕落到主 run（filter.update 不触碰执行器并发推进的 status 等字段）
                TestReport.objects.filter(id=run_id).update(
                    pre_runs=pre_runs, updated_at=timezone.now())
        except Exception:
            logger.exception(f'前置链编排异常: run_id={run_id}')
            # 异常兜底出口：已成功前置的登录态导出不再被消费，即焚防滞留
            self._burn_pre_session_exports(pre_runs)
            try:
                ExecutionService.transition_status(run_id, 'failed')
            except Exception:
                logger.exception(f'编排异常兜底置 failed 失败: run_id={run_id}')

    @staticmethod
    def _burn_pre_session_exports(pre_runs: list):
        """#41 即焚：清空前置 run 的 session_state_export（含凭证，消费/废弃后不落库滞留）。

        幂等：只清仍有导出的行；pre_runs 为空或无 run_id 时零操作。
        四个挂点：主用例派发后 / 前置失败置 blocked / abort 撞窗 / 编排异常兜底。
        """
        run_ids = [e['run_id'] for e in (pre_runs or []) if e.get('run_id')]
        if not run_ids:
            return
        try:
            cleared = TestReport.objects.filter(
                id__in=run_ids, session_state_export__isnull=False,
            ).update(session_state_export=None, updated_at=timezone.now())
            if cleared:
                logger.info(f'前置登录态导出已清空（即焚）: run_ids={run_ids}, 清空 {cleared} 条')
        except Exception:
            logger.exception(f'前置登录态导出即焚失败: run_ids={run_ids}')

    @staticmethod
    def _block_orchestrated_run(run_id: int, pre_runs: list):
        """前置未通过：主报告 queued → blocked（含前置留痕，本用例不入队）。

        已成功前置的登录态导出不再被消费，置 blocked 出口一并未遂即焚。"""
        ExecutionQueue._burn_pre_session_exports(pre_runs)
        try:
            ExecutionService.transition_status(run_id, 'blocked', pre_runs=pre_runs)
        except Exception:
            logger.exception(f'主报告置 blocked 失败: run_id={run_id}')

    @staticmethod
    def _collect_pre_context(pre_runs: list):
        """#40/#41/#105：从成功前置 run 收集注入上下文。

        返回 (injected_vars, pre_session_state, chain_vars)：
        - injected_vars：按 pre_cases 顺序合并各前置的 extracted_vars（同名后者覆盖）；
          预留键 __chain__ 在此拆出，不进入 {{var.x}} 命名空间；
        - pre_session_state：顺序上最近一个成功且有登录态导出的前置 run 的导出物；
          空壳导出（cookies/origins 均空）不采用——不挤掉 AuthProfile 注入（审核 P5）。
        - chain_vars（#105）：按 pre_cases 顺序合并链级变量（同名后者覆盖）；
        无内容时均为 None（任务 dict 不带，零回归）。
        """
        success_ids = [e['run_id'] for e in pre_runs
                       if e.get('status') == 'success' and e.get('run_id')]
        injected_vars = {}
        chain_vars = {}
        pre_session_state = None
        if success_ids:
            rows = {
                row['id']: row
                for row in TestReport.objects.filter(id__in=success_ids)
                .values('id', 'extracted_vars', 'session_state_export')
            }
            for rid in success_ids:  # success_ids 继承 pre_runs 顺序（= pre_cases 顺序）
                ev = (rows.get(rid) or {}).get('extracted_vars')
                if isinstance(ev, dict) and ev:
                    ev = dict(ev)
                    chain_part = ev.pop(CHAIN_VARS_KEY, None)
                    if isinstance(chain_part, dict):
                        chain_vars.update(non_empty_chain_vars(chain_part))
                    injected_vars.update(ev)
            for rid in reversed(success_ids):
                ss = (rows.get(rid) or {}).get('session_state_export')
                # 审核 P5：空壳 {'cookies': [], 'origins': []} 不算登录态，继续向前找
                if isinstance(ss, dict) and (ss.get('cookies') or ss.get('origins')):
                    pre_session_state = ss
                    break
        return injected_vars or None, pre_session_state, chain_vars or None

    def _worker_loop(self):
        """工作线程主循环：预算内从队列取任务拉起。"""
        while not self._stop_event.is_set():
            try:
                self._worker_once()
            except Exception as e:
                logger.error(f'工作线程异常: {e}')
                self._stop_event.wait(1)

    def _has_local_recovery_work(self):
        if self.queue.qsize():
            return True
        return any(
            not entry.get('_redis_reservation')
            for entry in self.running_tasks.values()
        )

    def _worker_once(self):
        # Redis 恢复后先排空本实例内存队列/未纳管进程，避免本地任务饥饿或被预算无视。
        use_redis = self._use_redis() and not self._has_local_recovery_work()
        raw_task = None
        if use_redis:
            try:
                from apps.ui_auto.services.redis_runtime import get_client
                client = get_client()
                self._flush_redis_releases(client)
                # LPUSH 入队 + 右侧阻塞取出：Redis 5/7 同一路径保证 FIFO。
                item = client.brpoplpush(_QUEUE_KEY, _PROCESSING_KEY, timeout=1)
            except Exception as e:
                self._degrade_redis(e)
                self._stop_event.wait(1)
                return
            if item is None:
                return
            raw_task = item
            task = json.loads(raw_task)
            task['_redis_raw_task'] = raw_task
        else:
            if len(self.running_tasks) >= self.max_concurrent:
                self._stop_event.wait(1)
                return
            try:
                task = self.queue.get(timeout=1)
            except Empty:
                return

        report = TestReport.objects.filter(id=task['run_id']).first()
        if not report or report.status != 'queued':
            logger.warning(f"任务 {task['run_id']} 状态异常，跳过执行")
            self._acknowledge_redis_task(task)
            return

        if use_redis:
            try:
                reservation = self._acquire_redis_slot(client, run_id=task['run_id'])
                if reservation is None:
                    # 预算已满时 RPUSH 回右侧，恢复项仍比后续新任务先消费。
                    client.rpush(_QUEUE_KEY, raw_task)
                    client.lrem(_PROCESSING_KEY, 1, raw_task)
                    task.pop('_redis_raw_task', None)
                    self._stop_event.wait(1)
                    return
            except Exception as e:
                # 已 BRPOPLPUSH 的任务保留 processing 恢复副本，同时转内存保证本实例继续执行。
                self.queue.put(task)
                self._degrade_redis(e)
                self._stop_event.wait(1)
                return
            task['_redis_reservation'] = reservation

        logger.info(f'工作线程取到任务: run_id={task["run_id"]}')
        self._execute_reserved_task(task)

    @staticmethod
    def _claim_queued_run(run_id):
        """条件 UPDATE 原子认领；Redis/内存重复任务只允许一个 worker 进入 Popen。"""
        now = timezone.now()
        return TestReport.objects.filter(
            id=run_id, status='queued',
        ).update(status='running', started_at=now, updated_at=now) == 1

    @staticmethod
    def _mark_claimed_run_pid(run_id, run_pid):
        updated = TestReport.objects.filter(id=run_id, status='running').update(
            run_pid=run_pid, updated_at=timezone.now())
        if updated != 1:
            raise ValidationError(f'认领任务已非 running: run_id={run_id}')

    def _execute_reserved_task(self, task):
        claim_checked = False
        try:
            claimed = self._claim_queued_run(task['run_id'])
            claim_checked = True
            if not claimed:
                logger.info(f"任务已被其他 worker 认领或已终态，跳过: run_id={task['run_id']}")
                return
            task['_dispatch_claimed'] = True
            self._execute_task(task)
        finally:
            if claim_checked:
                self._acknowledge_redis_task(task)
            task.pop('_dispatch_claimed', None)
            # 未移交 running_tasks 的 reservation 属于拉起前早退/拉起失败，立即释放。
            reservation = task.pop('_redis_reservation', None)
            if reservation:
                self._release_reservation(reservation)

    def _execute_task(self, task):
        """拉起客户端子进程执行单个任务。"""
        run_id, case_id, host = task['run_id'], task['case_id'], task['host']
        retry = task.get('retry_count', 1)
        token = task.get('token')

        # 审核 P5：拉起前复检；worker 认领路径应为 running，直接调用旧路径应为 queued。
        claimed = task.get('_dispatch_claimed', False)
        expected_status = 'running' if claimed else 'queued'
        from apps.ui_auto.models import TestReport as _TR
        current = _TR.objects.filter(id=run_id).values_list('status', flat=True).first()
        if current != expected_status:
            logger.info(f'任务拉起前状态已变（{current}），不拉起: run_id={run_id}')
            return

        backend_dir = Path(__file__).resolve().parents[3]  # services → ui_auto → apps → backend
        client_dir = backend_dir / 'client_runtime'
        tools_path = client_dir / 'public' / 'tools.py'

        cmd = [
            sys.executable, str(tools_path),
            '--server', settings.PLATFORM_BASE_URL,
            '--case-id', str(case_id),
            '--run-id', str(run_id),  # 客户端凭它回传执行结果（P4-L1 链路补全）
            '--host', host,
            '--retry', str(retry),
        ]
        if token:
            cmd.append(f'--token={token}')
        # US-ENV-01：HTTPS 证书放行随任务下发（BR-2 执行器内存使用不落盘；缺失默认关，边界 3）
        if task.get('ignore_https_errors'):
            cmd.append('--ignore-https-errors')

        # US-ENV-02：回放视口随任务下发（录制时配置；缺失/宽高强转失败则不带，
        # 客户端回退默认 1920x1080 不阻断——story 边界 4）
        viewport = task.get('viewport')
        if viewport:
            try:
                vp_w, vp_h = int(viewport['width']), int(viewport['height'])
                cmd.extend(['--viewport', f'{vp_w}x{vp_h}'])
            except (KeyError, TypeError, ValueError):
                logger.warning(f'viewport 参数非法（{viewport}），按客户端默认视口执行: run_id={run_id}')

        # 用例已上传脚本则下发路径（.py/.xlsx 由客户端按扩展名分派执行）
        from apps.ui_auto.models import TestCase
        case = TestCase.objects.select_related('project').filter(id=case_id).first()
        # #114：项目环境键值（{{env.x}} 生产者）——按本次 run 的 host 取对应组，
        # 经 pre_context.json 下发客户端；host 尾斜杠差异兼容
        env_vars = None
        if case:
            env_map = case.project.env_vars if isinstance(case.project.env_vars, dict) else {}
            target_host = str(host or '').strip().rstrip('/')
            for url, pairs in env_map.items():
                if (str(url or '').strip().rstrip('/') == target_host
                        and isinstance(pairs, dict) and pairs):
                    env_vars = pairs
                    break
            if env_vars is None and env_map:
                # 监控/自定义 host 带路径时按 origin 兜底；仅当同源只有一条配置才采用，
                # 避免把同源不同路径的环境键值张冠李戴
                target_origin = _host_origin(target_host)
                if target_origin:
                    same_origin = [
                        pairs for url, pairs in env_map.items()
                        if isinstance(pairs, dict) and pairs
                        and _host_origin(str(url or '').strip().rstrip('/')) == target_origin
                    ]
                    if len(same_origin) == 1:
                        env_vars = same_origin[0]
        if case and case.script_name:
            script_path = (Path(settings.CLIENT_ROOT)
                           / f'client_{case.project_id}' / 'cases' / case.script_name)
            cmd.extend(['--script', str(script_path)])
        else:
            logger.warning(f'用例 {case_id} 未上传脚本，客户端将无可执行内容')

        # 逐步截图开关（用例级）：开启后客户端按 --screenshot-mode all 每步记录截图
        if case and getattr(case, 'screenshot_all', False):
            cmd.extend(['--screenshot-mode', 'all'])

        # 登录态解析：anonymous → 用例覆盖 → 集覆盖 → 环境默认 → 自然匿名；
        # 单跑/批量/监控/试跑同一解析点，临时用例复制会话三态策略；
        # 任务参数只带 profile_id，storage_state 由执行器经 B8 拉取（R-4 红线）
        if case:
            from apps.ui_auto.services.auth_resolve import resolve_auth_profile
            suite_profile = None
            suite_profile_id = task.get('suite_auth_profile_id')
            if suite_profile_id:
                # US-SUITE-01 BR-4：集级登录态（再按 host 匹配才生效；跨项目一律忽略）
                from apps.ui_auto.models import AuthProfile
                suite_profile = AuthProfile.objects.filter(
                    id=suite_profile_id, project_id=case.project_id).first()
            profile = resolve_auth_profile(case=case, host=host, suite_profile=suite_profile)
            if profile:
                cmd.extend(['--auth-profile-id', str(profile.id)])

        logger.info(f'启动客户端: run_id={run_id} cmd=...tools.py --case-id {case_id} --host {host}')
        # #40/#41 编排上下文经临时文件下发子进程（凭证/变量不进 cmd/env，防进程列表侧泄）：
        # 有任一注入内容时写 client_runtime/reports/run_<run_id>/pre_context.json（只放有值的键），
        # cmd 带 --pre-context-file；文件随 run 终态物理删除（transition_status 钩子
        # 与 cleanup_stale_runs 旁路）。无注入内容不写文件（零回归）。
        injected_vars = task.get('injected_vars')
        pre_session_state = task.get('pre_session_state')
        if case and case.auth_mode == 'anonymous':
            pre_session_state = None
        chain_vars = task.get('chain_vars')
        chain_generate = bool(task.get('chain_generate'))
        if (injected_vars or pre_session_state or task.get('export_session_state')
                or chain_vars or chain_generate or env_vars):
            pre_context = {}
            if injected_vars:
                pre_context['injected_vars'] = injected_vars
            if pre_session_state:
                pre_context['pre_session_state'] = pre_session_state
            if task.get('export_session_state'):
                pre_context['export_session_state'] = True
            if chain_vars:
                pre_context['chain_vars'] = chain_vars
            if chain_generate:
                pre_context['chain_generate'] = True
            if env_vars:
                pre_context['env_vars'] = env_vars  # #114：{{env.x}} 取值来源
            context_path = client_dir / 'reports' / f'run_{run_id}' / 'pre_context.json'
            try:
                context_path.parent.mkdir(parents=True, exist_ok=True)
                context_path.write_text(
                    json.dumps(pre_context, ensure_ascii=False), encoding='utf-8')
                try:
                    os.chmod(context_path, 0o600)  # 尽力而为（Windows 仅只读位语义）
                except OSError:
                    pass
            except OSError:
                # 写文件失败不静默降级：不拉起子进程，直接收口 failed
                logger.exception(f'编排上下文文件写入失败，不拉起子进程: run_id={run_id}, '
                                 f'path={context_path}')
                ExecutionService.transition_status(run_id, 'failed')
                return
            cmd.extend(['--pre-context-file', str(context_path)])
        # 客户端 stdout/stderr 重定向到每 run 日志文件：1) 避免 PIPE 无人读取导致
        # 子进程输出超缓冲后死锁；2) 保留执行日志便于排障（随项目删除级联清理）
        log_stream = None
        try:
            if case:
                log_dir = Path(settings.CLIENT_ROOT) / f'client_{case.project_id}' / 'logs'
                log_dir.mkdir(parents=True, exist_ok=True)
                log_stream = open(log_dir / f'run_{run_id}.log', 'w',
                                  encoding='utf-8', errors='replace')
            proc = subprocess.Popen(
                cmd, cwd=str(client_dir),
                stdout=log_stream or subprocess.DEVNULL,
                stderr=subprocess.STDOUT, text=True,
            )
        except Exception as e:
            logger.error(f'启动客户端失败: {e}')
            ExecutionService.transition_status(run_id, 'failed')
            return
        finally:
            if log_stream:
                log_stream.close()  # 父进程关闭句柄，子进程已继承副本

        entry = {
            'process': proc,
            'started_at': timezone.now(),
            'case_id': case_id,
            'host': host,
        }
        reservation = task.pop('_redis_reservation', None)
        if reservation:
            entry['_redis_reservation'] = reservation
        self.running_tasks[run_id] = entry
        try:
            if claimed:
                self._mark_claimed_run_pid(run_id, proc.pid)
            else:
                ExecutionService.transition_status(run_id, 'running', run_pid=proc.pid)
        except ValidationError:
            # 拉起后目标已终态（abort/极速回传撞窗）——终止刚启动的子进程，不覆盖终态。
            logger.warning(f'拉起后目标已终态（abort 撞窗），终止刚启动的子进程: run_id={run_id}')
            proc.terminate()
            self.running_tasks.pop(run_id, None)
            return
        logger.info(f'任务运行中: run_id={run_id}, pid={proc.pid}')

    def _monitor_once(self):
        """监控单次迭代：续租运行 reservation、处理延迟释放、退出与超时。"""
        self._retry_deferred_releases()
        self._heartbeat_redis_reservations()
        to_remove = []
        for run_id, task in list(self.running_tasks.items()):
            proc = task['process']
            poll = proc.poll()
            if poll is not None:
                self._handle_process_exit(run_id, poll)
                to_remove.append(run_id)
                continue
            if timezone.now() - task['started_at'] > timedelta(minutes=self.timeout_minutes):
                logger.warning(f'任务 {run_id} 超时（{self.timeout_minutes}分钟），强制终止')
                try:
                    proc.terminate()
                    proc.wait(timeout=5)
                except Exception:
                    proc.kill()
                ExecutionService.transition_status(run_id, 'timeout')
                to_remove.append(run_id)
        for run_id in to_remove:
            self.running_tasks.pop(run_id, None)

    def _monitor_loop(self):
        """监控线程主循环（单任务异常不得杀死线程）。"""
        while not self._stop_event.is_set():
            time.sleep(5)
            try:
                self._monitor_once()
                # 兜底：清理超时记录，并恢复响应丢失后仍留在 processing 的任务。
                ExecutionService.cleanup_stale_runs(self.timeout_minutes)
                self._maybe_recover_processing_tasks()
            except Exception as e:
                logger.error(f'监控线程异常（已吞没，继续运行）: {e}')

    def _handle_process_exit(self, run_id: int, exit_code: int):
        """进程退出处理：无论 exit_code 是否为零，复查 DB 状态兜底终态。

        exit 0 也可能未回传（网络瞬断 / 脚本中途 sys.exit(0) 跳过 report_result），
        仍处 queued/running 即按「子进程退出但未回传」置 failed，消除 30 分钟
        看门狗兜底前的锁死窗口；回传已先行落终态则跳过，避免重复转换。
        """
        logger.info(f'进程退出: run_id={run_id}, exit_code={exit_code}')
        row = TestReport.objects.filter(id=run_id).values('status', 'project_id').first()
        current = row['status'] if row else None
        if current in ('queued', 'running'):
            logger.warning(
                f'子进程已退出(code={exit_code})但未回传测试结果，'
                f'执行队列自动收敛终态: run_id={run_id}')
            # 未回传时报告本无任何失败信息（0/0/0 + 空报告），页面只剩「失败」；
            # 这里补一条可见原因，指向客户端日志，避免用户无从排查
            log_hint = f'client_{row["project_id"]}/logs/run_{run_id}.log'
            ExecutionService.transition_status(run_id, 'failed', error_info={
                'reason': 'other',
                'message': (
                    f'客户端进程已退出（exit_code={exit_code}）但未回传执行结果；'
                    f'请查看客户端日志 {log_hint}（常见原因：回连平台地址不可达或回传被拒）'
                ),
            })
        else:
            logger.info(f'run_id={run_id} 已是终态（{current}），跳过退出标记')

    def get_queue_status(self) -> dict:
        """队列状态（监控/调试用）。"""
        base = {
            'queue_size': self.queue.qsize(),
            'running_count': len(self.running_tasks),
            'max_concurrent': self.max_concurrent,
            'running_tasks': list(self.running_tasks.keys()),
        }
        if self._use_redis():
            try:
                from apps.ui_auto.services.redis_runtime import get_client
                client = get_client()
                base.update({
                    'queue_size': client.llen(_QUEUE_KEY),
                    'running_count': int(client.get(_RUNNING_KEY) or 0),
                    'backend': 'redis',
                })
                return base
            except Exception as e:
                self._degrade_redis(e)
        base['backend'] = 'memory'
        return base


# 全局单例
executor = ExecutionQueue()
