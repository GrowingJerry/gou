"""元素修复服务（US-SUITE-03 B）：影响面 / 候选双路 / 一键改库。

候选双路：有 run_id 且存在 (run, element) 自愈留痕 → trace（复用报告页
`views._weighted_candidates` 的 相似度×权重 排序）；否则 → live（`live_candidates`
实时采集）；都取不到时 source='none' + reason 降级。改库走行锁 + locators_version
乐观锁：同值幂等不写审计不涨版本，变更写 ElementChangeLog 并回报影响步骤数。
"""
import base64
import json
import logging
from pathlib import Path

from django.conf import settings
from django.db import IntegrityError, transaction

from apps.ui_auto.models import (
    Element, ElementChangeLog, HealCandidate, RecordStep, TestCase, TestReport,
)
from apps.ui_auto.services.candidate_stats import norm_value, stats_map_for_element

logger = logging.getLogger(__name__)

MAX_SCREENSHOT_BYTES = 2 * 1024 * 1024  # 截图对单图上限（超过按无图降级）
MAX_LOCATORS = 3                       # locators 降级候选保留条数（与一键改库同口径）


class LocatorConflict(Exception):
    """定位版本冲突：携带事务内重新读取的最新 Element（视图映射 409）。"""

    def __init__(self, element):
        super().__init__('元素定位已被其他操作更新，请刷新后重试')
        self.element = element


class LocatorDuplicateConflict(Exception):
    """定位与同项目既有元素重复：携带可公开的冲突元素摘要来源。"""

    def __init__(self, element):
        super().__init__('该定位已存在对应元素，请查看冲突或明确选择合并')
        self.element = element


# ===================== 影响面 =====================

def build_impact(element, *, strict_scripts=False):
    """元素影响面：引用它的用例/步骤 + 脚本引用；合并可开启扫描失败显式阻断。"""
    steps = (RecordStep.objects
             .filter(element=element, session__bound_case__isnull=False,
                     session__bound_case__is_temp=False)
             .select_related('session__bound_case')
             .order_by('session__bound_case_id', 'seq'))
    cases, index, total_steps = [], {}, 0
    for step in steps:
        case = step.session.bound_case
        total_steps += 1
        entry = index.get(case.id)
        if entry is None:
            entry = {'case_id': case.id, 'case_name': case.name, 'steps': []}
            index[case.id] = entry
            cases.append(entry)
        entry['steps'].append({
            'step_id': step.id,
            'seq': step.seq,
            'action': step.action,
            'value': step.value,
        })
    script_refs = _script_refs(element, strict=strict_scripts)
    return {
        'total_cases': len(cases),
        'total_steps': total_steps,
        'cases': cases,
        'script_refs': script_refs or [],
        'script_scan_unavailable': script_refs is None,
    }


def _script_refs(element, *, strict=False):
    """落盘脚本硬编码元素 id 的用例名；strict 时扫描失败返回 None。"""
    try:
        from apps.ui_auto import views  # 延迟 import：views 依赖本模块，避免循环导入

        pattern = views._element_ref_pattern(element.id)
        cases_dir = (Path(settings.CLIENT_ROOT) / f'client_{element.project_id}'
                     / 'cases').resolve()
        names = []
        for case in TestCase.objects.filter(project_id=element.project_id, is_temp=False):
            script_name = case.script_name or ''
            if not script_name.endswith('.py'):
                continue
            script_path = (cases_dir / script_name).resolve()
            if not script_path.is_relative_to(cases_dir) or not script_path.is_file():
                continue
            try:
                if not pattern.search(script_path.read_text(encoding='utf-8', errors='ignore')):
                    continue
            except OSError:
                continue
            if case.name not in names:
                names.append(case.name)
        return names
    except Exception:  # noqa: BLE001 普通影响面降级；合并 strict 显式失败
        logger.exception(f'元素脚本引用扫描失败: element={element.id}')
        return None if strict else []


# ===================== 候选双路 =====================

def build_candidates(element, run_id=None, url='', user=None, extra_allowed=None):
    """候选双路 + 截图对。

    trace：run_id 对应 (run, element) 自愈留痕存在时优先（执行期现场已算过候选）；
    live：无留痕时用 live_candidates 实时采集；URL 不在项目环境白名单收敛为
    source='none' + reason='not_allowed'（端点据此回 400），不向上抛。
    """
    trace = None
    if run_id:
        trace = (HealCandidate.objects.filter(run_id=run_id, element=element)
                 .order_by('-created_at', '-id').first())
    if trace is not None:
        candidates, source, reason = _trace_candidates(trace), 'trace', ''
    else:
        candidates, source, reason = _live_candidates(element, url, extra_allowed)
    try:
        screenshots = screenshots_for_element(element)
    except Exception:  # noqa: BLE001 截图对失败不阻断候选
        logger.exception(f'元素截图对读取失败: element={element.id}')
        screenshots = {'new': None, 'old': None}
    return {
        'source': source,
        'candidates': candidates,
        'reason': reason,
        'screenshots': screenshots,
        # 改库乐观锁所需的元素快照（弹窗据此带 expected_version）
        'element': {
            'id': element.id,
            'name': element.name,
            'method': element.method,
            'value': element.value,
            'elem_index': element.elem_index,
            'locators': element.locators or [],
            'locators_version': element.locators_version,
        },
    }


