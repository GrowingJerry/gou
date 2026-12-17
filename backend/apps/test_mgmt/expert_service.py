from django.db import transaction
from django.utils import timezone

from apps.core.models import Project
from apps.core.permissions import user_can_access_project

from .expert_assets import ADOPTED, ASSET_DETAILS, TARGET_KINDS, case_version, factory_recipes, latest_assets, recipe_version
from .expert_models import ExpertAsset, ExpertAssetVersion, ExpertConflict, ExpertImpact, ExpertLink, ExpertOpinion, ExpertOpinionRevision
from .expert_sources import can_read_revision, revision_source_visibility, source_catalog, source_is_current
from .models import ManagedTestCase, TodoItem
from .project_policy import project_policy
from .resources import invalidate_plans


class ExpertError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def require(condition, message, status=400):
    if not condition:
        raise ExpertError(message, status)


def text(value, name, limit, *, optional=False, preserve=False):
    require(isinstance(value, str), f'{name}必须是文本')
    trimmed = value.strip()
    require((optional or trimmed) and len(value if preserve else trimmed) <= limit,
            f'{name}不能为空或超过 {limit} 字')
    require('\x00' not in value and not any('\ud800' <= char <= '\udfff' for char in value), f'{name}包含无效字符')
    return value if preserve else trimmed


def number(value, name):
    require(type(value) is int and 0 < value < 2**63, f'{name}编号无效')
    return value


def pick(query, message='记录不存在或不可见'):
    row = query.first()
    require(row is not None, message, 404)
    return row


def opinion_fields(data, project, user, sources, previous=None):
    fields = {}
    for key, label, limit in (
        ('title', '意见标题', 200), ('original_text', '专家原话', 10000),
        ('expert_role', '专家角色', 100), ('requirement', '关联需求', 200),
        ('product', '适用产品', 100), ('version_scope', '适用版本', 100), ('module', '业务模块', 100),
    ):
        fields[key] = text(data.get(key, getattr(previous, key, '')), label, limit, optional=key == 'module',
                           preserve=key == 'original_text')
    fields['change_note'] = text(data.get('change_note', ''), '修订说明', 2000, optional=previous is None)
    return fields | opinion_source(data, project, user, sources, previous)


def opinion_source(data, project, user, sources, previous=None, *, preflight=False):
    visibility = data.get('visibility', getattr(previous, 'visibility', 'project'))
    require(visibility in ('project', 'restricted'), '可见范围无效')
    source = data.get('source')
    if previous and 'source' not in data:
        source = {'kind': previous.source_kind, 'id': previous.source_id,
                  'version': previous.source_version, 'section': previous.source_section}
    require(isinstance(source, dict), '请选择来源')
    kind = source.get('kind')
    require(kind in ('meeting', 'article', 'pm_document'), '来源类型无效')
    source_id = text(source.get('id', ''), '来源', 200, optional=preflight and kind == 'meeting')
    if previous and previous.source_kind != 'meeting':
        require((kind, source_id) == (previous.source_kind, previous.source_id), '仅可更新原文档的版本，不可改绑来源', 409)
    section = text(source.get('section', ''), '会议议题或文档章节', 200, optional=preflight or kind == 'meeting')
    origin_id = None
    if kind == 'meeting':
        version = text(source.get('version', ''), '会议时间或来源版本', 64, optional=True)
        reference = None
        if 'opinion' in source:
            reference = meeting_reference(project, user, sources, source['opinion'])
        elif previous and previous.meeting_origin_id:
            reference = sources.meeting_origins.get(previous.meeting_origin_id)
            require(reference is not None, '记录不存在或不可见', 404)
        if reference:
            origin_id = reference.meeting_origin_id or reference.opinion_id
            if previous:
                require(origin_id == (previous.meeting_origin_id or previous.opinion_id), '请保留原会议来源', 409)
            if preflight and not source_id:
                source_id = reference.source_id
            if preflight and 'version' not in source:
                version = reference.source_version
            require((source_id, version) == (reference.source_id, reference.source_version), '会议来源已变更，请核对新版本', 409)
            if reference.visibility == 'restricted' or revision_source_visibility(reference, sources) == 'restricted':
                visibility = 'restricted'
            if previous and origin_id == previous.opinion_id:
                origin_id = None
    else:
        require('opinion' not in source, '会议引用不能用于文档来源')
        require(not previous or not previous.meeting_origin_id, '请保留原会议来源', 409)
        if previous and previous.source_kind == 'meeting':
            require(not ExpertOpinionRevision.objects.filter(meeting_origin_id=previous.opinion_id).exists(),
                    '此会议已有引用意见，请保留原会议来源', 409)
        item = sources.get((kind, source_id))
        require(item and item.readable_by(user, project), '来源不存在或不可见', 404)
        if not preflight or 'version' in source:
            require(source.get('version') == item.version, '来源已更新，请核对新版本', 409)
        version = item.version
        if item.visibility == 'restricted':
            visibility = 'restricted'
    if previous and previous.visibility == 'restricted':
        visibility = 'restricted'
    return {'source_kind': kind, 'source_id': source_id, 'source_version': version,
            'source_section': section, 'meeting_origin_id': origin_id, 'visibility': visibility}


