from django.db import models

from apps.core.models import BaseModel, Project


class PerfScenario(BaseModel):
    """性能测试场景，保存压测目标和并发参数。"""

    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="perf_scenarios"
    )
    name = models.CharField(max_length=150)
    endpoint = models.URLField(max_length=500)
    engine = models.CharField(max_length=30, default="http")
    users = models.IntegerField(default=10)
    duration_seconds = models.IntegerField(default=60)
    ramp_up_seconds = models.IntegerField(default=10)
    config = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, default="ready")

    class Meta:
        db_table = "perf_scenario"
        ordering = ["-updated_at", "id"]


class PerfRun(BaseModel):
    """性能场景执行记录，保留核心指标供报告和趋势图使用。"""

    scenario = models.ForeignKey(
        PerfScenario, on_delete=models.RESTRICT, related_name="runs"
    )
    status = models.CharField(max_length=20, default="queued")
    throughput = models.FloatField(default=0)
    avg_latency = models.FloatField(default=0)
    p95_latency = models.FloatField(default=0)
    error_rate = models.FloatField(default=0)
    duration_seconds = models.IntegerField(default=0)
    metrics = models.JSONField(default=dict, blank=True)
    upstream_kind = models.CharField(max_length=8, null=True, editable=False)
    upstream_id = models.PositiveBigIntegerField(null=True, editable=False)
    reserved_calls = models.PositiveSmallIntegerField(default=0, editable=False)
    provenance = models.JSONField(null=True, editable=False)
    report = models.ForeignKey('test_mgmt.ReportArtifact', null=True, on_delete=models.SET_NULL, editable=False)

    class Meta:
        constraints = (models.UniqueConstraint(fields=['scenario', 'upstream_kind', 'upstream_id'], name='perf_link_once'),)
        indexes = (models.Index(fields=['upstream_kind', 'upstream_id'], name='perf_link_budget_idx'),)
        db_table = "perf_run"
        ordering = ["-created_at", "-id"]
