from django.db import models

from apps.core.models import BaseModel, Project


class ApiEnvironment(BaseModel):
    """接口测试环境：保存变量、基础地址和启用状态。"""

    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="api_environments"
    )
    name = models.CharField(max_length=100)
    base_url = models.URLField(max_length=500)
    variables = models.JSONField(default=dict, blank=True)
    enabled = models.BooleanField(default=True)

    class Meta:
        db_table = "api_environment"
        ordering = ["-updated_at", "id"]


class ApiCollection(BaseModel):
    """接口测试集合，承载请求编排和执行入口。"""

    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="api_collections"
    )
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True, default="")
    status = models.CharField(max_length=20, default="draft")
    tags = models.JSONField(default=list, blank=True)

    class Meta:
        db_table = "api_collection"
        ordering = ["-updated_at", "id"]


class ApiRequest(BaseModel):
    """集合中的单个接口请求配置。"""

    collection = models.ForeignKey(
        ApiCollection, on_delete=models.CASCADE, related_name="requests"
    )
    name = models.CharField(max_length=150)
    method = models.CharField(max_length=12, default="GET")
    path = models.CharField(max_length=500)
    headers = models.JSONField(default=dict, blank=True)
    query = models.JSONField(default=dict, blank=True)
    body = models.JSONField(default=dict, blank=True)
    expected_status = models.IntegerField(default=200)
    enabled = models.BooleanField(default=True)

    class Meta:
        db_table = "api_request"
        ordering = ["id"]


class ApiRun(BaseModel):
    """接口集合执行记录；真实执行器可按 run_id 接入。"""

    collection = models.ForeignKey(
        ApiCollection, on_delete=models.RESTRICT, related_name="runs"
    )
    environment = models.ForeignKey(
        ApiEnvironment,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="runs",
    )
    status = models.CharField(max_length=20, default="queued")
    total = models.IntegerField(default=0)
    passed = models.IntegerField(default=0)
    failed = models.IntegerField(default=0)
    duration_ms = models.IntegerField(default=0)
    summary = models.JSONField(default=dict, blank=True)
    perf_snapshot = models.JSONField(null=True, editable=False)

    class Meta:
        db_table = "api_run"
        ordering = ["-created_at", "-id"]


class ContractRevision(BaseModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="contract_revisions")
    submission_id = models.PositiveBigIntegerField()
    commit_sha = models.CharField(max_length=120)
    source = models.CharField(max_length=12)
    source_path = models.CharField(max_length=400, blank=True)
    digest = models.CharField(max_length=64)
    base_revision_id = models.PositiveBigIntegerField(null=True)
    version = models.PositiveIntegerField(null=True)
    operations = models.JSONField(default=dict)
    operation_ids = models.JSONField(default=dict)
    diff = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "version"], name="api_contract_version_unique")]
        indexes = [models.Index(fields=["project", "submission_id", "version"], name="api_contract_submission_idx")]


class ContractOperation(BaseModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="contract_operations")
    method = models.CharField(max_length=12)
    path = models.CharField(max_length=500)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "method", "path"], condition=models.Q(active=True),
                                               name="api_contract_active_op_unique")]


class ContractScenario(BaseModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="contract_scenarios")
    name = models.CharField(max_length=200)
    case_id = models.PositiveBigIntegerField()
    version = models.PositiveIntegerField(default=1)
    steps = models.JSONField(default=list)


class ContractRun(BaseModel):
    scenario = models.ForeignKey(ContractScenario, on_delete=models.CASCADE, related_name="runs")
    revision = models.ForeignKey(ContractRevision, on_delete=models.CASCADE)
    submission_id = models.PositiveBigIntegerField()
    environment_id = models.PositiveBigIntegerField()
    perf_snapshot = models.JSONField(null=True, editable=False)
    request_key = models.UUIDField()
    fingerprint = models.CharField(max_length=64)
    scenario_version = models.PositiveIntegerField()
    status = models.CharField(max_length=24, default="running")
    report = models.ForeignKey("test_mgmt.ReportArtifact", on_delete=models.SET_NULL, null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["scenario", "request_key"], name="api_contract_run_request_unique")]
        indexes = [models.Index(fields=["scenario", "environment_id", "status"], name="api_contract_run_env_idx")]
