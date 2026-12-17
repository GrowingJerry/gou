from datetime import timedelta

from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone


class BaseModel(models.Model):
    """公共字段抽象基类：created_at / updated_at / created_by。"""

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+'
    )

    class Meta:
        abstract = True


class Project(BaseModel):
    """全局共享项目（红线 R2：全平台唯一项目实体，各子系统共用）。"""

    name = models.CharField(max_length=200)
    environments = models.JSONField(default=list)  # 被测环境地址数组
    # #114：环境键值配置（{环境地址: {键: 值}}），编排按本次 run 的 host 取对应组，
    # 经 pre_context.json 下发客户端渲染 {{env.键}}；仅保留 environments 内的地址
    env_vars = models.JSONField(default=dict, blank=True,
                                help_text='环境键值配置：{环境地址: {变量名: 值}}')
    # HTTPS 证书放行（US-ENV-01 项目级默认）：自签证书内网环境开启后，该项目下
    # 录制/执行双侧 new_context(ignore_https_errors=True)（默认关=不影响公网环境）
    ignore_https_errors = models.BooleanField(default=False)
    owner = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name='owned_projects'
    )
    members = models.ManyToManyField(User, blank=True, related_name='member_projects')

    class Meta:
        db_table = 'core_project'
        unique_together = [['owner', 'name']]

    def __str__(self):
        return self.name

    def delete(self, using=None, keep_parents=False):
        from django.apps import apps
        from django.db import transaction

        db = using or self._state.db
        with transaction.atomic(using=db):
            apps.get_model('ui_auto', 'Element').objects.using(db).filter(
                project=self).update(merged_into=None)
            return super().delete(using=using, keep_parents=keep_parents)


def default_token_expired_at():
    """Token 默认有效期：90 天后。"""
    return timezone.now() + timedelta(days=90)


class ApiToken(BaseModel):
    """客户端回连令牌：库中只存 SHA-256 哈希，明文仅签发时展示一次。"""

    SUBSYSTEM_CHOICES = [
        ('ui', 'UI'),
        ('api', 'API'),
        ('perf', 'Perf'),
    ]

    token_hash = models.CharField(max_length=64, unique=True)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='tokens')
    subsystem = models.CharField(max_length=20, choices=SUBSYSTEM_CHOICES, default='ui')
    is_active = models.BooleanField(default=True)
    expired_at = models.DateTimeField(default=default_token_expired_at)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    # #53：执行临时 Token 绑定的 run（空 = 长期 Token）；run 进终态即按此绑定即时吊销
    run_id = models.IntegerField(null=True, blank=True, db_index=True)

    class Meta:
        db_table = 'core_apitoken'
        indexes = [models.Index(fields=['project', 'is_active'])]


class Permission(BaseModel):
    """历史兼容模型，暂不参与平台业务鉴权。"""

    codename = models.CharField(max_length=100, unique=True)
    users = models.ManyToManyField(User, related_name='custom_permissions')
    project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.CASCADE, related_name='permissions'
    )

    class Meta:
        db_table = 'core_permission'

    def __str__(self):
        return self.codename


class NavLink(BaseModel):
    """侧边栏导航外链。"""

    name = models.CharField(max_length=100)
    url = models.CharField(max_length=500)
    sort_order = models.IntegerField(default=0)

    class Meta:
        db_table = 'core_navlink'

    def __str__(self):
        return self.name


class AccountAudit(models.Model):
    """账号生命周期审计：创建、删除、角色、停用、密码重置等。

    账号操作是平台级行为，不属于某个项目，因此不复用 test_mgmt.ActivityLog。
    """

    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    target = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    action = models.CharField(max_length=50)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'core_account_audit'
        ordering = ['-created_at', '-id']


class PlatformAuditEvent(models.Model):
    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    action = models.CharField(max_length=50)
    object_type = models.CharField(max_length=50)
    object_id = models.CharField(max_length=100, blank=True)
    result = models.CharField(max_length=20)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=256, blank=True)
    trace_id = models.CharField(max_length=32, db_index=True)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'core_platform_audit_event'
        ordering = ['-created_at', '-id']
        indexes = [models.Index(fields=['project', '-created_at'], name='core_audit_project_time')]


class PlatformAccount(models.Model):
    class Role(models.TextChoices):
        SUPERVISOR = 'supervisor', '测试主管'
        TESTER = 'tester', '测试人员'

    user = models.OneToOneField(User, on_delete=models.PROTECT, related_name='platform_account')
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.TESTER)
    is_fixed_admin = models.BooleanField(default=False)
    local_demo_only = models.BooleanField(default=False)
    must_change_password = models.BooleanField(default=False)
    session_version = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = (
            models.UniqueConstraint(fields=['is_fixed_admin'], condition=models.Q(is_fixed_admin=True),
                                    name='core_one_fixed_admin'),
            models.CheckConstraint(condition=(models.Q(role__in=['tester', 'supervisor'], is_fixed_admin=False,
                                                      local_demo_only=False) |
                                              models.Q(role='supervisor', is_fixed_admin=True)),
                                   name='core_valid_account_role'),
        )
