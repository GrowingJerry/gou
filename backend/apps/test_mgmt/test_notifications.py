from datetime import timedelta
from io import StringIO

from django.contrib.auth.models import User
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.core.models import Project
from apps.test_mgmt.models import NotificationPreference, TodoItem, TodoReminderDelivery


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", PLATFORM_BASE_URL="https://platform.example.test")
class NotificationTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("notify-owner", email="owner@example.test")
        self.user = User.objects.create_user("notify-user", email="member@example.test")
        self.other = User.objects.create_user("notify-other", email="other@example.test")
        self.project = Project.objects.create(name="通知测试", owner=self.owner)
        self.project.members.add(self.user)
        self.todo = TodoItem.objects.create(project=self.project, owner=self.user,
                                           title="secret-title", payload={"secret": "secret-payload"},
                                           due_at=timezone.now() - timedelta(minutes=1))

    def command(self, **options):
        output = StringIO()
        call_command("send_due_todo_reminders", stdout=output, **options)
        return output.getvalue()

    def test_self_preferences_api_default_validation_and_isolation(self):
        url = "/api/v1/mgmt/notification-preferences/"
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(url).json()["data"], {"mode": "all"})
        self.assertEqual(NotificationPreference.objects.count(), 0)
        for mode in ("off", "important", "all"):
            response = self.client.patch(url, {"mode": mode}, content_type="application/json")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.client.get(url).json()["data"]["mode"], mode)
        for data in ({"mode": "bad"}, {"mode": []}, {"mode": "off", "user_id": self.other.pk}, {}):
            self.assertEqual(self.client.patch(url, data, content_type="application/json").status_code, 400)
        self.assertFalse(NotificationPreference.objects.filter(user=self.other).exists())
        self.assertEqual(self.client.post(url, {}).status_code, 405)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).json()["data"]["mode"], "all")

    def test_due_todo_is_in_app_only_even_with_all_mail_preference(self):
        NotificationPreference.objects.create(user=self.user, mode="all")
        self.assertIn("sent=0", self.command())
        self.assertIn("eligible=0", self.command(dry_run=True))
        self.assertFalse(mail.outbox)
        self.assertFalse(TodoReminderDelivery.objects.exists())
        self.assertTrue(TodoItem.objects.filter(pk=self.todo.pk).exists())
