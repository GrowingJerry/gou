"""元素库治理服务（US-ELEM-02）：手动合并 / 失效分组 / 疑似重复 / 孤儿清理。

- 合并：影响面预览（复用 `element_repair.build_impact`）+ 项目内全部步骤改绑 +
  源元素逻辑退役，审计写在目标元素上（源 id/名称/operation 进 detail）；
- 脚本引用是硬阻断（R-4）：落盘脚本把元素 id 硬编码在调用参数里，脚本扫描失败或
  `script_refs` 非空均阻断，不放行影响面不明的合并；
- 疑似重复：优先复用自愈相似度 `element_similarity(tag_html)`；存量/手动元素没有
  HTML 快照时退回定位值文本相似度（同 method 才比对），只读不落库；
- 孤儿清理：auto_created=True ∧ 无步骤/自愈留痕/候选统计引用 ∧ updated_at 早于
  7 天（M-4 近似口径：只看元素自身更新时间，无法感知「7 天内曾引用但已解绑」）；
- 合并/删除/清理都写 ElementChangeLog：element 为 SET_NULL，删元素后日志靠
  element_name/project 快照保留。
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.ui_auto.models import (
    Element, ElementCandidateStat, ElementChangeLog, ElementMergeOperation, HealCandidate,
    RecordStep,
)
from apps.ui_auto.services.element_repair import _script_refs, build_impact
from client_runtime.public.self_healing import compute_similarity, element_similarity

logger = logging.getLogger(__name__)

ORPHAN_AGE_DAYS = 7          # 孤儿判定：元素自身 updated_at 早于 now-7d
ORPHAN_BATCH_LIMIT = 200     # 单轮清理上限（定时任务与手动触发同口径）
DUPLICATE_SCAN_LIMIT = 300   # 单次扫描参与比对的元素上限（两两比对 O(n^2)）
DUPLICATE_PAIR_LIMIT = 50    # 单次返回的疑似重复对上限
DEFAULT_DUPLICATE_THRESHOLD = 0.85


class MergeBlocked(Exception):
    """合并被阻断（视图映射 409）：源元素仍被正式用例落盘脚本硬编码引用。"""

    def __init__(self, message, *, script_refs=None):
        super().__init__(message)
        self.script_refs = list(script_refs or [])


def _element_brief(element):
    """元素摘要（预览/合并/重复扫描共用口径）。"""
    return {
        'id': element.id,
        'name': element.name,
        'page': element.page,
        'method': element.method,
        'value': element.value,
        'source': element.source,
        'auto_created': element.auto_created,
    }


def _duplicate_threshold():
    return float(getattr(settings, 'ELEMENT_DUPLICATE_THRESHOLD',
                         DEFAULT_DUPLICATE_THRESHOLD))


# ===================== 手动合并 =====================

def _validate_pair(source, target):
    """合并前置校验：源≠目标且同项目（非法参数抛 ValueError，视图映射 400）。"""
    if target is None:
        raise ValueError('目标元素不存在')
    if source.id == target.id:
        raise ValueError('源元素与目标元素不能相同')
    if source.project_id != target.project_id:
        raise ValueError('源元素与目标元素不属于同一项目')


def merge_preview(source, target):
    _validate_pair(source, target)
    from apps.ui_auto.services.element_merge import merge_preview as build_preview

    return build_preview(source, target)


def merge_elements(source, target, user=None):
    """内部兼容入口：步骤改绑、目标审计与源逻辑退役同事务完成。"""
    from apps.ui_auto.services.element_merge import _merge_business

    return _merge_business(source, target, user)


# ===================== 失效待处理（按用例分组） =====================

def stale_groups(project):
    """失效待处理分组：未采纳自愈留痕按 run.case 分组、组内按元素去重取最新一次。

    数据源与 US-SUITE-02/03 失败聚合同源（HealCandidate）；run.case 为空（用例已删）
    归「未绑定用例」组（case_id=None）。total = 去重后的元素数（Tab 角标口径）。
    """
    rows = (HealCandidate.objects
            .filter(element__isnull=False, applied_at__isnull=True,
                    element__merged_into__isnull=True, run__project_id=project.id)
            .select_related('run', 'run__case', 'element')
            .order_by('-run__created_at', '-run_id', '-id'))
    groups, index, seen_map = [], {}, {}
    seen_elements = set()  # 全局去重集合：total = 去重元素数（Tab 角标口径）
    for heal in rows:
        element = heal.element
        case = heal.run.case
        case_id = case.id if case is not None else None
        group = index.get(case_id)
        if group is None:
            group = {
                'case_id': case_id,
                'case_name': case.name if case is not None else '未绑定用例',
                'elements': [],
            }
            index[case_id] = group
            seen_map[case_id] = set()
            groups.append(group)
        seen_elements.add(element.id)
        seen_in_group = seen_map[case_id]
        if element.id in seen_in_group:
            continue  # 组内同一元素只保留最新一次留痕（已按 run 倒序）
        seen_in_group.add(element.id)
        group['elements'].append({
            'element_id': element.id,
            'element_name': element.name,
            'page': element.page,
            'old_method': heal.old_method,
            'old_value': heal.old_value,
            'candidates_count': len(heal.candidates or []),
            'confidence': heal.confidence,
            'run_id': heal.run_id,
            'created_at': heal.created_at.isoformat() if heal.created_at else None,
        })
    return {'total': len(seen_elements), 'groups': groups}


# ===================== 疑似重复扫描 =====================

def _pair_similarity(source, target):
    """成对相似度：两边都有 HTML 快照时按元素特征加权，否则退回定位值文本相似度。

    存量/手动元素没有 tag_html（US-ELEM-01 之前创建、或手工新建），只按 HTML 比对会
    让它们永远不参与扫描；同 method 的定位值文本比对可覆盖这类「近似重复」。
    """
    if source.tag_html and target.tag_html:
        return element_similarity(source.tag_html, target.tag_html)
    if source.method and source.method == target.method:
        return compute_similarity(source.value or '', target.value or '')
    return 0.0


def scan_duplicates(project):
    """项目内疑似重复扫描：成对相似度 ≥ 阈值，只读不落库。

    参与比对的元素按 id 升序取前 DUPLICATE_SCAN_LIMIT 个（O(n^2) 上限），返回对按
    相似度降序取前 DUPLICATE_PAIR_LIMIT；任一上限触发即 truncated=True。
    """
    elements = list(Element.objects
                    .filter(project_id=project.id, merged_into__isnull=True)
                    .order_by('id')[:DUPLICATE_SCAN_LIMIT + 1])
    truncated = len(elements) > DUPLICATE_SCAN_LIMIT
    elements = elements[:DUPLICATE_SCAN_LIMIT]
    threshold = _duplicate_threshold()

    pairs = []
    for i, source in enumerate(elements):
        for target in elements[i + 1:]:
            similarity = _pair_similarity(source, target)
            if similarity >= threshold:
                pairs.append({
                    'source': _element_brief(source),
                    'target': _element_brief(target),
                    'similarity': round(similarity, 3),
                })
    pairs.sort(key=lambda pair: pair['similarity'], reverse=True)
    if len(pairs) > DUPLICATE_PAIR_LIMIT:
        truncated = True
    return {
        'total': len(pairs),
        'truncated': truncated,
        'pairs': pairs[:DUPLICATE_PAIR_LIMIT],
    }


# ===================== 孤儿清理 =====================

def orphan_cutoff():
    """孤儿时间基准：now-7d（updated_at <= cutoff 才算「7 天无引用」）。"""
    return timezone.now() - timedelta(days=ORPHAN_AGE_DAYS)


def _orphan_queryset(project=None):
    """孤儿口径：auto_created ∧ 无步骤/自愈留痕/候选统计引用 ∧ updated_at 早于 cutoff。

    仅 auto_created=True 参与（反目标 8：source=manual/record 的存量元素永不清）；
    project 支持 Element/Project 实例或裸 id。
    """
    merge_operations = ElementMergeOperation.objects.filter(
        Q(source_element_id=OuterRef('pk')) | Q(target_element_id=OuterRef('pk')))
    qs = (Element.objects
          .filter(auto_created=True, updated_at__lte=orphan_cutoff())
          .exclude(record_steps__isnull=False)
          .exclude(heal_candidates__isnull=False)
          .exclude(candidate_stats__isnull=False)
          .exclude(change_logs__isnull=False)
          .exclude(merged_into__isnull=False)
          .exclude(retired_sources__isnull=False)
          .annotate(has_merge_operation=Exists(merge_operations))
          .exclude(has_merge_operation=True))
    if project is not None:
        qs = qs.filter(project_id=getattr(project, 'id', project))
    return qs


def orphan_candidates(project=None, limit=ORPHAN_BATCH_LIMIT):
    """孤儿候选清单（按 updated_at/id 升序取前 limit 个，只读，与执行同口径）。"""
    if limit <= 0:
        return []
    rows = []
    candidates = _orphan_queryset(project).order_by('updated_at', 'id').iterator()
    for element in candidates:
        if _is_orphan(element):
            rows.append(element)
            if len(rows) >= limit:
                break
    return rows


def _is_orphan(element):
    """事务内重查同一口径（行锁后确认仍满足删除条件）。"""
    if not element.auto_created or element.updated_at > orphan_cutoff():
        return False
    if element.merged_into_id is not None or element.retired_sources.exists():
        return False
    if ElementMergeOperation.objects.filter(
            Q(source_element_id=element.id) | Q(target_element_id=element.id)).exists():
        return False
    if element.change_logs.exists():
        return False
    script_refs = _script_refs(element, strict=True)
    if script_refs is None or script_refs:
        return False
    return not (
        RecordStep.objects.filter(element_id=element.id).exists()
        or HealCandidate.objects.filter(element_id=element.id).exists()
        or ElementCandidateStat.objects.filter(element_id=element.id).exists()
    )


def cleanup_orphans(project=None, limit=ORPHAN_BATCH_LIMIT, operator=None):
    """孤儿清理执行：逐元素事务 + 行锁重查，写 action=cleanup 审计后删除。

    单元素异常只记日志并计入 skipped，不中断整批（下轮重试）；重复执行幂等
    （先删的已不在候选集，重跑 deleted=0）。
    """
    candidate_ids = [element.id for element in orphan_candidates(project, limit=limit)]
    deleted, skipped, deleted_ids = 0, 0, []
    for element_id in candidate_ids:
        try:
            with transaction.atomic():
                element = (Element.objects.select_for_update()
                           .filter(pk=element_id).first())
                if element is None or not _is_orphan(element):
                    skipped += 1
                    continue
                ElementChangeLog.objects.create(
                    element=element,
                    element_name=element.name,
                    project_id=element.project_id,
                    action='cleanup',
                    operator=operator,
                    old_method=element.method,
                    old_value=element.value,
                    confidence=0.0,
                    source='auto',
                    created_by=operator,
                    detail={'reason': 'orphan'},
                )
                element.delete()
        except Exception:  # noqa: BLE001 单元素失败不阻塞整批
            logger.exception(f'孤儿元素清理失败（跳过，下轮重试）: element={element_id}')
            skipped += 1
            continue
        deleted += 1
        deleted_ids.append(element_id)
    if deleted:
        logger.info(f'孤儿元素清理完成: 删除={deleted}, 跳过={skipped}')
    return {'deleted': deleted, 'skipped': skipped, 'ids': deleted_ids}


def run_scheduled_orphan_cleanup():
    """定时任务入口：逐项目执行孤儿清理（单项目异常只记日志，不抛出）。"""
    project_ids = list(_orphan_queryset()
                       .order_by()
                       .values_list('project_id', flat=True).distinct())
    summary = {'projects': 0, 'deleted': 0, 'skipped': 0, 'ids': []}
    for project_id in project_ids:
        summary['projects'] += 1
        try:
            result = cleanup_orphans(project_id, limit=ORPHAN_BATCH_LIMIT)
        except Exception:  # noqa: BLE001 单项目异常不影响其它项目与下一轮
            logger.exception(f'项目孤儿元素清理异常（跳过，下轮重试）: project={project_id}')
            continue
        summary['deleted'] += result['deleted']
        summary['skipped'] += result['skipped']
        summary['ids'].extend(result['ids'])
    return summary
