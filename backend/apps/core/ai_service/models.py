"""AI 能力网关 - 数据模型。

红线 R1：AI 网关归属 core（认证/权限只在 core 定义，本 app 只消费）。
红线 R2：AIGenerationTask.project FK→core_project。
密钥只存环境变量，不落任何表。
"""
from django.contrib.auth.models import User
from django.db import models


class AIProviderConfig(models.Model):
    """AI Provider 运行时配置（单行表 singleton；密钥只存环境变量，不落表）。

    常用配置示例：
    - 本地 Ollama（千问 3.8-28b）:
        current_provider='ollama', model='qwen3:28b', base_url='http://127.0.0.1:11434'
    - DeepSeek:
        current_provider='openai_compat', model='deepseek-chat', base_url='https://api.deepseek.com'
    - Kimi:
        current_provider='openai_compat', model='kimi-k2.6', base_url='https://api.moonshot.ai/v1'
    - 智谱 GLM:
        current_provider='openai_compat', model='glm-5.3', base_url='https://open.bigmodel.cn/api/paas/v4'
    - 通义千问:
        current_provider='openai_compat', model='qwen3.8-max',
        base_url='https://dashscope.aliyuncs.com/compatible-mode/v1'
    """

    current_provider = models.CharField(
        max_length=50, default='ollama',
        help_text='当前生效的 Provider 名称（ollama / openai_compat）')
    model = models.CharField(
        max_length=100, blank=True,
        help_text='模型名，如 qwen3:28b / deepseek-chat / kimi-k2.6')
    base_url = models.CharField(
        max_length=500, blank=True,
        help_text='服务端点（Ollama 本地地址 或 各在线厂商的 base_url）')
    extra = models.JSONField(
        default=dict, blank=True,
        help_text='扩展参数（如 temperature、max_tokens）')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'ai_providerconfig'
        verbose_name = 'AI Provider 配置'

    def __str__(self):
        return f'{self.current_provider} ({self.model})'

    @classmethod
    def get_solo(cls):
        """获取单行配置（不存在则创建默认）。"""
        obj = cls.objects.first()
        if not obj:
            obj = cls.objects.create()
        return obj

    def save(self, *args, **kwargs):
        """强制单行：pk 固定为 1（配合 get_solo 的首行语义）。"""
        self.pk = 1
        super().save(*args, **kwargs)


class AIGenerationTask(models.Model):
    """AI 脚本生成任务（异步；状态机复用 queued/running/success/failed/timeout）。"""

    STATUS_CHOICES = [
        ('queued', '排队中'),
        ('running', '执行中'),
        ('success', '成功'),
        ('failed', '失败'),
        ('timeout', '超时'),
    ]

    TASK_TYPE_CHOICES = [
        ('record_to_script', '录制步骤 → 脚本'),
        ('intent_to_steps', '意图 → 步骤'),
    ]

    project = models.ForeignKey(
        'core.Project', on_delete=models.CASCADE,
        related_name='ai_generation_tasks',
        help_text='所属项目（红线 R2）')
    user = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ai_generation_tasks',
        help_text='发起用户')
    task_type = models.CharField(
        max_length=50, choices=TASK_TYPE_CHOICES, default='record_to_script')
    provider = models.CharField(
        max_length=50,
        help_text='提交时的 Provider 名（快照）')
    model_name = models.CharField(
        max_length=100, blank=True,
        help_text='提交时的模型名（快照）')
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default='queued', db_index=True)
    input_payload = models.JSONField(
        default=dict, blank=True,
        help_text='输入：录制步骤 JSON + 元素库样例')
    output_script = models.TextField(
        blank=True,
        help_text='生成的脚本内容（成功后写入）')
    output_json = models.JSONField(
        default=dict, blank=True,
        help_text='意图→步骤草稿（US-AI-01）：{steps, confidence, notes, warnings}')
    error = models.TextField(
        blank=True,
        help_text='失败原因')
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'ai_generationtask'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['project', 'status']),
            models.Index(fields=['status', 'created_at']),
        ]

    def __str__(self):
        return f'Task#{self.id} {self.task_type} [{self.status}]'
