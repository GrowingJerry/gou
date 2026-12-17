"""AI 能力网关 - 路由（挂 /api/v1/core/ai/ 前缀）。"""
from django.urls import path

from . import views

urlpatterns = [
    path('providers/', views.provider_list, name='ai-provider-list'),
    path('provider/', views.provider_switch, name='ai-provider-switch'),
    path('tasks/', views.task_submit, name='ai-task-submit'),
    path('tasks/by-session/', views.task_by_session, name='ai-task-by-session'),
    path('tasks/<int:task_id>/', views.task_detail, name='ai-task-detail'),
]
