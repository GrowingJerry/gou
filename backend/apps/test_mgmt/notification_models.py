from django.conf import settings
from django.db import models

from apps.core.models import BaseModel


class NotificationPreference(BaseModel):
    class Mode(models.TextChoices):
        IMPORTANT = "important", "仅重要通知"
        ALL = "all", "全部通知"
        OFF = "off", "关闭通知"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                               related_name="notification_preference")
    mode = models.CharField(max_length=10, choices=Mode.choices, default=Mode.ALL)

    class Meta:
        db_table = "mgmt_notification_preference"


class TodoReminderDelivery(BaseModel):
    todo = models.ForeignKey("test_mgmt.TodoItem", on_delete=models.CASCADE, related_name="reminder_deliveries")
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="todo_reminders")
    due_at = models.DateTimeField()
    sent_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "mgmt_todo_reminder_delivery"
        constraints = [models.UniqueConstraint(fields=["todo", "recipient", "due_at"], name="unique_todo_due_recipient")]
