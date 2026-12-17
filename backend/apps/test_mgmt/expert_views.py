from functools import wraps
from uuid import UUID

from django.core.exceptions import RequestDataTooBig
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.views.decorators.cache import never_cache

from apps.core.accounts import is_supervisor
from apps.core.models import PlatformAccount, Project
from apps.core.permissions import user_can_access_project
from apps.core.utils.platform import auth_required, parse_json, resolve_project

from . import expert_service as service
from .expert_assets import ADOPTED, ASSET_DETAILS, CONTEXT_CATEGORIES, TARGET_KINDS, available_assets, latest_assets, opinion_ref, present_asset, recommendations
from .expert_models import ExpertAssetVersion, ExpertImpact, ExpertLink, ExpertOpinion, ExpertOpinionRevision, ExpertReview, current_revisions
from .expert_review_policy import ReviewerPool, can_write_opinion, person
from .expert_sources import can_read_revision, content_version, reads_restricted, source_catalog, source_is_current
from .models import ActionReceipt, ManagedTestCase, TodoItem
from .project_policy import project_policy
from .resources import can_manage, reply


def endpoint(*methods):
    def decorate(handler):
        @never_cache
        @wraps(handler)
        def view(request, project_id, **kwargs):
            if (err := auth_required(request)) is not None:
                return err
            if not 0 < project_id < 2**63 or not (project := resolve_project(request.user, project_id)):
                return reply(status=404, message='项目不存在')
            if request.method not in methods:
                response = reply(status=405, message='不支持此操作')
                response['Allow'] = ', '.join(methods)
                return response
            try:
                if request.method == 'GET':
                    service.require(not project_policy(project)[0], '受控项目仅展示目录', 403)
                    return handler(request, project, None, **kwargs)
                with transaction.atomic():
                    project = service.pick(Project.objects.select_for_update().filter(pk=project.pk), '项目不存在')
                    service.require(user_can_access_project(request.user, project), '项目不存在', 404)
                    controlled, archived = project_policy(project)
                    service.require(not controlled, '受控项目仅展示目录', 403)
                    service.require(not archived, '项目已归档，业务记录仅可读取', 409)
                    service.require(len(request.body) <= 65536, '请求超过容量限制', 413)
                    data, error = parse_json(request)
                    if error is not None:
                        return error
                    return write_expert_action(request, project, data, handler, kwargs)
            except service.ExpertError as exc:
                return reply(status=exc.status, message=str(exc))
            except RequestDataTooBig:
                return reply(status=413, message='请求超过容量限制')
            except IntegrityError:
                return reply(status=409, message='记录已更新，请刷新重试')
        return view
    return decorate


def write_expert_action(request, project, data, handler, kwargs):
    key = request.headers.get('Idempotency-Key')
    if key is None:
        return handler(request, project, data, **kwargs)
    try:
        key = UUID(key)
    except ValueError:
        raise service.ExpertError('提交标识无效')
    fingerprint = content_version('expert', handler.__name__, kwargs, data)
    receipts = ActionReceipt.objects.filter(project=project, owner=request.user, key=key)
    receipt = receipts.first()
    if receipt:
        service.require(receipt.fingerprint == fingerprint, '提交标识已用于其他操作', 409)
        return reply({'already_saved': True})
    result = handler(request, project, data, **kwargs)
    if result.status_code < 400:
        ActionReceipt.objects.create(project=project, owner=request.user, key=key, fingerprint=fingerprint,
                                     response={'expert_completed': True}, http_status=result.status_code)
    return result


@endpoint('GET')
def expert_receipt(request, project, data, key):
    confirmed = ActionReceipt.objects.filter(project=project, owner=request.user, key=key,
                                             response__expert_completed=True).exists()
    return reply({'confirmed': confirmed})


def require_manager(user, project):
    service.require(can_manage(user, project), '仅项目负责人或管理员可操作', 403)


