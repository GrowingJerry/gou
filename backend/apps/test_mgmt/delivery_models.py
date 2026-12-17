from uuid import uuid4

from django.db import models

from apps.core.models import BaseModel, Project


class DeliveryRepository(BaseModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='delivery_repositories')
    key = models.SlugField(max_length=80)
    gitlab_project_id = models.PositiveBigIntegerField()
    base_url = models.URLField(max_length=500)
    web_url = models.URLField(max_length=500, blank=True)
    branch_rules = models.JSONField(default=list)
    tag_rules = models.JSONField(default=list)
    pipeline_ref = models.CharField(max_length=255, blank=True)
    contract_path = models.CharField(max_length=400, blank=True)
    artifact_job = models.CharField(max_length=150, blank=True)
    artifact_path = models.CharField(max_length=400, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['project', 'key'], name='mgmt_delivery_repo_key')]


class DeliveryEnvironment(BaseModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='delivery_environments')
    repository = models.ForeignKey(DeliveryRepository, on_delete=models.RESTRICT, null=True, blank=True)
    responsible = models.ForeignKey('auth.User', on_delete=models.SET_NULL, null=True)
    name = models.CharField(max_length=120)
    target = models.SlugField(max_length=80)
    access_url = models.URLField(max_length=500, unique=True)
    mode = models.CharField(max_length=10)
    gitlab_environment = models.CharField(max_length=255, blank=True)
    auto_submit = models.BooleanField(default=False)
    current_submission = models.ForeignKey('TestSubmission', on_delete=models.SET_NULL, null=True, related_name='+')
    changing_submission = models.ForeignKey('TestSubmission', on_delete=models.SET_NULL, null=True, related_name='+')


class TestSubmission(BaseModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='test_submissions')
    environment = models.ForeignKey(DeliveryEnvironment, on_delete=models.RESTRICT, related_name='submissions')
    repository = models.ForeignKey(DeliveryRepository, on_delete=models.RESTRICT, null=True)
    rollback_of = models.ForeignKey('self', on_delete=models.SET_NULL, null=True)
    title = models.CharField(max_length=200)
    ref_type = models.CharField(max_length=20)
    ref = models.CharField(max_length=255)
    requested_sha = models.CharField(max_length=120)
    actual_sha = models.CharField(max_length=120, blank=True)
    access_url = models.URLField(max_length=500)
    source = models.JSONField(default=dict)
    changes = models.JSONField(default=list)
    status = models.CharField(max_length=24, default='requested')
    message = models.CharField(max_length=300, blank=True)
    attempt = models.UUIDField(default=uuid4, editable=False)
    pipeline_id = models.PositiveBigIntegerField(null=True)
    pipeline_url = models.URLField(max_length=600, blank=True)
    deploy_job_url = models.URLField(max_length=600, blank=True)
    ready_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ['-id']
        constraints = [models.UniqueConstraint(fields=['repository', 'pipeline_id'], name='mgmt_delivery_pipeline')]


class DeliveryUse(BaseModel):
    submission = models.ForeignKey(TestSubmission, on_delete=models.CASCADE, related_name='uses')
    user = models.ForeignKey('auth.User', on_delete=models.SET_NULL, null=True)
    task = models.CharField(max_length=160)
    manual = models.BooleanField(default=False)
    expires_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [models.Index(fields=['submission', 'ended_at', 'expires_at'], name='mgmt_delivery_active_use')]


class GitLabDeliveryEvent(BaseModel):
    repository = models.ForeignKey(DeliveryRepository, on_delete=models.CASCADE)
    event_id = models.CharField(max_length=120)
    fingerprint = models.CharField(max_length=64)
    result = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['repository', 'event_id'], name='mgmt_gitlab_event_once')]
