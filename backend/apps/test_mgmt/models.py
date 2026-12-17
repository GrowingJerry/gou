from django.db import models
from django.utils import timezone

from apps.core.models import BaseModel, Project
from .notification_models import NotificationPreference, TodoReminderDelivery


class DataSet(BaseModel):
    """数据工厂数据集：表格、JSON 和环境变量均以结构化 JSON 保存。"""

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="data_sets",
    )
    name = models.CharField(max_length=150)
    data_type = models.CharField(max_length=20, default="json")
    schema = models.JSONField(default=list, blank=True)
    rows = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=20, default="draft")

    class Meta:
        db_table = "mgmt_dataset"
        ordering = ["-updated_at", "id"]


class ManagedTestCase(BaseModel):
    """统一测试管理用例，可关联 UI、接口和性能执行方式。"""

    TYPE_CHOICES = [("ui", "UI"), ("api", "接口"), ("perf", "性能")]
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="managed_cases",
    )
    case_id = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=200)
    case_type = models.CharField(max_length=20, choices=TYPE_CHOICES, default="api")
    priority = models.CharField(max_length=10, default="P1")
    status = models.CharField(max_length=20, default="draft")
    owner_name = models.CharField(max_length=100, blank=True, default="")
    steps = models.JSONField(default=list, blank=True)
    expected = models.TextField(blank=True, default="")
    source_ref = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        db_table = "mgmt_test_case"
        ordering = ["-updated_at", "-id"]


class TestPlan(BaseModel):
    """测试计划，编排多类型用例并沉淀执行状态。"""

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="managed_plans",
    )
    name = models.CharField(max_length=200)
    version = models.CharField(max_length=60, default="v1.0")
    status = models.CharField(max_length=20, default="draft")
    case_ids = models.JSONField(default=list, blank=True)
    start_at = models.DateTimeField(null=True, blank=True)
    due_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "mgmt_test_plan"
        ordering = ["-updated_at", "-id"]


class TodoItem(BaseModel):
    """个人待办和审批门禁。"""

    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="quality_tasks"
    )
    owner = models.ForeignKey(
        "auth.User", on_delete=models.CASCADE, related_name="platform_todos"
    )
    title = models.CharField(max_length=200)
    todo_type = models.CharField(max_length=30, default="review")
    priority = models.CharField(max_length=10, default="normal")
    status = models.CharField(max_length=20, default="pending")
    due_at = models.DateTimeField(null=True, blank=True)
    payload = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "mgmt_todo_item"
        ordering = ["status", "due_at", "-created_at"]


class KnowledgeArticle(BaseModel):
    """知识库文章，支持标签、分类和发布状态。"""

    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="articles"
    )
    source_ref = models.CharField(max_length=180, blank=True, default="")
    title = models.CharField(max_length=200)
    category = models.CharField(max_length=80, default="测试实践")
    expert_name = models.CharField(max_length=200, blank=True, default="")
    client_name = models.CharField(max_length=200, blank=True, default="")
    summary = models.CharField(max_length=500, blank=True, default="")
    content = models.TextField(blank=True, default="")
    tags = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=20, default="draft")
    views = models.IntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project", "source_ref"],
                condition=~models.Q(source_ref=""),
                name="unique_quality_external_document",
            )
        ]
        db_table = "mgmt_knowledge_article"
        ordering = ["-updated_at", "-id"]


class DeploymentJob(BaseModel):
    """自动化部署任务及其阶段状态。"""

    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="deployment_jobs"
    )
    name = models.CharField(max_length=200)
    target = models.CharField(max_length=200)
    status = models.CharField(max_length=20, default="idle")
    last_run_at = models.DateTimeField(null=True, blank=True)
    last_message = models.TextField(blank=True, default="")
    previous_release = models.CharField(max_length=32, blank=True, default="")
    pending_change = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "mgmt_deployment_job"
        ordering = ["-updated_at", "-id"]


class ActionReceipt(BaseModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    owner = models.ForeignKey("auth.User", on_delete=models.CASCADE)
    key = models.UUIDField()
    fingerprint = models.CharField(max_length=64)
    response = models.JSONField(null=True, default=None)
    http_status = models.PositiveSmallIntegerField(null=True, default=None)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project", "owner", "key"], name="unique_quality_action_receipt"
            )
        ]