def get_version(request):
    value = request.GET.get('revision')
    if value is None:
        return None
    service.require(value.isascii() and value.isdecimal() and len(value) <= 10, '版本编号无效')
    return service.number(int(value), '版本')


def summary(revision, sources):
    review = getattr(revision, 'review', None)
    return {
        'id': revision.opinion_id, 'revision': revision.version, 'version_ref': opinion_ref(revision),
        'title': revision.title, 'product': revision.product, 'version_scope': revision.version_scope,
        'module': revision.module, 'visibility': revision.visibility, 'decision': review.decision if review else None,
        'source_changed': not source_is_current(revision, sources), 'created_at': revision.created_at.isoformat(),
    }


def conflict_detail(revision, project, user, sources):
    group = revision.opinion.conflict
    if not group or group.project_id != project.pk:
        return None
    records = list(current_revisions(project).filter(opinion__conflict=group).order_by('opinion_id'))
    if not all(can_read_revision(row, project, user, sources) for row in records):
        return None
    return {'id': group.pk, 'rationale': group.rationale, 'opinions': [
        summary(row, sources) | {'original_text': row.original_text} for row in records
    ]}


def link_data(row):
    return {'id': row.pk, 'kind': row.target_kind, 'target_id': row.target_id, 'target_version': row.target_version}


def can_revise_opinion(user, project, revision):
    return revision.opinion.created_by_id == user.pk or can_manage(user, project)


def signed_as_supervisor(review, user):
    return bool(review and review.reviewer_role == PlatformAccount.Role.SUPERVISOR
                and review.created_by_id == user.pk and is_supervisor(user))


def detail(revision, project, user, sources):
    review = getattr(revision, 'review', None)
    series = revision.opinion.revisions.select_related('opinion', 'review')
    versions = [summary(row, sources) for row in series if can_read_revision(row, project, user, sources)]
    latest = series.first()
    current = latest.version == revision.version
    pool = ReviewerPool(project)
    writable = not pool.archived and not pool.controlled and can_write_opinion(user, project)
    source = sources.get((revision.source_kind, revision.source_id))
    current_source = source_is_current(revision, sources)
    meeting = sources.meeting_origins.get(revision.meeting_origin_id) if revision.meeting_origin_id else None
    if not current:
        eligibility = {'candidates': [], 'reason': '历史版本仅可查看'}
    elif review:
        eligibility = {'candidates': [], 'reason': '此版本已有评审决定'}
    elif not current_source and not pool.archived:
        eligibility = {'candidates': [], 'reason': '来源版本已变更，请先登记修订'}
    else:
        eligibility = pool.for_revision(revision, sources)
    adopted = current and current_source and bool(review and review.decision in ADOPTED)
    return summary(revision, sources) | {
        'original_text': revision.original_text, 'expert_role': revision.expert_role,
        'requirement': revision.requirement, 'change_note': revision.change_note,
        'registrar': person(revision.opinion.created_by), 'version_author': person(revision.created_by),
        'source': {'kind': revision.source_kind, 'id': revision.source_id,
                   'version': revision.source_version, 'section': revision.source_section,
                   'title': source.title if source and current_source else revision.source_id},
        'current_source': {'kind': 'meeting', 'id': meeting.source_id, 'version': meeting.source_version,
                           'opinion': meeting.opinion_id, 'visibility': meeting.visibility} if meeting else None,
        'review': {'decision': review.decision, 'reason': review.reason, 'conclusion': review.conclusion,
                   'reviewer': review.reviewer_snapshot or person(review.created_by), 'reviewer_role': review.reviewer_role,
                   'reviewed_at': review.created_at.isoformat()} if review else None,
        'versions': versions, 'links': [link_data(link) for link in review.links.all()] if review else [],
        'conflict': conflict_detail(revision, project, user, sources),
        'review_eligibility': eligibility, 'can_review': any(p['id'] == user.pk for p in eligibility['candidates']),
        'can_revise': current and writable and can_revise_opinion(user, project, revision),
        'can_link': adopted and writable,
        'can_derive_asset': adopted and not pool.archived and can_manage(user, project),
        'can_derive_checklist': adopted and writable and (can_manage(user, project) or signed_as_supervisor(review, user)),
    }


