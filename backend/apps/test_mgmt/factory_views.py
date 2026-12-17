from django.core.exceptions import RequestDataTooBig
from django.utils import timezone

from apps.core.utils.platform import auth_required, parse_json, resolve_project
from . import factory
from .delivery_models import DeliveryUse
from .factory_models import FactoryRecipe, FactoryRun, FactoryTemplate, FactoryTemplateVersion
from .factory_recipes import VARIANTS
from .factory_runs import run_inputs, scoped_run
from .gitlab_delivery import DeliveryError
from .factory_samples import MAX_ID, number
from .project_policy import project_policy
from apps.core.permissions import can_operate_project
from .resources import audit, reply

MAX_BODY = 384 * 1024
WRITE_VIEWS = {'templates', 'versions', 'generate', 'preview', 'recipes', 'runs', 'run-action'}
READ_VIEWS = {'templates', 'versions', 'version', 'presets', 'recipes', 'recipe', 'runs', 'run'}


def _data(data=None, status=200, message='ok'):
    response = reply(data, status=status, message=message)
    response['Cache-Control'] = 'private, no-store'
    return response


def _version(version, *, detail=False):
    data = {'id': version.pk, 'template_id': version.template_id, 'name': version.template.name,
            'version': version.version, 'row_count': len(version.rows), 'created_at': version.created_at.isoformat()}
    if detail:
        data.update(rules=version.rules, rows=version.rows)
    return data


def _recipe(recipe, *, detail=False):
    data = {'id': recipe.pk, 'name': recipe.name, 'variant': recipe.variant, 'expected': recipe.expected,
            'step_count': len(recipe.steps)}
    if detail:
        data['steps'] = recipe.steps
    return data


def _run(run, *, detail=False):
    result = {
        'id': run.pk, 'recipe_id': run.recipe_id, 'recipe_name': run.recipe.name, 'status': run.status, 'hold': run.hold,
        'submission_id': run.submission_id, 'environment_id': run.environment_id, 'environment_name': run.environment_name,
        'actual_sha': run.actual_sha, 'updated_at': run.updated_at.isoformat(),
    }
    if detail:
        result.update(
            evidence=factory.report_inputs(run_inputs(run)),
            steps=[step['name'] for step in run.recipe.steps],
            progress={row: {index: {key: step[key] for key in ('state', 'http_status', 'attempts', 'first_failure') if key in step}
                            for index, step in steps.items()} for row, steps in run.progress.items()},
            objects=[{'row_id': obj.row_id, 'output': obj.output, 'business_id': obj.business_id,
                      'cleanup_state': obj.cleanup_state} for obj in run.objects_created.all()],
        )
    return result


def _page(request, qs, serialize, **extra):
    try:
        page = int(request.GET.get('page', '1'))
        size = int(request.GET.get('page_size', '25'))
    except ValueError:
        raise ValueError('页码格式无效') from None
    number(page, 1, 100000, '页码无效')
    number(size, 1, 100, '每页行数无效')
    offset = (page - 1) * size
    return _data(dict(results=[serialize(obj) for obj in qs[offset:offset + size]], total=qs.count(), **extra))


def _get(request, project, view, pk):
    if view == 'templates':
        def serialize(template):
            latest = template.versions.first()
            return {**_version(latest), 'template_id': template.pk, 'source_dataset_id': template.source_dataset_id}
        return _page(request, FactoryTemplate.objects.filter(project=project), serialize,
                     editable=can_operate_project(request.user, project) and not project_policy(project)[1])
    if view == 'versions':
        return _page(request, FactoryTemplateVersion.objects.filter(template__project=project, template_id=pk)
                     .select_related('template'), _version)
    if view == 'version':
        version = FactoryTemplateVersion.objects.filter(template__project=project, pk=pk).select_related('template').first()
        return _data(_version(version, detail=True)) if version else _data(status=404, message='样本版本不存在')
    if view == 'presets':
        return _data([factory.cancellation_preset(variant) for variant in VARIANTS])
    if view == 'recipes':
        return _page(request, FactoryRecipe.objects.filter(project=project), _recipe,
                     editable=can_operate_project(request.user, project) and not project_policy(project)[1])
    if view == 'recipe':
        recipe = FactoryRecipe.objects.filter(project=project, pk=pk).first()
        return _data(_recipe(recipe, detail=True)) if recipe else _data(status=404, message='配方不存在')
    if view == 'runs':
        qs = FactoryRun.objects.filter(project=project).select_related('recipe')
        return _page(request, qs, _run)
    return _data(_run(scoped_run(project, pk), detail=True))


