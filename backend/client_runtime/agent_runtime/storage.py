import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .config import DEFAULT_TOKEN_PATH, normalize_server_url


logger = logging.getLogger(__name__)


class TokenStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else DEFAULT_TOKEN_PATH

    def load(self, server_url=None):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError, ValueError):
            logger.warning('读取本地 Agent 凭证失败，将重新注册')
            return None
        if not self._valid(data):
            logger.warning('本地 Agent 凭证格式无效，将重新注册')
            return None
        if server_url is not None:
            try:
                expected = normalize_server_url(server_url)
                actual = normalize_server_url(data['server_url'])
            except ValueError:
                return None
            if actual != expected:
                return None
        return data

    def save(self, identity, server_url=None):
        data = dict(identity)
        if server_url is not None:
            data['server_url'] = normalize_server_url(server_url)
        if not self._valid(data):
            raise ValueError('Agent 凭证缺少 agent_id/client_token/server_url')
        data['server_url'] = normalize_server_url(data['server_url'])
        data.setdefault('registered_at', datetime.now(timezone.utc).isoformat())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f'.{self.path.name}.', dir=self.path.parent)
        try:
            try:
                os.chmod(temp_name, 0o600)
            except OSError:
                pass
            with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
                json.dump(data, stream, ensure_ascii=False, separators=(',', ':'))
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
        return data

    def clear(self):
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning('清理本地 Agent 凭证失败')

    @staticmethod
    def _valid(data):
        return (
            isinstance(data, dict)
            and isinstance(data.get('agent_id'), int)
            and not isinstance(data.get('agent_id'), bool)
            and isinstance(data.get('client_token'), str)
            and bool(data.get('client_token'))
            and isinstance(data.get('server_url'), str)
            and bool(data.get('server_url'))
        )
