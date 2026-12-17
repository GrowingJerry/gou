"""候选定位历史成功统计（US-REPAIR-04）：信号回流 + 权重计算 + run 步骤聚合。

信号来源：自愈回写（success）/ 报告页人工采纳（manual）/ 执行结果聚合
（report_result 终态后读 steps.jsonl 记 success/fail）。weight 供读端点按
相似度×权重 排序候选；冷启动（样本<3 或无记录）权重恒 1.0，行为与存量一致。
"""
import json
import logging
import re
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from apps.ui_auto.models import Element, ElementCandidateStat, ElementChangeLog

logger = logging.getLogger(__name__)

DECAY_DAYS = 14  # 距上次信号超过此天数，计数先减半（整除）再累计（惰性衰减）

# 「（fallback 生效：候选#N method=value）」——标注恒在结果串末尾，value 贪婪到
# 最后一个全角括号（xpath 等含半角括号不受影响）；value 超 80 字符被截断时末尾带 …
_FALLBACK_RE = re.compile(r'（fallback 生效：候选#(\d+) ([^=]+)=(.*)）')
# 旧客户端（archive/*.zip 存量分发）标注无 =value：「（fallback 生效：候选#N method）」——
# 审核问题1：不得落到普通成功行误判主定位成功（错向信号）；只记主定位 fail，跳过候选
_FALLBACK_OLD_RE = re.compile(r'（fallback 生效：候选#(\d+) ([^=）]+)）')

# 定位类失败特征（Playwright 等待超时/严格模式）；断言等业务失败不计入定位统计
_LOCATOR_FAIL_MARKERS = ('waiting for', 'Timeout', 'strict mode')


def norm_value(v):
    """定位值归一化：任意空白串坍缩为单个空格（统计键口径，不改元素库原值）。"""
    return ' '.join(str(v or '').split())


def record_signal(element, method, value, kind):
    """记录一条候选定位信号（kind ∈ success/fail/manual），惰性衰减后累计。

    行锁读改写（select_for_update 包事务）：并发跑同项目用例撞同键不丢计数
    （审核问题3）。随调用方事务嵌套为 savepoint，提交/回滚口径不变。
    """
    from django.db import transaction

    now = timezone.now()
    with transaction.atomic():
        stat, _created = ElementCandidateStat.objects.get_or_create(
            element=element, method=method or '', value=norm_value(value))
        # get_or_create 不加锁，拿到主键后行锁重取再改
        stat = ElementCandidateStat.objects.select_for_update().get(pk=stat.pk)
        if stat.last_signal_at and (now - stat.last_signal_at).days > DECAY_DAYS:
            stat.success_count //= 2
            stat.fail_count //= 2
            stat.consecutive_fails //= 2
        if kind == 'success':
            stat.success_count += 1
            stat.consecutive_fails = 0
            stat.last_success_at = now
        elif kind == 'fail':
            stat.fail_count += 1
            stat.consecutive_fails += 1
        elif kind == 'manual':
            stat.manual_count += 1
            stat.consecutive_fails = 0
        else:
            raise ValueError(f'未知信号类型: {kind}')
        stat.last_signal_at = now
        stat.save()
    return stat


def weight_of(stat):
    """历史成功率 → 排序权重（纯函数）：samples<3 冷启动恒 1.0；
    人工采纳按 2 倍计入分子分母（强正信号）；连续失败 >=3 权重减半。"""
    samples = stat.success_count + stat.fail_count
    if samples < 3:
        return 1.0
    rate = (stat.success_count + 2 * stat.manual_count) / (samples + 2 * stat.manual_count)
    w = min(max(0.7 + 0.6 * rate, 0.7), 1.3)
    if stat.consecutive_fails >= 3:
        w *= 0.5
    return round(w, 4)


def stats_payload(stat):
    """单条统计的透出载荷（weight 随附，读端点排序直接取用）。"""
    samples = stat.success_count + stat.fail_count
    denominator = samples + 2 * stat.manual_count
    rate = round((stat.success_count + 2 * stat.manual_count) / denominator, 4) \
        if denominator else 0.0
    return {
        'success': stat.success_count,
        'fail': stat.fail_count,
        'manual': stat.manual_count,
        'samples': samples,
        'rate': rate,
        'weight': weight_of(stat),
    }


def stats_map_for_element(element):
    """该元素全部统计 → {f'{method}|{value}': stats_payload}（value 为库存归一化值）。"""
    return {
        f'{stat.method}|{stat.value}': stats_payload(stat)
        for stat in element.candidate_stats.all()
    }


