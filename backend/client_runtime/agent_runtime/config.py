import platform
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version as package_version
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


AGENT_VERSION = '1.0.0'
DEFAULT_TOKEN_PATH = Path.home() / '.uitest' / 'agent_token'


def normalize_server_url(server_url):
    server_url = str(server_url).strip().rstrip('/')
    parsed = urlsplit(server_url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError('server 必须是有效的 http/https 地址')
    if parsed.query or parsed.fragment:
        raise ValueError('server 不应包含 query 或 fragment')
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip('/'), '', ''))


def _playwright_version():
    try:
        return package_version('playwright')
    except PackageNotFoundError:
        return 'unknown'


@dataclass
class AgentConfig:
    server: str
    name: str
    version: str = AGENT_VERSION
    token_path: Path = DEFAULT_TOKEN_PATH
    bind_code: str = None
    heartbeat_interval: float = 30.0
    reconnect_initial: float = 1.0
    reconnect_max: float = 60.0
    outbound_buffer_size: int = 1000
    request_timeout: float = 10.0
    action_timeout: float = 15.0
    stop_timeout: float = 10.0

    def __post_init__(self):
        self.server = normalize_server_url(self.server)
        self.name = str(self.name).strip()
        if not self.name:
            raise ValueError('name 不能为空')
        self.token_path = Path(self.token_path)
        self.bind_code = str(self.bind_code).strip() if self.bind_code else None
        if self.heartbeat_interval <= 0:
            raise ValueError('heartbeat_interval 必须大于 0')
        if self.reconnect_initial <= 0 or self.reconnect_max < self.reconnect_initial:
            raise ValueError('重连退避配置无效')
        if self.outbound_buffer_size <= 0:
            raise ValueError('outbound_buffer_size 必须大于 0')

    @property
    def server_url(self):
        return self.server

    def websocket_url(self, agent_id):
        parsed = urlsplit(self.server)
        scheme = 'wss' if parsed.scheme == 'https' else 'ws'
        path = f'{parsed.path.rstrip("/")}/ws/agent/{int(agent_id)}/'
        return urlunsplit((scheme, parsed.netloc, path, '', ''))

    def registration_payload(self):
        payload = {
            'name': self.name,
            'version': self.version,
            'os': platform.platform(),
            'browser': {
                'name': 'chromium',
                'engine': 'playwright',
                'playwright_version': _playwright_version(),
            },
        }
        if self.bind_code:
            payload['bind_code'] = self.bind_code
        return payload