def current_opinion(project, user, pk, sources):
    number(pk, '意见')
    query = ExpertOpinionRevision.objects.select_related('opinion', 'review')
    revision = pick(query.filter(opinion__project=project, opinion_id=pk))
    require(can_read_revision(revision, project, user, sources), '记录不存在或不可见', 404)
    return revision


def meeting_reference(project, user, sources, opinion_id):
    revision = current_opinion(project, user, opinion_id, sources)
    require(revision.source_kind == 'meeting', '记录不存在或不可见', 404)
    require(source_is_current(revision, sources), '会议来源已更新，请重新选择', 409)
    return revision


def require_current(revision, data, sources, *, check_source=True):
    version = number(data.get('revision'), '意见版本')
    require(revision.version == version, '意见版本已更新，请刷新后再操作', 409)
    if check_source:
        require(source_is_current(revision, sources), '来源版本已变更，请先登记修订', 409)


def create_conflict(project, user, data, sources):
    ids = data.get('opinions')
    require(isinstance(ids, list) and 2 <= len(ids) <= 20, '请选择 2 至 20 条冲突意见')
    distinct = {number(value, '意见') for value in ids}
    require(len(distinct) == len(ids), '冲突分组包含重复意见')
    revisions = [current_opinion(project, user, value, sources) for value in distinct]
    require(not any(revision.opinion.conflict_id for revision in revisions), '意见已在其他冲突组内', 409)
    require(len({revision.visibility for revision in revisions}) == 1, '分组意见必须具有相同可见范围')
    group = ExpertConflict.objects.create(project=project, created_by=user,
                                          rationale=text(data.get('rationale'), '取舍理由', 4000))
    ExpertOpinion.objects.filter(pk__in=distinct, project=project).update(conflict=group)
    return group


def target_records(project, kind):
    if kind == 'case':
        for row in ManagedTestCase.objects.filter(project=project):
            yield {'kind': kind, 'id': row.pk, 'version': case_version(row), 'title': row.name}
    elif kind == 'recipe':
        recipes = factory_recipes(project)
        if recipes is not None:
            for row in recipes:
                yield {'kind': kind, 'id': row.pk, 'version': recipe_version(row), 'title': row.name}
    else:
        for row in latest_assets(ExpertAssetVersion.objects.filter(asset__project=project, asset__category=kind)):
            yield {'kind': kind, 'id': row.asset_id, 'version': str(row.version), 'title': row.title}