def requested_id(value, label):
    service.require(isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 19,
                    f'{label}编号无效')
    return service.number(int(value), label)


@endpoint('GET')
def review_eligibility(request, project, data):
    user, query = request.user, request.GET
    service.require(can_write_opinion(user, project), '仅有本项目办理权限的成员可登记意见', 403)
    catalog = source_catalog(project)
    previous = None
    if 'opinion' in query:
        previous = service.current_opinion(project, user, requested_id(query['opinion'], '意见'), catalog)
        service.require(can_revise_opinion(user, project, previous), '仅登记人或项目负责人可修订', 403)
    selection = {
        'kind': query.get('source_kind', previous.source_kind if previous else None),
        'id': query.get('source_id', previous.source_id if previous else ''),
    }
    if 'source_version' in query:
        selection['version'] = query['source_version']
    if 'origin_opinion' in query:
        selection['opinion'] = requested_id(query['origin_opinion'], '来源意见')
    proposal = {'source': selection, 'visibility': query.get('visibility', previous.visibility if previous else 'project')}
    fields = service.opinion_source(proposal, project, user, catalog, previous, preflight=True)
    registrar_id = previous.opinion.created_by_id if previous else user.pk
    return reply(proposed_reviewers(project, catalog, fields, registrar_id, user.pk))


def proposed_reviewers(project, catalog, fields, registrar_id, author_id):
    source = catalog.get((fields['source_kind'], fields['source_id']))
    return ReviewerPool(project).eligibility(source, fields['visibility'], registrar_id, author_id)


@endpoint('GET', 'POST')
def opinions(request, project, data):
    catalog = source_catalog(project)
    if request.method == 'GET':
        results = [summary(row, catalog) for row in current_revisions(project).order_by('-opinion_id')
                   if can_read_revision(row, project, request.user, catalog)]
        return reply({'results': results, 'can_manage': can_manage(request.user, project),
                      'read_only': project_policy(project)[1]})
    service.require(can_write_opinion(request.user, project), '仅有本项目办理权限的成员可登记意见', 403)
    fields = service.opinion_fields(data, project, request.user, catalog)
    eligibility = proposed_reviewers(project, catalog, fields, request.user.pk, request.user.pk)
    service.require(eligibility['candidates'], eligibility['reason'], 409)
    opinion = ExpertOpinion.objects.create(project=project, created_by=request.user)
    revision = ExpertOpinionRevision.objects.create(opinion=opinion, version=1, created_by=request.user, **fields)
    return reply(detail(revision, project, request.user, catalog), 201)


@endpoint('GET')
def opinion_detail(request, project, data, pk):
    catalog = source_catalog(project)
    revision = service.current_opinion(project, request.user, pk, catalog)
    if (version := get_version(request)) is not None and version != revision.version:
        revision = service.pick(revision.opinion.revisions.filter(version=version).select_related('opinion', 'review'))
        service.require(can_read_revision(revision, project, request.user, catalog), '记录不存在或不可见', 404)
    return reply(detail(revision, project, request.user, catalog))


