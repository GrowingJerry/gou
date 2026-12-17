"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import include, path, re_path

from apps.core.health_views import config_health
from apps.core.views import PingView, portal_nodes_view
from config.spa import spa_view

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/v1/core/ping/', PingView.as_view()),  # 健康检查（需登录）
    path('api/v1/core/health/config/', config_health),  # 接入配置自检（主管）
    path('api/v1/portal/nodes/', portal_nodes_view),  # 门户节点（公开）
    path('api/v1/auth/', include('apps.core.urls')),
    path('api/v1/core/ai/', include('apps.core.ai_service.urls')),
    path('api/v1/ui/', include('apps.ui_auto.urls')),
    # Agent 通道（US-AGENT-03）：独立前缀，供桌面 Agent 无登录态回连
    path('api/agent/', include('apps.ui_auto.agent_urls')),
    path('api/v1/api-test/', include('apps.api_test.urls')),
    path('api/v1/perf/', include('apps.perf_test.urls')),
    path('api/v1/mgmt/', include('apps.test_mgmt.urls')),
    # SPA 托管 catch-all（放最后；白名单放行 api/admin/static，防吞 API）
    re_path(r'^(?!api/|admin/|static/)(?P<path>.*)$', spa_view, name='spa'),
]
