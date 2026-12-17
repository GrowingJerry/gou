"""AI 生成异步任务（Django-Q2，DB broker）。

- submit_generation_task: 提交任务（写 AIGenerationTask + async_task 推入队列）
- run_generation_task: qcluster worker 执行（调用 Provider 生成，写回结果）

状态机：queued → running → success / failed / timeout（终态不可逆）。
提示词由 prompt_builder.build_prompt 构建（2.4.1 完整提示词工程）；
Provider 输出经 output_cleaner.clean_output 剥离代码围栏后写入。
"""
import logging
import time
from typing import Optional

from django.db import transaction
from django.utils import timezone

from apps.core.ai_service.models import AIGenerationTask, AIProviderConfig
from apps.core.ai_service.output_cleaner import clean_output
from apps.core.ai_service.prompt_builder import build_prompt
from apps.core.ai_service.providers.base import (
    AIProviderError, AIProviderNotAvailable, AIProviderResponseError,
    AIProviderTimeout, get_provider_class,
)
from apps.core.ai_service.validator import (
    ScriptValidationError, validate_script, validate_steps_json,
)
from apps.core.models import Project

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = ('success', 'failed', 'timeout')

# 同用户同类型任务的并发上限（queued + running）
MAX_CONCURRENT_PER_USER_TYPE = 3


class ConcurrencyLimitError(Exception):
    """同用户同类型 AI 生成任务并发超限。"""


def _enrich_steps_element_id(payload: dict) -> dict:
    """按 (session_id, seq) 从 RecordStep 补 element_id（提交兜底）。

    前端停录后自动提交用的是内存快照，可能不含停录时刚匹配的元素外键；
    已带 element_id 的步骤不动。core→ui_auto 的 import 放函数内（模块红线同款先例：ai_service/views.py by-session）。
    """
    steps = (payload or {}).get('steps') or []
    session_id = (payload or {}).get('session_id')
    if not session_id or not steps:
        return payload
    missing = [s for s in steps if not s.get('element_id') and s.get('seq') is not None]
    if not missing:
        return payload
    try:
        from apps.ui_auto.models import RecordStep
        fk_map = dict(
            RecordStep.objects.filter(session_id=session_id).values_list('seq', 'element_id'))
        enriched = 0
        for s in missing:
            eid = fk_map.get(s['seq'])
            if eid:
                s['element_id'] = eid
                enriched += 1
        if enriched:
            logger.info(f'payload element_id 服务端补齐: session={session_id}, {enriched} 步')
    except Exception as e:  # enrich 失败不阻塞提交（故障隔离）
        logger.warning(f'payload element_id 补齐失败（忽略）: session={session_id}, {e}')
    return payload


def _transition(task: AIGenerationTask, new_status: str, **updates) -> bool:
    """状态流转（带守卫）：已是终态则拒绝流转。返回 True 表示流转成功。"""
    if task.status in TERMINAL_STATUSES:
        logger.warning(f'任务 {task.id} 已是终态 {task.status}，拒绝流转到 {new_status}')
        return False
    task.status = new_status
    if new_status == 'running' and not task.started_at:
        task.started_at = timezone.now()
    if new_status in TERMINAL_STATUSES and not task.finished_at:
        task.finished_at = timezone.now()
    for k, v in updates.items():
        setattr(task, k, v)
    task.save()
    return True


def submit_generation_task(
    project: Project,
    user,
    input_payload: dict,
    task_type: str = 'record_to_script',
    provider_name: Optional[str] = None,
) -> AIGenerationTask:
    """提交 AI 生成任务：快照当前 Provider 配置写 queued 任务 + async_task 推入队列。"""
    from django_q.tasks import async_task

    active = AIGenerationTask.objects.filter(
        user=user, task_type=task_type, status__in=('queued', 'running'),
    ).count()
    if active >= MAX_CONCURRENT_PER_USER_TYPE:
        raise ConcurrencyLimitError(
            f'同类型任务并发超限（{active}/{MAX_CONCURRENT_PER_USER_TYPE}）')

    conf = AIProviderConfig.get_solo()
    provider_name = provider_name or conf.current_provider
    input_payload = _enrich_steps_element_id(input_payload or {})

    with transaction.atomic():
        task = AIGenerationTask.objects.create(
            project=project,
            user=user,
            task_type=task_type,
            provider=provider_name,
            model_name=conf.model,
            status='queued',
            input_payload=input_payload or {},
        )

    async_task(
        'apps.core.ai_service.tasks.run_generation_task',
        task.id,
        q_options={'timeout': 1800, 'ack_failure': True},
    )
    logger.info(f'AI 任务已提交: task_id={task.id}, provider={provider_name}, model={conf.model}')
    return task


