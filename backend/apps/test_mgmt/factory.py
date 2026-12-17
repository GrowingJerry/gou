from uuid import UUID

from .factory_models import FactoryRecipe, FactoryRun, FactoryTemplateVersion
from .factory_recipes import cancellation_preset, create_recipe
from .factory_samples import (
    MAX_ID, ROW_LIMIT, FactoryConflict, create_template, dataset, generate_samples, legacy_rows, number, safe_value,
)
from .project_policy import project_policy
from apps.core.permissions import can_operate_project

__all__ = [
    'FactoryBudgetError', 'FactoryConflict', 'FactoryPolicyError', 'cancellation_preset', 'cleanup_run', 'create_recipe',
    'create_template', 'generate_samples', 'prepare_inputs', 'preview_inputs', 'report_inputs', 'require_manage',
    'resume_run', 'set_run_hold',
]

CALL_LIMIT = 20
SELECTION_KEYS = {'dataset_id', 'template_version_id', 'row_ids', 'recipe_id', 'request_count', 'run_key'}
DEFAULT_ROW = {'row_id': 'default', 'values': {}, 'intent': '', 'expected': '', 'missing_fields': [], 'invalid_fields': []}


class FactoryBudgetError(ValueError):
    def __init__(self, preview):
        self.preview = preview
        super().__init__(f"预计调用 {preview['total_calls']} 次，超过 {CALL_LIMIT} 次上限，请选择部分行或分批执行")


class FactoryPolicyError(ValueError):
    def __init__(self, message, status=403):
        self.status = status
        super().__init__(message)


def require_manage(project, user):
    controlled, archived = project_policy(project)
    if controlled:
        raise FactoryPolicyError('受控项目仅展示目录')
    if archived:
        raise FactoryPolicyError('项目已归档，业务记录仅可读取', 409)
    if not can_operate_project(user, project):
        raise FactoryPolicyError('无本项目执行权限')


