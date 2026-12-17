"""Agent 端点路由（US-AGENT-03）：挂载于 /api/agent/，与 ui 子系统路由物理分离。"""
from django.urls import path

from apps.ui_auto import agent_api, agent_file_api

urlpatterns = [
    # API-1 生成绑定码（内部）
    path('bind-code/', agent_api.agent_bind_code, name='agent-bind-code'),
    # API-2 注册（外部：绑定码）
    path('register/', agent_api.agent_register, name='agent-register'),
    # API-3 心跳兜底（外部：Agent 令牌）
    path('heartbeat/', agent_api.agent_heartbeat, name='agent-heartbeat'),
    # API-4 列表（内部，按项目过滤）
    path('', agent_api.agent_list, name='agent-list'),
    # API-5 详情 / API-6 吊销 / API-7 发起会话
    path('<int:agent_id>/', agent_api.agent_detail, name='agent-detail'),
    path('<int:agent_id>/revoke/', agent_api.agent_revoke, name='agent-revoke'),
    path('<int:agent_id>/session/', agent_api.agent_session, name='agent-session'),
    # Agent 文件通道（#96 PR-1）：一次性 URL / 取件 / 产物回传
    path('files/download-urls/', agent_file_api.agent_download_urls,
         name='agent-file-download-urls'),
    path('files/dl/', agent_file_api.agent_download_file, name='agent-file-download'),
    path('files/artifacts/', agent_file_api.agent_artifact_upload,
         name='agent-file-artifact-upload'),
    # WP4 前置链元素通道（Agent 令牌）：元素回源 + 自愈回写
    path('elements/<int:element_id>/', agent_api.agent_element_detail,
         name='agent-element-detail'),
    path('elements/<int:element_id>/self-heal/', agent_api.agent_element_self_heal,
         name='agent-element-self-heal'),
]
