from django.db import models

from apps.core.models import BaseModel, Project


class FactoryTemplate(BaseModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    name = models.CharField(max_length=150)
    source_dataset = models.ForeignKey('test_mgmt.DataSet', null=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ['-id']


class FactoryTemplateVersion(BaseModel):
    template = models.ForeignKey(FactoryTemplate, on_delete=models.CASCADE, related_name='versions')
    version = models.PositiveIntegerField()
    rules = models.JSONField(default=list)
    rows = models.JSONField(default=list)

    class Meta:
        ordering = ['-version']
        constraints = [models.UniqueConstraint(fields=['template', 'version'], name='factory_template_version_uniq')]


class FactoryRecipe(BaseModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    name = models.CharField(max_length=150)
    variant = models.CharField(max_length=20, blank=True)
    expected = models.CharField(max_length=500, blank=True)
    steps = models.JSONField(default=list)

    class Meta:
        ordering = ['-id']


class FactoryRun(BaseModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    recipe = models.ForeignKey(FactoryRecipe, on_delete=models.RESTRICT)
    run_key = models.UUIDField()
    submission_id = models.PositiveBigIntegerField()
    environment_id = models.PositiveBigIntegerField()
    environment_name = models.CharField(max_length=150)
    actual_sha = models.CharField(max_length=120)
    target_fingerprint = models.CharField(max_length=64)
    plan = models.JSONField()
    progress = models.JSONField(default=dict)
    status = models.CharField(max_length=24, default='pending')
    hold = models.BooleanField(default=False)
    claim = models.UUIDField(null=True)
    claim_expires_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ['-id']
        constraints = [models.UniqueConstraint(fields=['project', 'run_key'], name='factory_run_key_uniq')]
        indexes = [models.Index(fields=['project', 'submission_id', 'recipe', 'status'], name='factory_run_scope_idx')]


class FactoryObject(BaseModel):
    run = models.ForeignKey(FactoryRun, on_delete=models.CASCADE, related_name='objects_created')
    row_id = models.CharField(max_length=64)
    step_index = models.PositiveIntegerField()
    output = models.CharField(max_length=64)
    business_id = models.JSONField()
    owner_token = models.UUIDField(unique=True)
    cleanup_state = models.CharField(max_length=20, default='pending')

    class Meta:
        ordering = ['-id']
        constraints = [models.UniqueConstraint(fields=['run', 'row_id', 'step_index'], name='factory_run_object_uniq')]
