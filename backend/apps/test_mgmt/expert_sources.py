import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property

from .expert_models import ExpertOpinionRevision, current_revisions
from .integrations import configuration
from .models import KnowledgeArticle, PmState
from apps.core.accounts import is_supervisor


def reads_restricted(user, project):
    return is_supervisor(user)


RESTRICTED_FLAGS = {'restricted', 'controlled', 'private', 'confidential'}
TDSP_REF = re.compile(r'tdsp:([1-9][0-9]*):([1-9][0-9]{0,14})')


def content_version(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


@dataclass(frozen=True)
class Source:
    kind: str
    id: str
    version: str
    title: str
    visibility: str
    version_label: str = ''
    updated_at: datetime | None = None

    def readable_by(self, user, project):
        return self.visibility == 'project' or (is_supervisor(user) and reads_restricted(user, project))

    def as_dict(self):
        return {'kind': self.kind, 'id': self.id, 'version': self.version,
                'title': self.title, 'visibility': self.visibility}


class SourceCatalog(dict):
    def __init__(self, project):
        super().__init__()
        self.project = project

    @cached_property
    def meeting_origins(self):
        references = ExpertOpinionRevision.objects.filter(
            opinion__project=self.project, meeting_origin__isnull=False,
        ).order_by().values('meeting_origin_id')
        return {row.opinion_id: row for row in current_revisions(self.project).filter(
            opinion_id__in=references, source_kind='meeting', meeting_origin__isnull=True,
        )}


def article_source(row):
    if row.source_ref:
        return None
    return Source('article', str(row.pk), content_version(row.title, row.summary, row.content, row.status),
                  row.title, 'project' if row.status == 'published' else 'restricted')


def source_catalog(project, kinds=('article', 'pm_document'), article_id=None):
    sources = SourceCatalog(project)
    if 'article' in kinds:
        articles = KnowledgeArticle.objects.filter(project=project, source_ref='')
        if article_id is not None:
            articles = articles.filter(pk=article_id)
        # Mirrored rows cannot prove the original system's access controls.
        for row in articles:
            item = article_source(row)
            sources[item.kind, item.id] = item
    if 'pm_document' in kinds:
        state = PmState.objects.filter(project=project).values_list('state', flat=True).first()
        detail = (state or {}).get('project', {})
        if detail.get('classification') == 'CONTROLLED' or not detail.get('stages'):
            return sources
        try:
            remote, _, _ = configuration(project, 'tdsp')
        except (ValueError, TypeError, AttributeError):
            return sources
        for stage in detail['stages']:
            if not stage.get('id') or str(stage.get('projectId', project.pk)) != str(project.pk):
                continue
            for doc in stage.get('docs', []):
                ref, version = doc.get('sourceRef'), doc.get('version')
                match = TDSP_REF.fullmatch(ref) if isinstance(ref, str) else None
                if (not match or match[1] != str(remote) or not doc.get('type')
                        or type(version) is not int or version <= 0 or type(doc.get('sourceRevisionId')) is not int
                        or doc['sourceRevisionId'] != version or doc.get('attachmentId') or doc.get('attachmentName')
                        or str(doc.get('documentId', match[2])) != match[2]):
                    continue
                visibility = 'restricted' if doc.get('status') != 'APPROVED' or any(
                    str(row.get(flag, '')).strip().casefold() in RESTRICTED_FLAGS
                    for row in (stage, doc) for flag in ('visibility', 'classification')
                ) else 'project'
                key = f"{stage['id']}:{doc['type']}:{ref}"
                if len(key) > 200:
                    continue
                digest = content_version(version, ref, stage.get('cycle'), stage.get('inputRevision'), visibility)
                timestamp = doc.get('reviewedAt') or doc.get('linkedAt')
                try:
                    updated_at = datetime.fromisoformat(timestamp) if isinstance(timestamp, str) else None
                except ValueError:
                    updated_at = None
                item = Source('pm_document', key, digest, doc.get('label') or doc['type'], visibility,
                              doc.get('sourceLabel') or str(version),
                              updated_at if updated_at and updated_at.tzinfo else None)
                sources[item.kind, item.id] = item
    return sources


def source_is_current(revision, sources):
    if revision.source_kind == 'meeting':
        if not revision.meeting_origin_id:
            return True
        origin = sources.meeting_origins.get(revision.meeting_origin_id)
        return bool(origin and (origin.source_id, origin.source_version) == (revision.source_id, revision.source_version))
    source = sources.get((revision.source_kind, revision.source_id))
    return bool(source and source.version == revision.source_version)


def revision_source_visibility(revision, sources):
    if revision.source_kind == 'meeting':
        if not revision.meeting_origin_id:
            return revision.visibility
        source = sources.meeting_origins.get(revision.meeting_origin_id)
    else:
        source = sources.get((revision.source_kind, revision.source_id))
    return source.visibility if source else None


def can_read_revision(revision, project, user, sources):
    if revision.source_kind == 'meeting' and revision.meeting_origin_id:
        origin = sources.meeting_origins.get(revision.meeting_origin_id)
        if not origin or not (origin.visibility == 'project' or (is_supervisor(user) and reads_restricted(user, project))
                              or origin.opinion.created_by_id == user.pk):
            return False
    elif revision.source_kind != 'meeting':
        source = sources.get((revision.source_kind, revision.source_id))
        if not source or not source.readable_by(user, project):
            return False
    return (revision.visibility == 'project' or (is_supervisor(user) and reads_restricted(user, project))
            or revision.opinion.created_by_id == user.pk)