def aggregate_run_steps(report):
    """聚合一次运行的 steps.jsonl 定位信号（US-REPAIR-04 执行回流）。

    口径：成功行 → 主定位 success+1（本 run 自愈已回写的定位跳过——回写通道
    已计，防双计数，审核问题4）；「fallback 生效」行 → 主定位 fail+1 且命中
    候选在被救元素键上 success+1（问题5：消费端按被救元素 locators 查权重）；
    旧客户端无 value 标注 → 只记主定位 fail（问题1，不错向计成功）；定位类失败行
    （waiting for / Timeout / strict mode）→ 主定位 fail+1；其余失败（断言等）
    不计。元素匹配 = 项目内 (method, value 原值) 唯一命中，无命中/多命中/
    label 无 '=' 跳过。试跑临时用例（is_temp）不计；文件缺失/坏行静默。
    幂等：stats_aggregated_at 已置则跳过（report_result 重复回传不重计）。
    """
    if report.case_id and report.case and report.case.is_temp:
        return  # 试跑非真实执行质量信号（VERIFY-01）
    if report.stats_aggregated_at:
        return  # 幂等：重复回传不全量重计
    path = (Path(settings.BASE_DIR) / 'client_runtime' / 'reports'
            / f'run_{report.id}' / 'steps.jsonl')
    if not path.exists():
        return
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError as e:
        logger.warning(f'候选统计读取 steps.jsonl 失败: run={report.id}, err={e}')
        return
    # N+1 收口：项目元素一次载入建索引（200 步用例不再逐行查库）
    elem_index_map = {}
    for el in Element.objects.filter(project_id=report.project_id).only('id', 'method', 'value'):
        elem_index_map.setdefault((el.method, el.value), []).append(el)
    # 本 run 自愈回写过的定位（聚合侧跳过对应成功行，信号已由回写通道计）
    healed_keys = set(
        ElementChangeLog.objects.filter(run_id=report.id, source='auto')
        .values_list('new_method', 'new_value'))
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue  # 半行写入/坏行跳过
        try:
            _aggregate_step_row(report, row, elem_index_map, healed_keys)
        except Exception:  # noqa: BLE001 单行异常不阻断整体聚合
            logger.exception(f'候选统计聚合单行失败: run={report.id}')
    report.stats_aggregated_at = timezone.now()
    report.save(update_fields=['stats_aggregated_at', 'updated_at'])


def _aggregate_step_row(report, row, elem_index_map, healed_keys):
    result = str(row.get('result') or '')
    label = str(row.get('target') or row.get('label') or '')
    if not result or not label:
        return

    fallback = _FALLBACK_RE.search(result)
    if fallback:
        # 备用链救回：主定位 fail + 命中候选在被救元素键上 success
        pri_method, _sep, pri_value = _split_label(label)
        rescued = _unique_element(elem_index_map, pri_method, pri_value)
        if rescued is None:
            return
        record_signal(rescued, rescued.method, rescued.value, 'fail')
        cand_method, cand_value = fallback.group(2), fallback.group(3)
        if cand_value.endswith('…'):
            return  # value 被 80 字符截断，非完整定位，跳过候选记录
        record_signal(rescued, cand_method, cand_value, 'success')
        return
    if _FALLBACK_OLD_RE.search(result):
        # 旧客户端标注（无 =value）：只记主定位 fail，候选无法精确键不计
        _record_label_signal(report, label, 'fail', elem_index_map)
        return

    if result.startswith('成功'):
        method, sep, value = _split_label(label)
        if sep and (method, value) in healed_keys:
            return  # 本 run 自愈回写后的重试成功行：回写通道已计，跳过防双计数
        _record_unique_element_signal(report, method, value, 'success', elem_index_map)
        return

    if (result.startswith('失败:') or result.startswith('失败：')) and any(
            marker in result for marker in _LOCATOR_FAIL_MARKERS):
        _record_label_signal(report, label, 'fail', elem_index_map)


def _split_label(label):
    """label（{method}={value}）按首个 '=' 切出定位（value 可含 '='）。"""
    method, sep, value = label.partition('=')
    return method, sep, value


def _unique_element(elem_index_map, method, value):
    """项目内 (method, value 原值) 唯一命中才返回元素，否则 None（防误计）。"""
    if not method:
        return None
    hits = elem_index_map.get((method, value), [])
    return hits[0] if len(hits) == 1 else None


def _record_label_signal(report, label, kind, elem_index_map):
    method, sep, value = _split_label(label)
    if not sep:
        return
    _record_unique_element_signal(report, method, value, kind, elem_index_map)


def _record_unique_element_signal(report, method, value, kind, elem_index_map):
    element = _unique_element(elem_index_map, method, value)
    if element is None:
        return
    record_signal(element, method, value, kind)