def _post(project, user, view, pk, action, body):
    if view == 'preview':
        try:
            return _data(factory.preview_inputs(project, body))
        except factory.FactoryBudgetError as exc:
            return _data(exc.preview)
    if view == 'generate':
        return _data({'rows': factory.generate_samples(body.get('rules'), body.get('count'), body.get('seed'))})
    if view in ('templates', 'versions'):
        version = factory.create_template(project, user, body, pk)
        audit(user, project, 'factory', 'template-version', version.pk)
        return _data(_version(version, detail=True), 201)
    if view == 'recipes':
        recipe = factory.create_recipe(project, user, body)
        audit(user, project, 'factory', 'create-recipe', recipe.pk)
        return _data(_recipe(recipe, detail=True), 201)
    if action == 'hold':
        run = factory.set_run_hold(project, user, pk, body.get('hold'))
        audit(user, project, 'factory', 'hold' if run.hold else 'release-hold', run.pk)
        return _data(_run(run, detail=True))

    from .delivery import claim_use, use_submission

    if view == 'runs':
        submission_id = number(body.get('submission_id'), 1, MAX_ID, '请选择有效送测单')
        selection = body.get('selection')
        if not isinstance(selection, dict) or not selection.get('recipe_id'):
            raise ValueError('请选择场景配方')
        with use_submission(project, submission_id, user, '数据工厂准备') as submission:
            result = factory.prepare_inputs(project, user, submission, selection, standalone=True)
        run = scoped_run(project, result['recipe_run_id'])
        return _data(_run(run, detail=True), 201)
    run = scoped_run(project, pk)
    if action == 'cleanup':
        submission, lease = claim_use(project, run.submission_id, user, '数据工厂清理')
        try:
            run = factory.cleanup_run(project, user, submission, pk, lease_id=lease.pk)
        finally:
            DeliveryUse.objects.filter(pk=lease.pk, ended_at=None).update(ended_at=timezone.now())
    else:
        with use_submission(project, run.submission_id, user, '数据工厂恢复') as submission:
            run = factory.resume_run(project, user, submission, pk, standalone=True)
    return _data(_run(run, detail=True))


def dispatch(request, project_id, view, pk=None, action=None):
    if (err := auth_required(request)) is not None:
        return err
    project = resolve_project(request.user, project_id)
    if project is None:
        return _data(status=404, message='项目不存在')
    if project_policy(project)[0]:
        return _data(status=403, message='受控项目仅展示目录')
    try:
        if request.method == 'GET' and view in READ_VIEWS:
            return _get(request, project, view, pk)
        if request.method != 'POST' or view not in WRITE_VIEWS:
            return _data(status=405, message='不支持此操作')
        if view not in ('preview', 'generate'):
            factory.require_manage(project, request.user)
        if len(request.body) > MAX_BODY:
            raise ValueError('请求数据超过 384 KB，请分批提交')
        body, err = parse_json(request)
        if err is not None:
            return err
        return _post(project, request.user, view, pk, action, body)
    except (factory.FactoryPolicyError, DeliveryError) as exc:
        return _data(status=exc.status, message=str(exc))
    except factory.FactoryConflict as exc:
        return _data(status=409, message=str(exc))
    except (RequestDataTooBig, RecursionError, OverflowError):
        return _data(status=400, message='请求数据格式或大小超出限制')
    except ValueError as exc:
        return _data(status=400, message=str(exc))
