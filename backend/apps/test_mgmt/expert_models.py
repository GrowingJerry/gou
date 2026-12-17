from django.db import models

from apps.core.models import BaseModel, Project


class ExpertConflict(BaseModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    rationale = models.TextField()


class ExpertOpinion(BaseModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    conflict = models.ForeignKey(ExpertConflict, on_delete=models.SET_NULL, null=True)

    class Meta:
        ordering = ['-id']
        indexes = [models.Index(fields=['project', '-id'], name='expert_opinion_project_idx')]


class ExpertOpinionRevision(BaseModel):
    opinion = models.ForeignKey(ExpertOpinion, on_delete=models.CASCADE, related_name='revisions')
    version = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    original_text = models.TextField()
    expert_role = models.CharField(max_length=100)
    requirement = models.CharField(max_length=200)
    product = models.CharField(max_length=100)
    version_scope = models.CharField(max_length=100)
    module = models.CharField(max_length=100, blank=True)
    source_kind = models.CharField(max_length=20)
    source_id = models.CharField(max_length=200)
    source_version = models.CharField(max_length=64, blank=True)
    source_section = models.CharField(max_length=200, blank=True)
    meeting_origin = models.ForeignKey(ExpertOpinion, on_delete=models.CASCADE, null=True, related_name='+')
    visibility = models.CharField(max_length=12, default='project')
    change_note = models.TextField(blank=True)

    class Meta:
        ordering = ['-version']
        constraints = [models.UniqueConstraint(fields=['opinion', 'version'], name='expert_opinion_version_uniq')]


def current_revisions(project):
    latest = ExpertOpinionRevision.objects.filter(opinion_id=models.OuterRef('opinion_id')).order_by('-version')
    return ExpertOpinionRevision.objects.filter(
        opinion__project=project, version=models.Subquery(latest.values('version')[:1]),
    ).select_related('opinion', 'review')


class ExpertReview(BaseModel):
    revision = models.OneToOneField(ExpertOpinionRevision, on_delete=models.CASCADE, related_name='review')
    reviewer_role = models.CharField(max_length=10, null=True, blank=True)
    reviewer_snapshot = models.JSONField(null=True, blank=True)
    decision = models.CharField(max_length=12)
    reason = models.TextField()
    conclusion = models.TextField()


class ExpertAsset(BaseModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    category = models.CharField(max_length=16)

    class Meta:
        ordering = ['-id']
        indexes = [models.Index(fields=['project', 'category'], name='expert_asset_project_cat_idx')]


class ExpertAssetVersion(BaseModel):
    asset = models.ForeignKey(ExpertAsset, on_delete=models.CASCADE, related_name='versions')
    version = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    summary = models.TextField()
    module = models.CharField(max_length=100, blank=True)
    product = models.CharField(max_length=100, blank=True)
    version_scope = models.CharField(max_length=100, blank=True)
    details = models.JSONField(default=dict)
    visibility = models.CharField(max_length=12, default='project')
    recipe_id = models.PositiveBigIntegerField(null=True)
    recipe_version = models.CharField(max_length=64, blank=True)
    origin = models.ForeignKey(ExpertReview, on_delete=models.SET_NULL, null=True)

    class Meta:
        ordering = ['-version']
        constraints = [models.UniqueConstraint(fields=['asset', 'version'], name='expert_asset_version_uniq')]


class ExpertLink(BaseModel):
    review = models.ForeignKey(ExpertReview, on_delete=models.CASCADE, related_name='links')
    target_kind = models.CharField(max_length=16)
    target_id = models.PositiveBigIntegerField()
    target_version = models.CharField(max_length=64)

    class Meta:
        ordering = ['id']
        constraints = [models.UniqueConstraint(
            fields=['review', 'target_kind', 'target_id', 'target_version'], name='expert_target_version_uniq',
        )]
        indexes = [models.Index(fields=['target_kind', 'target_id'], name='expert_target_lookup_idx')]


class ExpertImpact(BaseModel):
    link = models.OneToOneField(ExpertLink, on_delete=models.CASCADE, related_name='impact')
    todo = models.ForeignKey('test_mgmt.TodoItem', on_delete=models.SET_NULL, null=True)
    trigger_revision = models.ForeignKey(ExpertOpinionRevision, on_delete=models.SET_NULL, null=True, related_name='+')
    cause = models.CharField(max_length=12)
    resolution = models.TextField(blank=True)
    resolved_at = models.DateTimeField(null=True)
    resolved_by = models.ForeignKey('auth.User', on_delete=models.SET_NULL, null=True, related_name='+')

    class Meta:
        ordering = ['-id']


from . import expert_signals  # noqa: E402,F401