def _trace_candidates(trace):
    """自愈留痕候选 → 统一载荷（附历史统计，按 相似度×权重 降序）。"""
    from apps.ui_auto import views  # 延迟 import：复用报告页权重排序，避免循环导入

    candidates = []
    for cand in views._weighted_candidates(trace):
        if not isinstance(cand, dict) or not cand.get('method') or not cand.get('value'):
            continue
        candidates.append({
            'method': cand.get('method'),
            'value': cand.get('value'),
            'similarity': cand.get('similarity'),
            'stats': cand.get('stats'),
        })
    return candidates


def _live_candidates(element, url, extra_allowed=None):
    """实时候选（无留痕时）：返回 (candidates, source, reason)。"""
    if not str(url or '').strip():
        return [], 'none', 'no_url'
    from apps.ui_auto.services import live_candidates  # 延迟 import：playwright 较重

    try:
        result = live_candidates.compute_candidates(
            element, url, extra_allowed=extra_allowed)
    except live_candidates.UrlNotAllowed as e:
        logger.info(f'实时候选地址被拒: element={element.id}, url={url}, reason={e}')
        return [], 'none', 'not_allowed'
    except Exception:  # noqa: BLE001 采集异常按不可达降级
        logger.exception(f'实时候选采集异常: element={element.id}, url={url}')
        return [], 'none', 'unreachable'

    candidates = [
        {'method': cand.get('method'), 'value': cand.get('value'),
         'similarity': cand.get('similarity')}
        for cand in (result.get('candidates') or [])
        if isinstance(cand, dict) and cand.get('method') and cand.get('value')
    ]
    if not candidates:
        # 页面可达但无可比元素时同样降级（口径与不可达一致：实时候选不可用）
        return [], 'none', result.get('reason') or 'unreachable'

    stats_map = stats_map_for_element(element)
    for cand in candidates:
        cand['stats'] = stats_map.get(
            f"{cand['method']}|{norm_value(cand['value'])}")
    return candidates, 'live', ''


# ===================== 截图对 =====================

def screenshots_for_element(element):
    """截图对：new=最近一条自愈留痕现场图；old=最近成功报告里引用该元素的步骤图。"""
    return {
        'new': _read_image(_latest_heal_screenshot(element)),
        'old': _read_image(_latest_step_screenshot(element)),
    }


def _latest_heal_screenshot(element):
    heal = (HealCandidate.objects.filter(element=element)
            .exclude(screenshot_path='')
            .order_by('-created_at', '-id').first())
    return heal.screenshot_path if heal else ''


def _latest_step_screenshot(element):
    """引用该元素的用例中最近一条成功报告 → 命中步骤的截图路径（无则空串）。"""
    case_ids = list(
        RecordStep.objects
        .filter(element=element, session__bound_case__isnull=False,
                session__bound_case__is_temp=False)
        .order_by()  # 清排序：distinct 只按 bound_case_id 去重
        .values_list('session__bound_case_id', flat=True).distinct())
    if not case_ids:
        return ''
    report = (TestReport.objects
              .filter(project_id=element.project_id, case_id__in=case_ids, status='success')
              .order_by('-created_at', '-id').first())
    if report is None:
        return ''
    return _pick_step_screenshot(_read_steps(report), element)


def _read_steps(report):
    """读该 run 的 steps.jsonl（执行端落盘；坏行/半行跳过，缺文件返回 []）。

    主路径与 candidate_stats 同一口径（client_runtime/reports/run_<id>/），
    另兼容 REPORT_ROOT/project_<pid>/run_<id>/ 布局。
    """
    paths = (
        Path(settings.BASE_DIR) / 'client_runtime' / 'reports'
        / f'run_{report.id}' / 'steps.jsonl',
        Path(settings.REPORT_ROOT) / f'project_{report.project_id}'
        / f'run_{report.id}' / 'steps.jsonl',
    )
    for path in paths:
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError as e:
            logger.warning(f'截图对读取 steps.jsonl 失败: run={report.id}, err={e}')
            continue
        steps = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                steps.append(row)
        return steps
    return []


def _pick_step_screenshot(steps, element):
    """优先 target 含元素名/定位值的步骤，其次退首个带图步骤（索引最近）。"""
    keys = [key for key in (element.name, element.value) if key]
    fallback = ''
    for row in steps:
        shot = str(row.get('screenshot') or '').strip()
        if not shot:
            continue
        target = str(row.get('target') or '')
        if any(key in target for key in keys):
            return shot
        fallback = fallback or shot
    return fallback


