from django.apps import apps
from django.db.models import Exists, OuterRef, Q, Subquery

from apps.core.permissions import user_can_access_project
from .expert_models import ExpertAssetVersion, ExpertLink, ExpertOpinionRevision
from .expert_sources import content_version, revision_source_visibility, source_catalog, source_is_current
from .models import ManagedTestCase, PmState
from .project_policy import project_policy


CONTEXT_CATEGORIES = {'submission': 'defect', 'contract': 'contract', 'deployment': 'environment', 'recipe': 'recipe'}
ASSET_DETAILS = {
    'defect': ('trigger', 'reproduction', 'fix_version', 'assertion'),
    'recipe': ('precondition', 'environment', 'inputs', 'outputs', 'cleanup'),
    'contract': ('compatibility', 'permissions', 'idempotency', 'errors'),
    'environment': ('symptom', 'diagnosis', 'steps'),
    'risk': ('trigger', 'mitigation'),
    'checklist': ('checks',),
}
TARGET_KINDS = ('risk', 'case', 'recipe', 'checklist')
ADOPTED = ('adopted', 'partial')


def opinion_ref(revision):
    return f'expert-opinion:{revision.opinion_id}:{revision.version}'


def asset_ref(version):
    return f'expert-asset:{version.asset_id}:{version.version}'


def case_version(row):
    return content_version(row.case_id, row.name, row.case_type, row.steps, row.expected, row.source_ref, row.priority)


def factory_recipes(project):
    try:
        model = apps.get_model('test_mgmt', 'FactoryRecipe')
    except LookupError:
        return None
    return model.objects.filter(project=project)


def recipe_version(row):
    return content_version(row.name, row.variant, row.expected, row.steps)


def latest_assets(query):
    latest = ExpertAssetVersion.objects.filter(asset_id=OuterRef('asset_id')).order_by('-version').values('version')[:1]
    return query.filter(version=Subquery(latest))


def available_assets(project, scope='all'):
    query = ExpertAssetVersion.objects.select_related('asset')
    if scope == 'project':
        return query.filter(asset__project=project)
    controlled = PmState.objects.filter(state__project__classification='CONTROLLED').values('project_id')
    withdrawal = ExpertAssetVersion.objects.filter(asset_id=OuterRef('asset_id'), version__gt=OuterRef('version'),
                                                    visibility='project')
    public = Q(visibility='public') & ~Q(asset__project_id__in=controlled) & ~Exists(withdrawal)
    return query.filter(public if scope == 'public' else Q(asset__project=project) | public)


def present_asset(row):
    return {
        'id': row.asset_id, 'version': row.version, 'version_ref': asset_ref(row), 'category': row.asset.category,
        'title': row.title, 'summary': row.summary, 'module': row.module, 'product': row.product,
        'version_scope': row.version_scope, 'details': row.details, 'visibility': row.visibility,
    }


def recommendations(project, context, user, *, module='', product='', version=''):
    """Return published cards only. Each context selects one type of reusable asset."""
    category = CONTEXT_CATEGORIES.get(context)
    if not category or not user_can_access_project(user, project) or project_policy(project)[0]:
        return []
    query = latest_assets(available_assets(project)).filter(asset__category=category).order_by('-id')
    for field, value in (('module', module), ('product', product), ('version_scope', version)):
        if value:
            query = query.filter(Q(**{field: ''}) | Q(**{f'{field}__iexact': value}))
    if category != 'recipe':
        return [present_asset(row) for row in query[:50]]
    recipes = factory_recipes(project)
    if recipes is None:
        return []
    versions = {row.pk: recipe_version(row) for row in recipes}
    rows = []
    for row in query.filter(asset__project=project, recipe_id__in=versions):
        if versions[row.recipe_id] == row.recipe_version:
            rows.append(present_asset(row) | {'recipe_id': row.recipe_id, 'recipe_version': row.recipe_version})
            if len(rows) == 50:
                break
    return rows


def evidence_for_case(project, case_id, user):
    """Resolve current project-visible evidence to opaque, frozen report references."""
    if not user_can_access_project(user, project) or project_policy(project)[0]:
        return []
    cases = ManagedTestCase.objects.filter(project=project)
    if type(case_id) is int and 0 < case_id < 2**63:
        case = cases.filter(pk=case_id).first()
    elif isinstance(case_id, str) and 0 < len(case_id) <= 40:
        case = cases.filter(case_id=case_id).first()
    else:
        return []
    if not case:
        return []
    newest = ExpertOpinionRevision.objects.filter(opinion_id=OuterRef('review__revision__opinion_id'))
    case_links = list(ExpertLink.objects.filter(
        review__revision__opinion__project=project, review__revision__visibility='project',
        review__decision__in=ADOPTED, target_kind='case', target_id=case.pk, target_version=case_version(case),
        review__revision__version=Subquery(newest.order_by('-version').values('version')[:1]),
        impact__isnull=True,
    ).select_related('review__revision'))
    if not case_links:
        return []
    sources = source_catalog(project)
    refs, review_ids = [], []
    for link in case_links:
        revision = link.review.revision
        if source_is_current(revision, sources) and revision_source_visibility(revision, sources) == 'project':
            refs.append(opinion_ref(revision))
            review_ids.append(link.review_id)
    targets = ExpertLink.objects.filter(review_id__in=review_ids, target_kind__in=('risk', 'checklist'))
    versions = {
        (row.asset.category, row.asset_id, str(row.version)): asset_ref(row)
        for row in latest_assets(available_assets(project, 'project')).filter(
            asset_id__in=targets.values('target_id'), asset__category__in=('risk', 'checklist'),
        )
    }
    for link in targets:
        ref = versions.get((link.target_kind, link.target_id, link.target_version))
        if ref:
            refs.append(ref)
    return list(dict.fromkeys(refs))