def verified_target(project, target, *, revision=None, only_kind=None):
    require(isinstance(target, dict), '请选择测试行动')
    kind = target.get('kind')
    require(kind in TARGET_KINDS and (only_kind is None or kind == only_kind), '测试行动类型无效')
    target_id = number(target.get('id'), '测试行动')
    version = text(target.get('version'), '测试行动版本', 64)
    if kind == 'case':
        row = pick(ManagedTestCase.objects.filter(project=project, pk=target_id), '用例不存在')
        actual = case_version(row)
    elif kind == 'recipe':
        recipes = factory_recipes(project)
        require(recipes is not None, '配方不存在', 404)
        row = pick(recipes.filter(pk=target_id), '配方不存在')
        actual = recipe_version(row)
    else:
        row = pick(ExpertAssetVersion.objects.filter(asset_id=target_id, asset__project=project, asset__category=kind),
                   '资产不存在')
        if revision:
            for key in ('product', 'version_scope', 'module'):
                scope = getattr(row, key)
                intended = getattr(revision, key)
                require(not scope or scope.casefold() == intended.casefold(), '资产与意见的适用范围不一致', 409)
        actual = str(row.version)
    require(actual == version, '测试行动已换版，请重新选择', 409)
    return kind, target_id, version


def check_curated_text(fields, review, sources):
    if not review:
        return
    revision = review.revision
    source = sources.get((revision.source_kind, revision.source_id))
    values = [fields[key] for key in ('title', 'summary', 'module', 'product', 'version_scope')]
    values.extend(fields['details'].values())

    def normalize(value):
        return ''.join(value.casefold().split())

    published = [normalize(value) for value in values]
    originals = [revision.original_text, review.reason, review.conclusion, revision.change_note]
    if revision.visibility == 'restricted' or revision_source_visibility(revision, sources) == 'restricted':
        originals.extend((revision.title, revision.source_section, revision.expert_role, revision.requirement))
        if revision.source_kind == 'meeting':
            originals.append(revision.source_id)
        elif source:
            originals.append(source.title)
    for original in map(normalize, originals):
        if original and any(original == value or (len(original) >= 8 and original in value) for value in published):
            raise ExpertError('请独立提炼可共享经验，不得复制原话、评审内容或受限来源信息')


def save_asset(project, user, data, sources, previous=None):
    category = previous.asset.category if previous else data.get('category')
    require(isinstance(category, str) and category in ASSET_DETAILS, '资产类别无效')
    require(data.get('category', category) == category, '资产类别不可更改')
    fields = {}
    for key, label, limit in (
        ('title', '资产标题', 200), ('summary', '整理后的摘要', 2000),
        ('module', '业务模块', 100), ('product', '适用产品', 100), ('version_scope', '适用版本', 100),
    ):
        fields[key] = text(data.get(key, getattr(previous, key, '')), label, limit,
                           optional=key not in ('title', 'summary'))
    details = data.get('details', getattr(previous, 'details', None))
    require(isinstance(details, dict) and set(details) == set(ASSET_DETAILS[category]), '请填写本类别的整理字段')
    fields['details'] = {key: text(details[key], key, 3000) for key in ASSET_DETAILS[category]}
    fields['visibility'] = data.get('visibility', getattr(previous, 'visibility', 'project'))
    require(fields['visibility'] in ('project', 'public'), '资产可见范围无效')
    require(category not in ('risk', 'checklist') or fields['visibility'] == 'project', '项目风险与清单仅在项目内共享')
    if fields['visibility'] == 'public':
        require(data.get('confirm_public') is True, '请确认对外共享的内容已脱敏')
    if category == 'recipe':
        target = data.get('target')
        if previous and 'target' not in data:
            target = {'kind': 'recipe', 'id': previous.recipe_id, 'version': previous.recipe_version}
        _, fields['recipe_id'], fields['recipe_version'] = verified_target(project, target, only_kind='recipe')
    origin, review = data.get('origin'), previous.origin if previous else None
    if origin is not None:
        require(isinstance(origin, dict), '提炼来源无效')
        revision = current_opinion(project, user, number(origin.get('id'), '意见'), sources)
        require_current(revision, origin, sources)
        review = getattr(revision, 'review', None)
        require(review and review.decision in ADOPTED, '仅可从采纳或部分采纳的意见提炼', 409)
        require(not previous or not previous.origin_id or previous.origin.revision.opinion_id == revision.opinion_id,
                '不可将提炼资产改绑到另一条意见', 409)
    check_curated_text(fields, review, sources)
    fields['origin'] = review
    if previous:
        asset, version = previous.asset, previous.version + 1
    else:
        asset, version = ExpertAsset.objects.create(project=project, created_by=user, category=category), 1
    saved = ExpertAssetVersion.objects.create(asset=asset, version=version, created_by=user, **fields)
    if previous and category in ('risk', 'checklist'):
        asset_impacts(project, category, asset.pk, str(version))
    return saved