def _normal_selection(selection):
    if not isinstance(selection, dict) or set(selection) - SELECTION_KEYS:
        raise ValueError('数据选择参数无效')
    normalized = {key: selection[key] for key in SELECTION_KEYS if selection.get(key) is not None}
    for key in ('dataset_id', 'template_version_id', 'recipe_id'):
        if key in normalized:
            number(normalized[key], 1, MAX_ID, '数据选择编号无效')
    if 'dataset_id' in normalized and 'template_version_id' in normalized:
        raise ValueError('旧数据集和样本模板版本只能选择一个')
    normalized['request_count'] = number(normalized.get('request_count', 0), 0, CALL_LIMIT, '每行 API 请求数无效')
    if 'run_key' in normalized:
        try:
            normalized['run_key'] = str(UUID(normalized['run_key']))
        except (TypeError, ValueError, AttributeError):
            raise ValueError('配方运行标识必须是 UUID') from None
    if 'row_ids' in normalized:
        ids = normalized['row_ids']
        if (not isinstance(ids, list) or not 1 <= len(ids) <= ROW_LIMIT
                or any(not isinstance(row_id, str) or not 1 <= len(row_id) <= 64 for row_id in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError('请选择不重复、有效的样本行')
    return normalized


def _recipe(project, selection):
    if 'recipe_id' not in selection:
        return None
    recipe = FactoryRecipe.objects.filter(project=project, pk=selection['recipe_id']).first()
    if recipe is None:
        raise ValueError('场景配方不存在或不属于当前项目')
    return recipe


def _planned_rows(project, selection):
    if 'dataset_id' in selection:
        return legacy_rows(dataset(project, selection['dataset_id']))
    if 'template_version_id' in selection:
        version = FactoryTemplateVersion.objects.filter(template__project=project, pk=selection['template_version_id']).first()
        if version is None:
            raise ValueError('样本版本不存在或不属于当前项目')
        return version.rows
    return [DEFAULT_ROW]


def _preview(project, selection):
    recipe = _recipe(project, selection)
    source = _planned_rows(project, selection)
    if not source:
        raise ValueError('数据集没有可用样本')
    rows = {row['row_id']: row for row in source}
    selection = {**selection, 'row_ids': selection.get('row_ids', list(rows))}
    if set(selection['row_ids']) - rows.keys():
        raise ValueError('所选样本行不存在或内容已更改，请重新预览')
    selected = [{**rows[row_id], 'outputs': {}} for row_id in selection['row_ids']]
    prepare_calls = len(selected) * (len(recipe.steps) if recipe else 0)
    case_calls = len(selected) * selection['request_count']
    total = prepare_calls + case_calls
    plan = {'selection': selection, 'rows': selected, 'prepare_calls': prepare_calls, 'case_calls': case_calls,
            'total_calls': total, 'call_limit': CALL_LIMIT, 'within_budget': total <= CALL_LIMIT}
    if not plan['within_budget']:
        raise FactoryBudgetError(plan)
    if recipe:
        sample_names = {binding['sample'] for step in recipe.steps for binding in step['bindings'].values() if 'sample' in binding}
        for row in selected:
            # Explicitly missing sample fields are omitted from the QA request.
            if sample_names - row['values'].keys() - set(row['missing_fields']):
                raise ValueError('配方引用了样本中不存在的字段')
            for name in sample_names & row['values'].keys():
                safe_value(row['values'][name])
    return plan


def preview_inputs(project, selection):
    if project_policy(project)[0]:
        raise FactoryPolicyError('受控项目仅展示目录')
    return _preview(project, _normal_selection(selection))


def _snapshot_plan(plan):
    # A legacy dataset may have content that modern templates do not accept, including old credentials.
    # Refuse unsafe legacy content before it can be duplicated into persistent run state.
    for row in plan['rows']:
        safe_value(row['values'])
    return plan


def prepare_inputs(project, user, submission, selection, *, standalone=False):
    from .factory_runs import prepare_run, run_inputs

    require_manage(project, user)
    selection = _normal_selection(selection)
    if 'recipe_id' not in selection:
        return {**_preview(project, selection), 'status': 'ready', 'recipe_run_id': None}
    if 'run_key' not in selection:
        raise ValueError('执行场景配方须提供可复用的运行标识')
    run = FactoryRun.objects.filter(project=project, run_key=selection['run_key']).first()
    if run:
        if run.plan['selection'] != {**selection, 'row_ids': selection.get('row_ids', run.plan['selection']['row_ids'])}:
            raise FactoryConflict('此配方运行标识已用于其他数据选择')
        return run_inputs(prepare_run(project, user, submission, run.plan, run, standalone=standalone))
    plan = _snapshot_plan(_preview(project, selection))
    return run_inputs(prepare_run(project, user, submission, plan, standalone=standalone))


def resume_run(project, user, submission, run_id, *, standalone=False):
    from .factory_runs import prepare_run, scoped_run

    require_manage(project, user)
    run = scoped_run(project, run_id)
    return prepare_run(project, user, submission, run.plan, run, standalone=standalone)


def cleanup_run(project, user, submission, run_id, *, lease_id=None):
    from .factory_runs import cleanup

    require_manage(project, user)
    return cleanup(project, user, submission, run_id, lease_id=lease_id)


def set_run_hold(project, user, run_id, hold):
    from .factory_runs import set_hold

    require_manage(project, user)
    return set_hold(project, run_id, hold)


def report_inputs(plan):
    """Retain input field names and fingerprints, never the sample values."""
    from apps.api_test.sample_manifest import masked_inputs

    from .factory_samples import sha256, canonical

    rows = []
    for row in plan['rows']:
        rows.append({
            'row_id': row['row_id'], 'inputs': masked_inputs(row['values']),
            'intent': row['intent'], 'expected': row['expected'],
            'missing_fields': row['missing_fields'], 'invalid_fields': row['invalid_fields'], 'outputs': row['outputs'],
            'input_fingerprint': sha256(canonical(row['values']).encode()).hexdigest(),
        })
    selection = plan['selection']
    return {key: selection[key] for key in ('dataset_id', 'template_version_id', 'recipe_id') if key in selection} | {
        'recipe_run_id': plan.get('recipe_run_id'), 'rows': rows,
    }
