from django.contrib.auth import get_user_model

from apps.core.models import PlatformAccount


def create_supervisor(username, password=None):
    user = get_user_model().objects.create_user(username=username, password=password)
    PlatformAccount.objects.create(user=user, role=PlatformAccount.Role.SUPERVISOR)
    return user