class ActivityLog(BaseModel):
    """跨子系统操作记录，统一记录用户、模块和目标。"""

    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="quality_log"
    )
    actor = models.ForeignKey(
        "auth.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="platform_activity_logs",
    )
    module = models.CharField(max_length=50)
    action = models.CharField(max_length=50)
    target = models.CharField(max_length=200, blank=True, default="")
    result = models.CharField(max_length=20, default="success")
    detail = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "mgmt_activity_log"
        ordering = ["-created_at", "-id"]


class ReportArtifact(BaseModel):
    """跨执行引擎的测试报告索引。"""

    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="quality_reports"
    )
    name = models.CharField(max_length=200)
    report_type = models.CharField(max_length=30, default="综合报告")
    source = models.CharField(max_length=30, default="api")
    status = models.CharField(max_length=20, default="ready")
    total = models.IntegerField(default=0)
    passed = models.IntegerField(default=0)
    failed = models.IntegerField(default=0)
    duration_ms = models.IntegerField(default=0)
    summary = models.JSONField(default=dict, blank=True)
    reported_at = models.DateTimeField(default=timezone.now, db_index=True)
    # 外部执行记录标识（如 ui_auto.TestReport.pk），用于把各执行引擎的报告幂等归档到统一索引。
    external_id = models.CharField(max_length=128, blank=True, default="", db_index=True)

    class Meta:
        db_table = "mgmt_report_artifact"
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "source", "external_id"],
                condition=~models.Q(external_id=""),
                name="uniq_report_artifact_external",
            )
        ]


WORK_STAGES = {
    "project": "项目级工作（不关联阶段）",
    "configuration": "配置项测试",
    "system": "系统测试",
    "third_party": "第三方测试",
    "delivery": "出所测试",
    "acceptance": "验收测试",
    "range": "靶场测试",
}


class WorkLog(BaseModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="work_logs")
    task = models.ForeignKey(TodoItem, on_delete=models.SET_NULL, null=True, blank=True)
    request_key = models.UUIDField()
    pm_task_id = models.CharField(max_length=128, blank=True, default='')
    pm_task_title = models.CharField(max_length=255, blank=True, default='')
    request_fingerprint = models.CharField(max_length=64)
    work_date = models.DateField()
    stage = models.CharField(max_length=20, choices=list(WORK_STAGES.items()))
    hours = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True)
    content = models.TextField()
    outcome = models.TextField()
    original = models.TextField(blank=True)
    version = models.PositiveIntegerField(default=1)
    corrections = models.JSONField(default=list, blank=True)
    void_reason = models.CharField(max_length=500, blank=True)
    voided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-work_date", "-id"]
        indexes = [models.Index(fields=["project", "work_date"], name="mgmt_worklog_project_date")]
        constraints = [
            models.UniqueConstraint(fields=["project", "created_by", "request_key"], name="mgmt_worklog_submit_once"),
            models.CheckConstraint(condition=models.Q(hours__gte=0, hours__lte=24) | models.Q(hours__isnull=True),
                                   name="mgmt_worklog_valid_hours"),
        ]


class PmState(models.Model):
    """One atomic PM workflow per shared core project; untouched projects have no row."""

    project = models.OneToOneField(Project, primary_key=True, on_delete=models.CASCADE, related_name='pm_state')
    code = models.CharField(max_length=64, unique=True)
    revision = models.PositiveBigIntegerField()
    state = models.JSONField()


class PmCommand(models.Model):
    request_id = models.UUIDField(unique=True)
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    actor = models.ForeignKey('auth.User', on_delete=models.CASCADE)
    fingerprint = models.CharField(max_length=64)
    audit = models.JSONField()


class PmEvidence(models.Model):
    """Bounded attachment, committed or rolled back along with its source command."""

    id = models.UUIDField(primary_key=True)
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    name = models.CharField(max_length=255)
    content = models.BinaryField()


from . import delivery_models, expert_models, factory_models  # noqa: E402,F401
