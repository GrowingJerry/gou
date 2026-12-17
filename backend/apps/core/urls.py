from django.urls import path

from apps.core import views
from apps.core.audit_views import platform_audit_events
from apps.core.token_views import project_tokens
from apps.core.account_views import (
    change_password_view,
    reset_password_view,
    toggle_active_view,
    users_view,
)

urlpatterns = [
    path('projects/<int:pk>/tokens/', project_tokens, name='project-tokens'),
    path('audit-events/', platform_audit_events, name='platform-audit-events'),
    path('csrf/', views.csrf_view, name='csrf'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('me/', views.me_view, name='me'),
    path('users/', users_view, name='platform-users'),
    path('users/<int:pk>/', users_view, name='platform-user'),
    path('users/<int:pk>/reset-password/', reset_password_view, name='platform-user-reset-password'),
    path('users/<int:pk>/toggle-active/', toggle_active_view, name='platform-user-toggle-active'),
    path('change-password/', change_password_view, name='platform-change-password'),
    path('register/', views.register_view, name='register'),
]