def mark_impact(project, link, cause, sources, next_revision=None):
    if ExpertImpact.objects.filter(link=link).exists():
        return
    case = ManagedTestCase.objects.filter(project=project, pk=link.target_id).select_related('created_by').first()
    if not case:
        return
    ManagedTestCase.objects.filter(pk=case.pk).exclude(status='draft').update(status='draft', updated_at=timezone.now())
    invalidate_plans(project, case.pk)
    revision = link.review.revision
    candidate = case.created_by
    if (candidate and candidate.is_active and user_can_access_project(candidate, project)
            and can_read_revision(revision, project, candidate, sources)
            and (not next_revision or can_read_revision(next_revision, project, candidate, sources))):
        owner_id = candidate.pk
    else:
        owner_id = project.owner_id
    impact = ExpertImpact.objects.create(link=link, cause=cause, trigger_revision=next_revision)
    impact.todo = TodoItem.objects.create(
        project=project, owner_id=owner_id, title=f'到知识库复核专家依据及回归用例 · {case.case_id}',
        todo_type='expert_review', priority='high',
        payload={'expert_impact_id': impact.pk, 'case_id': case.pk,
                 'path': f'/knowledge?project={project.pk}&expert=impacts&impact={impact.pk}'},
    )
    impact.save(update_fields=['todo', 'updated_at'])


def revision_impacts(project, revision, cause, sources, next_revision):
    links = ExpertLink.objects.filter(review__revision=revision, target_kind='case', impact__isnull=True)
    for link in links.select_related('review__revision__opinion'):
        mark_impact(project, link, cause, sources, next_revision)
    if (revision.source_kind == 'meeting' and not revision.meeting_origin_id
            and (revision.source_id, revision.source_version) != (next_revision.source_id, next_revision.source_version)):
        linked_cases = ExpertLink.objects.filter(review__revision__meeting_origin_id=revision.opinion_id,
                                                 target_kind='case', impact__isnull=True)
        current_sources = source_catalog(project, kinds=())
        for link in linked_cases.select_related('review__revision__opinion'):
            if not source_is_current(link.review.revision, current_sources):
                mark_impact(project, link, 'source', current_sources, next_revision)


def asset_impacts(project, kind, target_id, current_version):
    review_ids = ExpertLink.objects.filter(
        review__revision__opinion__project=project, target_kind=kind, target_id=target_id,
    ).exclude(target_version=current_version).values('review_id')
    links = ExpertLink.objects.filter(
        review_id__in=review_ids, target_kind='case', impact__isnull=True,
    ).select_related('review__revision__opinion')
    sources = source_catalog(project)
    for link in links:
        mark_impact(project, link, 'asset', sources)


def refresh_recipe_impacts(project_id, recipe_id, version):
    if not ExpertLink.objects.filter(target_kind='recipe', target_id=recipe_id,
                                     review__revision__opinion__project_id=project_id).exists():
        return
    with transaction.atomic():
        project = Project.objects.select_for_update().filter(pk=project_id).first()
        if project and not any(project_policy(project)):
            asset_impacts(project, 'recipe', recipe_id, version)


def refresh_source_impacts(project_id, kind, source_id=None):
    links = ExpertLink.objects.filter(
        review__revision__opinion__project_id=project_id, review__revision__source_kind=kind,
        target_kind='case', impact__isnull=True,
    ).select_related('review__revision__opinion')
    if source_id is not None:
        links = links.filter(review__revision__source_id=source_id)
    if not links.exists():
        return
    with transaction.atomic():
        project = Project.objects.select_for_update().filter(pk=project_id).first()
        if not project or any(project_policy(project)):
            return
        sources = source_catalog(project, (kind,), article_id=source_id)
        for link in links:
            if not source_is_current(link.review.revision, sources):
                mark_impact(project, link, 'source', sources)