@endpoint('POST')
def revise(request, project, data, pk):
    user, catalog = request.user, source_catalog(project)
    previous = service.current_opinion(project, user, pk, catalog)
    service.require(can_write_opinion(user, project) and can_revise_opinion(user, project, previous),
                    '仅登记人或项目负责人可修订', 403)
    service.require_current(previous, data, catalog, check_source=False)
    fields = service.opinion_fields(data, project, user, catalog, previous)
    eligibility = proposed_reviewers(project, catalog, fields, previous.opinion.created_by_id, user.pk)
    service.require(eligibility['candidates'], eligibility['reason'], 409)
    revision = ExpertOpinionRevision.objects.create(opinion=previous.opinion, version=previous.version + 1,
                                                    created_by=user, **fields)
    cause = 'source' if (not source_is_current(previous, catalog) or
                         (previous.source_kind, previous.source_id, previous.source_version) !=
                         (revision.source_kind, revision.source_id, revision.source_version)) else 'rule'
    service.revision_impacts(project, previous, cause, catalog, revision)
    return reply(detail(revision, project, user, catalog), 201)


@endpoint('POST')
def review(request, project, data, pk):
    user, catalog = request.user, source_catalog(project)
    revision = service.current_opinion(project, user, pk, catalog)
    service.require_current(revision, data, catalog)
    eligibility = ReviewerPool(project).for_revision(revision, catalog)
    service.require(any(p['id'] == user.pk for p in eligibility['candidates']),
                    '请由有本项目办理权限且能查看依据的测试主管独立评审，原登记人与本版作者须回避', 403)
    service.require(not getattr(revision, 'review', None), '此版本已有评审决定，请登记新修订', 409)
    decision = data.get('decision')
    service.require(decision in ('adopted', 'partial', 'clarify', 'rejected'), '评审决定无效')
    ExpertReview.objects.create(
        revision=revision, decision=decision, created_by=user, reviewer_role=PlatformAccount.Role.SUPERVISOR,
        reviewer_snapshot=person(user),
        reason=service.text(data.get('reason'), '评审理由', 4000),
        conclusion=service.text(data.get('conclusion'), '处理结论', 4000),
    )
    return reply(detail(revision, project, user, catalog), 201)


@endpoint('POST')
def link(request, project, data, pk):
    service.require(can_write_opinion(request.user, project), '仅有本项目办理权限的成员可关联测试行动', 403)
    catalog = source_catalog(project)
    revision = service.current_opinion(project, request.user, pk, catalog)
    service.require_current(revision, data, catalog)
    review = getattr(revision, 'review', None)
    service.require(review and review.decision in ADOPTED, '仅采纳或部分采纳的意见可关联测试行动', 409)
    kind, target_id, version = service.verified_target(project, data.get('target'), revision=revision)
    link = ExpertLink.objects.create(review=review, target_kind=kind, target_id=target_id,
                                    target_version=version, created_by=request.user)
    return reply(link_data(link), 201)


@endpoint('POST')
def conflicts(request, project, data):
    require_manager(request.user, project)
    service.require(is_supervisor(request.user), '仅主管可确认意见冲突', 403)
    group = service.create_conflict(project, request.user, data, source_catalog(project))
    return reply({'id': group.pk, 'rationale': group.rationale}, 201)


@endpoint('GET')
def sources(request, project, data):
    results = [source.as_dict() for source in source_catalog(project).values()
               if source.readable_by(request.user, project)]
    return reply({'results': results})


@endpoint('GET')
def targets(request, project, data):
    kind = request.GET.get('kind')
    service.require(kind in TARGET_KINDS, '测试行动类型无效')
    return reply({'results': list(service.target_records(project, kind))})


def revision_reference(row):
    return {'id': row.opinion_id, 'revision': row.version, 'title': row.title}


def asset_cards(rows, project, user):
    cards = [present_asset(row) for row in rows]
    origins = [(card, row.origin.revision) for card, row in zip(cards, rows)
               if row.asset.project_id == project.pk and row.origin_id]
    if origins:
        catalog = source_catalog(project)
        ids = {rev.opinion_id for _, rev in origins}
        readable = {rev.opinion_id for rev in current_revisions(project).filter(opinion_id__in=ids)
                    if can_read_revision(rev, project, user, catalog)}
        for card, rev in origins:
            if rev.opinion_id in readable and can_read_revision(rev, project, user, catalog):
                card['origin'] = revision_reference(rev)
    return cards


