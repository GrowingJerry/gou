import json
import os
import stat
from importlib.metadata import version as package_version
from types import SimpleNamespace

import pytest
import requests

from agent_runtime.config import AgentConfig
from agent_runtime.protocol import MessageFactory, ProtocolError, decode_message, encode_message
from agent_runtime.registration import (
    AuthenticationError, BindingRequired, RegistrationError, RegistrationRejected,
    register_client,
)
from agent_runtime.storage import TokenStore


def test_protocol_message_factory_assigns_seq_and_timestamp():
    clock_values = iter((100.0, 101.0))
    factory = MessageFactory(clock=lambda: next(clock_values))

    first = factory.create('heartbeat', {'busy': False})
    second = factory.create('session_step', {'session_id': 7})

    assert first == {
        'type': 'heartbeat', 'seq': 1, 'ts': 100.0,
        'payload': {'busy': False},
    }
    assert second['seq'] == 2
    assert second['ts'] == 101.0
    assert decode_message(encode_message(second)) == second


def test_protocol_rejects_invalid_envelope():
    with pytest.raises(ProtocolError):
        decode_message('{"type":"heartbeat","seq":1,"ts":1}')
    with pytest.raises(ProtocolError):
        encode_message({'type': 'heartbeat', 'seq': True, 'ts': 1, 'payload': {}})


def test_token_store_atomic_save_reuse_and_server_mismatch(tmp_path):
    path = tmp_path / '.uitest' / 'agent_token'
    store = TokenStore(path)
    identity = {
        'agent_id': 12,
        'client_token': 'secret-token',
        'server_url': 'http://127.0.0.1:8000/',
    }

    saved = store.save(identity)

    assert saved['server_url'] == 'http://127.0.0.1:8000'
    assert saved['registered_at']
    assert store.load('http://127.0.0.1:8000') == saved
    assert store.load('http://other.example:8000') is None
    assert json.loads(path.read_text(encoding='utf-8'))['client_token'] == 'secret-token'
    assert list(path.parent.iterdir()) == [path]
    if os.name == 'posix':
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_token_store_invalid_file_and_clear(tmp_path):
    path = tmp_path / 'agent_token'
    path.write_text('not-json', encoding='utf-8')
    store = TokenStore(path)

    assert store.load() is None
    store.clear()
    assert not path.exists()
    store.clear()


def test_register_client_posts_metadata_and_unwraps_response(tmp_path):
    config = AgentConfig(
        server='http://platform.test/', name='local-agent', token_path=tmp_path / 'token')
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                'code': 0,
                'data': {'agent_id': 9, 'client_token': 'new-token'},
            },
        )

    identity = register_client(config, http_post=post)

    assert identity == {'agent_id': 9, 'client_token': 'new-token'}
    assert calls[0][0] == 'http://platform.test/api/agent/register/'
    assert calls[0][1]['json']['name'] == 'local-agent'
    assert calls[0][1]['json']['version']
    assert calls[0][1]['json']['os']
    assert calls[0][1]['json']['browser']['name'] == 'chromium'
    assert calls[0][1]['json']['browser']['playwright_version'] == package_version('playwright')
    assert 'new-token' not in calls[0][0]


def test_register_client_raises_on_401(tmp_path):
    config = AgentConfig(
        server='http://platform.test', name='local-agent', token_path=tmp_path / 'token')
    response = SimpleNamespace(status_code=401, json=lambda: {})

    with pytest.raises(AuthenticationError):
        register_client(config, http_post=lambda *args, **kwargs: response)


def test_registration_payload_includes_bind_code_only_when_configured(tmp_path):
    plain = AgentConfig(
        server='http://platform.test', name='local-agent', token_path=tmp_path / 'token')
    bound = AgentConfig(
        server='http://platform.test', name='local-agent',
        token_path=tmp_path / 'token', bind_code=' bind-code ')

    assert 'bind_code' not in plain.registration_payload()
    assert bound.bind_code == 'bind-code'
    assert bound.registration_payload()['bind_code'] == 'bind-code'


def test_register_client_posts_bind_code_when_configured(tmp_path):
    config = AgentConfig(
        server='http://platform.test', name='local-agent',
        token_path=tmp_path / 'token', bind_code='bind-code')
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return SimpleNamespace(
            status_code=201,
            json=lambda: {'code': 0, 'data': {'agent_id': 3, 'client_token': 'token'}},
        )

    register_client(config, http_post=post)

    assert calls[0][1]['json']['bind_code'] == 'bind-code'


def test_register_client_403_requires_rebinding_with_server_message(tmp_path):
    config = AgentConfig(
        server='http://platform.test', name='local-agent', token_path=tmp_path / 'token')
    response = SimpleNamespace(
        status_code=403,
        json=lambda: {'code': 403, 'message': '绑定码无效，请到平台重新获取'},
    )

    with pytest.raises(BindingRequired) as exc:
        register_client(config, http_post=lambda *args, **kwargs: response)

    assert '绑定码无效' in str(exc.value)
    assert exc.value.retryable is False


def test_register_client_409_name_conflict_is_rejected_with_message(tmp_path):
    config = AgentConfig(
        server='http://platform.test', name='local-agent', token_path=tmp_path / 'token')
    response = SimpleNamespace(
        status_code=409,
        json=lambda: {'code': 409, 'message': '同项目下 Agent 名称已存在，请改名后重试'},
    )

    with pytest.raises(RegistrationRejected) as exc:
        register_client(config, http_post=lambda *args, **kwargs: response)

    assert '名称已存在' in str(exc.value)
    assert exc.value.retryable is False


@pytest.mark.parametrize('status_code', [500, 503])
def test_register_client_5xx_stays_retryable(tmp_path, status_code):
    config = AgentConfig(
        server='http://platform.test', name='local-agent', token_path=tmp_path / 'token')
    response = SimpleNamespace(status_code=status_code, json=lambda: {})

    with pytest.raises(RegistrationError) as exc:
        register_client(config, http_post=lambda *args, **kwargs: response)

    assert exc.value.retryable is True
    assert not isinstance(exc.value, (BindingRequired, RegistrationRejected))


def test_register_client_network_error_stays_retryable(tmp_path):
    config = AgentConfig(
        server='http://platform.test', name='local-agent', token_path=tmp_path / 'token')

    def post(*args, **kwargs):
        raise requests.ConnectionError('offline')

    with pytest.raises(RegistrationError) as exc:
        register_client(config, http_post=post)

    assert exc.value.retryable is True
