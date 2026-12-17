from dataclasses import dataclass, field
from datetime import datetime

from django.db.models import CharField, Q
from django.db.models.functions import Cast

from . import expert_service as service
from .expert_models import ExpertOpinionRevision, current_revisions
from .expert_review_policy import ReviewerPool, can_write_opinion
from .expert_sources import Source, article_source, can_read_revision, source_catalog
from .expert_views import endpoint, requested_id, summary
from .models import KnowledgeArticle
from .resources import can_manage, reply, scoped


@dataclass
class Material:
    key: str
    kind: str
    id: str
    version: str
    title: str
    visibility: str
    original_text: str
    updated_at: datetime | None
    source: Source | None = None
    article: KnowledgeArticle | None = None
    section: str = ''
    origin_opinion: int | None = None
    revisions: list[ExpertOpinionRevision] = field(default_factory=list)
    pending_count: int = 0
    status: str = 'unstarted'

    def attach(self, revision):
        self.revisions.append(revision)
        review = getattr(revision, 'review', None)
        activity = review.created_at if review else revision.created_at
        self.updated_at = max(self.updated_at, activity) if self.updated_at else activity
        if self.kind == 'pm_document' and len(self.revisions) == 1:
            self.original_text, self.section = revision.original_text, revision.source_section
        if not review:
            self.pending_count += 1
            self.status = 'pending'
        elif not self.pending_count:
            if review.decision == 'clarify':
                self.status = 'clarify'
            elif self.status == 'unstarted':
                self.status = 'decided'

    def matches(self, query):
        if not query:
            return True
        fields = [self.title, self.original_text, self.section]
        if self.article:
            fields.extend((self.article.summary, self.article.expert_name, self.article.client_name))
        if any(query in value.casefold() for value in fields):
            return True
        return any(query in value.casefold() for row in self.revisions
                   for value in (row.title, row.original_text, row.source_section, row.requirement, row.product, row.module))

    def present(self, user, catalog, pool, writable, manager):
        if pool.archived:
            eligibility = {'candidates': [], 'reason': '项目已归档，仅可查看资料和意见'}
        elif not writable:
            eligibility = {'candidates': [], 'reason': '仅有本项目办理权限的成员可登记意见'}
        elif self.article and not self.source:
            eligibility = {'candidates': [], 'reason': '外部同步的知识文章无法核验原系统权限，请选择可验证的项目文档'}
        else:
            eligibility = pool.eligibility(self.source, self.visibility, user.pk, user.pk)
        return {
            'key': self.key, 'kind': self.kind, 'id': self.id, 'version': self.version, 'title': self.title,
            'visibility': self.visibility, 'section': self.section, 'original_text': self.original_text,
            'original_text_kind': 'article' if self.article else 'opinion_excerpt' if self.original_text else 'source_reference',
            'updated_at': self.updated_at.isoformat() if self.updated_at else None, 'origin_opinion': self.origin_opinion,
            'version_label': self.source.version_label if self.source else '',
            'article_id': self.article.pk if self.article else None,
            'article_status': self.article.status if self.article else '',
            'source_updated_at': self.article.updated_at.isoformat() if self.article else
                                 self.source.updated_at.isoformat() if self.source and self.source.updated_at else None,
            'can_edit_article': bool(self.article and self.source and manager and not pool.archived),
            'expert_name': self.article.expert_name if self.article else '',
            'client_name': self.article.client_name if self.article else '',
            'status': self.status, 'pending_count': self.pending_count, 'review_eligibility': eligibility,
            'opinions': [present_revision(row, catalog, pool) for row in self.revisions],
        }


def present_revision(revision, catalog, pool):
    result = summary(revision, catalog)
    if result['decision']:
        eligibility = {'candidates': [], 'reason': '此版本已有评审决定'}
    elif result['source_changed'] and not pool.archived:
        eligibility = {'candidates': [], 'reason': '来源版本已变更，请先登记修订'}
    else:
        eligibility = pool.for_revision(revision, catalog)
    return result | {'review_eligibility': eligibility}