@endpoint('GET', 'POST')
def assets(request, project, data):
    if request.method == 'POST':
        catalog = source_catalog(project)
        if not can_manage(request.user, project):
            origin = data.get('origin')
            service.require(can_write_opinion(request.user, project) and data.get('category') == 'checklist'
                            and data.get('visibility', 'project') == 'project' and isinstance(origin, dict),
                            '仅可从本人签署的已采纳意见提炼项目检查清单', 403)
            revision = service.current_opinion(project, request.user, service.number(origin.get('id'), '意见'), catalog)
            service.require_current(revision, origin, catalog)
            service.require(signed_as_supervisor(getattr(revision, 'review', None), request.user),
                            '仅可从本人签署的已采纳意见提炼项目检查清单', 403)
        if data.get('visibility') == 'public':
            service.require(reads_restricted(request.user, project), '无跨项目发布权限', 403)
        row = service.save_asset(project, request.user, data, catalog)
        return reply(present_asset(row), 201)
    scope, category = request.GET.get('scope', 'all'), request.GET.get('category')
    service.require(scope in ('all', 'project', 'public') and (not category or category in ASSET_DETAILS), '资产筛选无效')
    rows = latest_assets(available_assets(project, scope))
    if category:
        rows = rows.filter(asset__category=category)
    rows = list(rows.select_related('origin__revision__opinion').order_by('-id'))
    total = len(rows) if scope == 'all' and not category else latest_assets(available_assets(project)).count()
    archived = project_policy(project)[1]
    return reply({'results': asset_cards(rows, project, request.user), 'asset_count': total,
                  'read_only': archived, 'can_manage': not archived and can_manage(request.user, project)})


@endpoint('GET')
def asset_detail(request, project, data, pk):
    service.number(pk, '资产')
    query = available_assets(project).filter(asset_id=pk).select_related('origin__revision__opinion')
    latest = service.pick(latest_assets(query))
    version = get_version(request)
    row = service.pick(query.filter(version=version)) if version is not None else latest
    result, = asset_cards([row], project, request.user)
    result['versions'] = list(query.values_list('version', flat=True))
    result['can_revise'] = (row.asset.project_id == project.pk and row.version == latest.version
                            and not project_policy(project)[1] and can_manage(request.user, project))
    if row.asset.project_id == project.pk and row.recipe_id:
        result['target'] = {'kind': 'recipe', 'id': row.recipe_id, 'version': row.recipe_version}
    return reply(result)


@endpoint('POST')
def asset_revision(request, project, data, pk):
    require_manager(request.user, project)
    service.number(pk, '资产')
    previous = service.pick(ExpertAssetVersion.objects.select_related('asset').filter(asset_id=pk, asset__project=project))
    if previous.visibility == 'public' or data.get('visibility') == 'public':
        service.require(reads_restricted(request.user, project), '无跨项目发布权限', 403)
    service.require(previous.version == service.number(data.get('version'), '资产版本'), '资产已换版，请刷新重试', 409)
    return reply(present_asset(service.save_asset(project, request.user, data, source_catalog(project), previous)), 201)


@endpoint('GET')
def recommend(request, project, data):
    context = request.GET.get('context')
    service.require(context in CONTEXT_CATEGORIES, '推荐场景无效')
    filters = {key: service.text(request.GET.get(key, ''), key, 100, optional=True)
               for key in ('module', 'product', 'version')}
    return reply({'results': recommendations(project, context, request.user, **filters)})


def visible_impacts(project, user):
    query = ExpertImpact.objects.filter(link__review__revision__opinion__project=project).select_related(
        'link__review__revision__opinion', 'trigger_revision__opinion', 'todo__owner', 'resolved_by',
    )
    return query if can_manage(user, project) else query.filter(todo__owner=user)


