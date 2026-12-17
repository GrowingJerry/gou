"""WS 路由（US-AGENT-03）：Agent 双向通道 + 前端三路只读广播。"""
from django.urls import path

from apps.ui_auto import consumers

websocket_urlpatterns = [
    # WS-1 Agent 长连接（首条 auth 消息认证，不依赖 cookie）
    path('ws/agent/<int:agent_id>/', consumers.AgentConsumer.as_asgi()),
    # WS-2 录制步骤流 / WS-3 调试高亮（session cookie + 项目归属）
    path('ws/record/<int:session_id>/', consumers.RecordStreamConsumer.as_asgi()),
    path('ws/debug/<int:session_id>/', consumers.DebugStreamConsumer.as_asgi()),
    # WS-4 Agent 状态点（按项目分组：agents.{project_id}）
    path('ws/agents/', consumers.AgentStatusConsumer.as_asgi()),
]
