"""US-AGENT-03 PBI-02：ASGI/Channels 基建契约（依赖注册、双栈路由、四路由表、参数口径）。"""
from django.conf import settings
from django.test import SimpleTestCase


class AgentAsgiConfigTest(SimpleTestCase):
    def test_channels_installed_and_daphne_kept_out_of_apps(self):
        """channels 进 INSTALLED_APPS；daphne 独立进程运行，避免接管 runserver。"""
        self.assertIn('channels', settings.INSTALLED_APPS)
        self.assertNotIn('daphne', settings.INSTALLED_APPS)
        self.assertEqual(settings.ASGI_APPLICATION, 'config.asgi.application')

    def test_channel_layer_reuses_redis_url(self):
        """channel layer 复用 US-AGENT-01 同一 Redis（拍板 #31）；单测进程强制内存 layer"""
        layer = settings.CHANNEL_LAYERS_REDIS['default']
        self.assertEqual(layer['BACKEND'], 'channels_redis.core.RedisChannelLayer')
        self.assertEqual(layer['CONFIG']['hosts'], [settings.REDIS_URL])
        self.assertEqual(
            settings.CHANNEL_LAYERS['default']['BACKEND'],
            'channels.layers.InMemoryChannelLayer',
        )

    def test_asgi_application_is_dual_stack(self):
        """ProtocolTypeRouter：http→原应用、websocket→AuthMiddlewareStack+URLRouter"""
        from config.asgi import application

        self.assertIn('http', application.application_mapping)
        self.assertIn('websocket', application.application_mapping)

    def test_websocket_routes_registered(self):
        """四路由：/ws/agent/{id}/、/ws/record/{sid}/、/ws/debug/{sid}/、/ws/agents/"""
        from apps.ui_auto.routing import websocket_urlpatterns

        routes = [pattern.pattern._route for pattern in websocket_urlpatterns]
        self.assertEqual(routes, [
            'ws/agent/<int:agent_id>/',
            'ws/record/<int:session_id>/',
            'ws/debug/<int:session_id>/',
            'ws/agents/',
        ])

    def test_heartbeat_and_session_settings(self):
        """心跳/离线/扫描/映射 TTL 参数齐备（context.md 配置要求）"""
        self.assertEqual(settings.AGENT_HEARTBEAT_INTERVAL, 30)
        self.assertEqual(settings.AGENT_OFFLINE_AFTER, 90)
        self.assertEqual(settings.AGENT_HEARTBEAT_SCAN_INTERVAL, 30)
        self.assertEqual(settings.AGENT_SESSION_MAP_TTL, 3 * 60 * 60)