def _read_image(path_value):
    """图片文件 → base64（不带 data 前缀）；不存在/非文件/超过 2MB/读失败一律 None。"""
    path_str = str(path_value or '').strip()
    if not path_str:
        return None
    path = Path(path_str)
    if not path.is_absolute():
        path = Path(settings.BASE_DIR) / path
    try:
        if not path.is_file() or path.stat().st_size > MAX_SCREENSHOT_BYTES:
            return None
        return base64.b64encode(path.read_bytes()).decode('ascii')
    except OSError as e:
        logger.warning(f'截图读取失败（按无图降级）: path={path_str}, err={e}')
        return None


# ===================== 一键改库 =====================

def find_locator_conflict(element, method, value):
    return (Element.objects
            .filter(project_id=element.project_id, method=method, value=value,
                    merged_into__isnull=True)
            .exclude(id=element.id)
            .first())


def ensure_locator_available(element, method, value):
    conflict = find_locator_conflict(element, method, value)
    if conflict is not None:
        raise LocatorDuplicateConflict(conflict)


def save_locator(element, *, update_fields):
    try:
        with transaction.atomic():
            element.save(update_fields=update_fields)
    except IntegrityError:
        conflict = find_locator_conflict(element, element.method, element.value)
        if conflict is not None:
            raise LocatorDuplicateConflict(conflict) from None
        raise


def apply_locator(element, *, method, value, elem_index=0, locators=None, tag_html='',
                  extra=None, expected_version=None, source='report_manual',
                  user=None, run_id=None):
    """一键改库：行锁重读 + 版本乐观锁 + 同值幂等 + 审计 + 影响步骤数。

    expected_version 与库中 locators_version 不一致 → LocatorConflict（携带事务内
    最新 Element）；定位与同项目其他元素重复（含并发唯一约束竞态）→
    LocatorDuplicateConflict，整笔回滚。method/value/elem_index/locators/extra 全同 →
    same=True，不写审计、不涨版本。locators 缺省时按「新主定位 + 旧 locators（去重截断 3 条）」。
    """
    with transaction.atomic():
        refreshed = Element.objects.select_for_update().get(pk=element.pk)
        if expected_version is not None and expected_version != refreshed.locators_version:
            raise LocatorConflict(refreshed)
        if _is_same(refreshed, method, value, elem_index, locators, extra):
            return {
                'same': True,
                'affected_steps': RecordStep.objects.filter(element=refreshed).count(),
                'locators_version': refreshed.locators_version,
            }
        ensure_locator_available(refreshed, method, value)

        old_method, old_value = refreshed.method, refreshed.value
        update_fields = ['method', 'value', 'elem_index', 'locators',
                         'locators_version', 'updated_at']
        refreshed.method = method
        refreshed.value = value
        refreshed.elem_index = elem_index
        refreshed.locators = (list(locators) if locators is not None
                              else _merge_locators(method, value, refreshed.locators))
        if tag_html:
            refreshed.tag_html = tag_html
            update_fields.append('tag_html')
        if extra is not None:
            refreshed.extra = extra
            update_fields.append('extra')
        refreshed.locators_version = (refreshed.locators_version or 0) + 1
        save_locator(refreshed, update_fields=update_fields)

        ElementChangeLog.objects.create(
            element=refreshed,
            element_name=refreshed.name,
            project_id=refreshed.project_id,
            action='update',
            operator=user,
            old_method=old_method,
            old_value=old_value,
            new_method=method,
            new_value=value,
            confidence=1.0,
            run_id=run_id,
            source=source,
            created_by=user,
        )
        affected_steps = RecordStep.objects.filter(element=refreshed).count()

    logger.info(f'元素定位改库: element={refreshed.id}, {method}:{value}, '
                f'source={source}, run_id={run_id}, 影响步骤={affected_steps}')
    return {
        'same': False,
        'affected_steps': affected_steps,
        'locators_version': refreshed.locators_version,
    }


def _is_same(element, method, value, elem_index, locators, extra):
    """同值判定：主定位/序号必比；locators/extra 仅在显式传入时比（缺省=沿用）。"""
    if element.method != method or element.value != value or element.elem_index != elem_index:
        return False
    if locators is not None and (locators or []) != (element.locators or []):
        return False
    if extra is not None and (extra or {}) != (element.extra or {}):
        return False
    return True


def _merge_locators(method, value, old_locators):
    """locators 缺省口径：新主定位 + 旧 locators（按 method/value 去重，截断 3 条）。"""
    merged, seen = [], set()
    for loc in [{'method': method, 'value': value}] + list(old_locators or []):
        if not isinstance(loc, dict):
            continue
        loc_method, loc_value = loc.get('method'), loc.get('value')
        if not loc_method or not loc_value or (loc_method, loc_value) in seen:
            continue
        seen.add((loc_method, loc_value))
        merged.append({key: loc[key] for key in ('method', 'value', 'elem_index')
                       if key in loc})
    return merged[:MAX_LOCATORS]