def run_generation_task(task_id: int) -> dict:
    """qcluster worker 执行任务：Provider 生成 → 清洗 → AST 校验；校验失败重试 1 次（错误回注提示词）。

    返回 {task_id, status, ...}，成功/失败均带 attempts。
    """
    # TODO(并发优化): 取任务可加 select_for_update 行锁防并发重复消费；
    # 当前 max_attempts=1 + ack_failure=True 下重复入队概率极低，后置。
    try:
        task = AIGenerationTask.objects.select_related('project').get(id=task_id)
    except AIGenerationTask.DoesNotExist:
        logger.error(f'任务 {task_id} 不存在')
        return {'task_id': task_id, 'status': 'not_found'}

    if task.status in TERMINAL_STATUSES:
        logger.warning(f'任务 {task_id} 已是终态 {task.status}，跳过')
        return {'task_id': task_id, 'status': task.status}

    if not _transition(task, 'running'):
        return {'task_id': task_id, 'status': task.status}

    start_ts = time.time()
    max_attempts = 2  # 首次 + 重试 1 次
    last_error = ''
    # 同一任务的重试复用同一 Provider 实例（按任务快照构造一次，不随重试重建）
    provider = _get_provider_for_task(task)

    for attempt in range(1, max_attempts + 1):
        try:
            prompt = build_prompt(task)
            # 重试时把上次错误回注提示词
            if attempt > 1 and last_error:
                prompt = _append_retry_hint(prompt, last_error, task.task_type)
                logger.info(f'任务 {task_id} 第 {attempt} 次尝试（含错误回注）')

            raw_output = provider.generate(prompt, context={
                'task_type': task.task_type,
                'input_payload': task.input_payload,
                'attempt': attempt,
            })

            # 清洗围栏
            output = clean_output(raw_output)
            if not output:
                raise AIProviderResponseError('模型输出经清洗后为空')

            # 校验（按 task_type 分支：脚本走 AST，意图步骤走 JSON 校验）
            steps_result = None
            try:
                if task.task_type == 'intent_to_steps':
                    steps_result = validate_steps_json(output)
                else:
                    validate_script(output)
            except ScriptValidationError as ve:
                last_error = f'输出校验失败：{ve}'
                logger.warning(f'任务 {task_id} 第 {attempt} 次校验失败：{ve}')
                if attempt < max_attempts:
                    continue  # 进入重试
                # 2 次都失败 → failed
                _transition(task, 'failed', error=last_error)
                elapsed = round(time.time() - start_ts, 2)
                logger.error(
                    f'任务 {task_id} 最终失败（{max_attempts} 次尝试）: '
                    f'elapsed={elapsed}s, reason={last_error}'
                )
                return {
                    'task_id': task_id,
                    'status': 'failed',
                    'reason': 'validation_failed',
                    'attempts': attempt,
                }

            # 成功
            elapsed = round(time.time() - start_ts, 2)
            if task.task_type == 'intent_to_steps':
                _transition(task, 'success', output_json=steps_result, error='')
            else:
                _transition(task, 'success', output_script=output, error='')
            logger.info(
                f'任务 {task_id} 成功（第 {attempt} 次尝试）: '
                f'provider={task.provider}, model={task.model_name}, '
                f'elapsed={elapsed}s, output_len={len(output)}'
            )
            return {
                'task_id': task_id,
                'status': 'success',
                'output_len': len(output),
                'attempts': attempt,
            }

        except AIProviderNotAvailable as e:
            _transition(task, 'failed', error=f'Provider 不可用: {e}')
            logger.error(f'任务 {task_id} 失败（Provider 不可用）: {e}')
            return {'task_id': task_id, 'status': 'failed', 'reason': 'not_available'}
        except AIProviderTimeout as e:
            _transition(task, 'timeout', error=f'超时: {e}')
            logger.error(f'任务 {task_id} 超时: {e}')
            return {'task_id': task_id, 'status': 'timeout'}
        except AIProviderResponseError as e:
            last_error = f'Provider 响应异常: {e}'
            logger.warning(f'任务 {task_id} 第 {attempt} 次响应异常: {e}')
            if attempt < max_attempts:
                continue
            _transition(task, 'failed', error=last_error)
            return {
                'task_id': task_id, 'status': 'failed',
                'reason': 'response_error', 'attempts': attempt,
            }
        except AIProviderError as e:
            _transition(task, 'failed', error=f'Provider 错误: {e}')
            logger.error(f'任务 {task_id} 失败（Provider 基类异常）: {e}')
            return {'task_id': task_id, 'status': 'failed', 'reason': 'provider_error'}
        except Exception as e:
            _transition(task, 'failed', error=f'未预期异常: {e}')
            logger.exception(f'任务 {task_id} 未预期异常: {e}')
            return {'task_id': task_id, 'status': 'failed', 'reason': 'unexpected'}

    # 理论上不会到这里
    return {'task_id': task_id, 'status': 'failed', 'reason': 'exhausted'}


def _append_retry_hint(prompt: str, error: str, task_type: str = 'record_to_script') -> str:
    """重试时把上次校验错误回注提示词，引导模型修正（error 截断 500 字符防超长）。"""
    if task_type == 'intent_to_steps':
        return (
            f'{prompt}\n\n'
            f'【上一次生成的 JSON 未通过校验，请修正以下问题后重新生成】\n'
            f'{error[:500]}\n\n'
            f'请严格遵守动作白名单与输出格式，重新只输出 JSON（无围栏）。'
        )
    return (
        f'{prompt}\n\n'
        f'【上一次生成的脚本未通过校验，请修正以下问题后重新生成】\n'
        f'{error[:500]}\n\n'
        f'请严格遵守平台契约与禁止清单，重新只输出 Python 代码（无围栏）。'
    )


def _get_provider_for_task(task: AIGenerationTask):
    """按任务快照（provider / model_name）实例化 Provider。"""
    conf = AIProviderConfig.get_solo()
    cls = get_provider_class(task.provider)
    return cls(
        model=task.model_name or conf.model,
        base_url=conf.base_url,
        **(conf.extra or {}),
    )