def impact_basis(row, latest, project, user, catalog):
    original = row.link.review.revision
    trigger = row.trigger_revision
    return (latest is not None and can_read_revision(latest, project, user, catalog)
            and can_read_revision(original, project, user, catalog)
            and (trigger is None or (trigger.opinion_id in (original.opinion_id, original.meeting_origin_id)
                                     and can_read_revision(trigger, project, user, catalog))))


def present_impact(row, case, latest, basis_visible, manager, writable):
    trigger = row.trigger_revision
    result_visible = basis_visible or manager
    return {
        'id': row.pk, 'case_id': row.link.target_id, 'case_code': case.case_id if case else '',
        'case_title': case.name if case else '用例已删除', 'case_version': row.link.target_version,
        'todo_id': row.todo_id, 'owner': person(row.todo.owner) if row.todo_id else None,
        'cause': row.cause, 'change_note': trigger.change_note if basis_visible and trigger else '',
        'opinion': revision_reference(row.link.review.revision) if basis_visible else None,
        'current_opinion': revision_reference(latest) if basis_visible else None,
        'trigger_opinion': revision_reference(trigger) if basis_visible and trigger else None,
        'resolution': row.resolution if result_visible else '', 'resolved': bool(row.resolved_at),
        'resolved_by': person(row.resolved_by) if result_visible else None,
        'resolved_at': row.resolved_at.isoformat() if result_visible and row.resolved_at else None,
        'can_resolve': writable and not row.resolved_at and result_visible,
    }


@endpoint('GET')
def impacts(request, project, data):
    user = request.user
    rows = list(visible_impacts(project, user))
    cases = ManagedTestCase.objects.filter(project=project, pk__in=[row.link.target_id for row in rows]).in_bulk()
    ids = {row.link.review.revision.opinion_id for row in rows}
    revisions = {rev.opinion_id: rev for rev in current_revisions(project).filter(opinion_id__in=ids)}
    manager, catalog = reads_restricted(user, project), source_catalog(project) if rows else {}
    archived = project_policy(project)[1]
    writable = not archived and is_supervisor(user) and (manager or can_write_opinion(user, project))
    results = []
    for row in rows:
        latest = revisions.get(row.link.review.revision.opinion_id)
        basis = impact_basis(row, latest, project, user, catalog)
        results.append(present_impact(row, cases.get(row.link.target_id), latest, basis, manager, writable))
    return reply({'results': results, 'read_only': archived, 'can_write': writable})


@endpoint('POST')
def resolve_impact(request, project, data, pk):
    service.require(is_supervisor(request.user) and (can_write_opinion(request.user, project) or can_manage(request.user, project)),
                    '仅本项目测试主管可确认复核结论', 403)
    service.number(pk, '复核待办')
    impact = service.pick(visible_impacts(project, request.user).filter(pk=pk))
    manager = reads_restricted(request.user, project)
    latest = current_revisions(project).filter(opinion_id=impact.link.review.revision.opinion_id).first()
    basis = impact_basis(impact, latest, project, request.user, source_catalog(project))
    service.require(manager or can_write_opinion(request.user, project), '需要本项目办理权限', 403)
    service.require(basis or manager, '来源资料已受限，请由项目负责人办理', 403)
    service.require(not impact.resolved_at, '此待办已复核', 409)
    impact.resolution = service.text(data.get('resolution'), '复核结果与行动', 2000)
    impact.resolved_at = timezone.now()
    impact.resolved_by = request.user
    impact.save(update_fields=['resolution', 'resolved_at', 'resolved_by', 'updated_at'])
    if impact.todo_id:
        TodoItem.objects.filter(pk=impact.todo_id, project=project).update(status='done', updated_at=impact.resolved_at)
    case = ManagedTestCase.objects.filter(project=project, pk=impact.link.target_id).first()
    return reply(present_impact(impact, case, latest, basis, manager, True))