def visible_materials(project, user):
    revisions = current_revisions(project)
    linked_articles = revisions.filter(source_kind='article').order_by().values('source_id')
    articles = scoped('knowledge', project, user).alias(article_id_text=Cast('pk', CharField())).filter(
        Q(category='专家意见') | Q(article_id_text__in=linked_articles),
    )
    catalog = source_catalog(project, kinds=('pm_document',))
    groups = {}
    for key, source in catalog.items():
        if source.readable_by(user, project):
            groups[key] = Material(key=f'{source.kind}:{source.id}', kind=source.kind, id=source.id,
                                   version=source.version, title=source.title, visibility=source.visibility,
                                   original_text='', updated_at=source.updated_at, source=source)
    for article in articles:
        source = article_source(article)
        ref = str(article.pk)
        if source:
            catalog['article', ref] = source
        groups['article', ref] = Material(
            key=f'article:{ref}', kind='article', id=ref, version=source.version if source else '',
            title=article.title, visibility='project' if article.status == 'published' else 'restricted',
            original_text=article.content or article.summary, updated_at=article.updated_at, source=source, article=article,
        )
    for revision in revisions.order_by('-created_at', '-pk'):
        if not can_read_revision(revision, project, user, catalog):
            continue
        kind, ref = revision.source_kind, revision.source_id
        if kind == 'meeting':
            origin = catalog.meeting_origins[revision.meeting_origin_id] if revision.meeting_origin_id else revision
            key = (kind, origin.opinion_id)
            if key not in groups:
                groups[key] = Material(
                    key=f'meeting:{origin.opinion_id}', kind=kind, id=origin.source_id, version=origin.source_version,
                    title=origin.source_id, visibility=origin.visibility, original_text=origin.original_text,
                    section=origin.source_section, updated_at=origin.created_at, origin_opinion=origin.opinion_id,
                )
        else:
            key = (kind, ref)
        groups[key].attach(revision)
    return [group for group in groups.values()
            if group.kind != 'article' or group.revisions or group.article.category == '专家意见'], catalog


@endpoint('GET')
def materials(request, project, data):
    query = request.GET
    needle = service.text(query.get('q', ''), '搜索内容', 200, optional=True).casefold()
    status = query.get('status', 'all')
    service.require(status in ('all', 'unstarted', 'pending', 'clarify', 'decided'), '资料状态无效')
    page = requested_id(query.get('page', '1'), '页码')
    page_size = requested_id(query.get('page_size', '12'), '每页数量')
    service.require(page_size <= 100, '每页最多 100 份资料')
    opinion_id = requested_id(query['opinion'], '意见') if 'opinion' in query else None
    groups, catalog = visible_materials(project, request.user)
    matched = [group for group in groups if (status == 'all' or group.status == status) and group.matches(needle)]
    if 'key' in query:
        matched = [group for group in matched if group.key == query['key']]
    matched.sort(key=lambda group: (group.updated_at is not None, group.updated_at, group.key), reverse=True)
    if opinion_id:
        position = next((i for i, group in enumerate(matched)
                         if any(row.opinion_id == opinion_id for row in group.revisions)), None)
        service.require(position is not None, '记录不存在或不可见', 404)
        page = position // page_size + 1
    page = min(page, max(1, (len(matched) + page_size - 1) // page_size))
    pool = ReviewerPool(project)
    manager = can_manage(request.user, project)
    writable = can_write_opinion(request.user, project) and not pool.archived
    selection = matched[(page - 1) * page_size:page * page_size]
    return reply({
        'results': [group.present(request.user, catalog, pool, writable, manager) for group in selection],
        'total': len(matched), 'source_count': len(groups), 'pending_count': sum(group.pending_count for group in groups),
        'page': page, 'page_size': page_size, 'can_manage': manager, 'can_write': writable, 'read_only': pool.archived,
    })
