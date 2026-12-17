from functools import cached_property

from django.contrib.auth import get_user_model
from django.db.models import Q

from apps.core.accounts import is_supervisor
from apps.core.permissions import can_operate_project

from .pm_progress import label
from .project_policy import project_policy
from .expert_sources import reads_restricted


def can_write_opinion(user, project):
    return can_operate_project(user, project)


def person(user):
    return {'id': user.pk, 'name': label(user)} if user else None


class ReviewerPool:
    """One project's current supervisor roster, reused only within a single request."""

    def __init__(self, project):
        self.project = project
        self.controlled, self.archived = project_policy(project)

    @cached_property
    def supervisors(self):
        people = get_user_model().objects.filter(
            platform_account__role='supervisor', is_active=True,
        ).filter(Q(pk=self.project.owner_id) | Q(pk__in=self.project.members.values('pk'))).select_related('platform_account').order_by('username', 'pk')
        return [user for user in people if is_supervisor(user)]

    def eligibility(self, source, visibility, registrar_id, author_id, *, meeting=None):
        if self.controlled:
            return {'candidates': [], 'reason': '受控项目仅展示目录'}
        if self.archived:
            return {'candidates': [], 'reason': '项目已归档，仅可查看资料和意见'}
        if registrar_id is None or author_id is None:
            return {'candidates': [], 'reason': '缺少原登记人或本版作者，无法核验独立评审资格'}
        candidates = [
            person(user) for user in self.supervisors
            if user.pk not in (registrar_id, author_id)
            and (visibility == 'project' or reads_restricted(user, self.project))
            and (source is None or source.readable_by(user, self.project))
            and (meeting is None or meeting.visibility == 'project' or reads_restricted(user, self.project)
                 or meeting.opinion.created_by_id == user.pk)
        ]
        return {'candidates': candidates, 'reason': '' if candidates else
                '请安排一名有本项目办理权限、能查看此来源和意见的测试主管，原登记人与本版作者须回避'}

    def for_revision(self, revision, catalog):
        source = catalog.get((revision.source_kind, revision.source_id))
        meeting = catalog.meeting_origins.get(revision.meeting_origin_id) if revision.meeting_origin_id else None
        return self.eligibility(source, revision.visibility, revision.opinion.created_by_id,
                                revision.created_by_id, meeting=meeting)
