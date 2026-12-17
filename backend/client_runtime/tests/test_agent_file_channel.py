"""PR-2 Agent 文件通道：下载地址换取、流式取件、产物回传与运行时注入。

全部请求经 monkeypatch 替换 requests，不连接真实平台；文件只写 tmp_path。
"""
import asyncio
import hashlib
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_runtime import file_channel as channel_module  # noqa: E402
from agent_runtime.config import AgentConfig  # noqa: E402
from agent_runtime.file_channel import (  # noqa: E402
    AUTH_FAILED, DOWNLOAD_FAILED, FORBIDDEN, LINK_EXPIRED, SIZE_EXCEEDED,
    UPLOAD_FAILED, FileChannel, FileChannelError,
)
from agent_runtime.protocol import create_message  # noqa: E402
from agent_runtime.runtime import AgentRuntime  # noqa: E402


SERVER_URL = 'http://platform.test/base'
CLIENT_TOKEN = 'client-secret'


def _channel(**overrides):
    return FileChannel(SERVER_URL, CLIENT_TOKEN, **overrides)


def _response(status=200, payload=None, chunks=(), headers=None):
    response = MagicMock(name='response')
    response.status_code = status
    response.json.return_value = payload if payload is not None else {}
    response.headers = dict(headers or {})
    response.iter_content.return_value = iter(chunks)
    return response


def test_request_download_urls_returns_results_and_missing(monkeypatch):
    calls = []
    payload = {
        'code': 0,
        'data': {
            'results': [
                {'filename': 'a.txt', 'ok': True,
                 'url': '/api/agent/files/a.txt?sig=secret', 'expires_in': 60},
                {'filename': 'b.txt', 'ok': False, 'code': 'forbidden',
                 'message': '无权读取 b.txt'},
            ],
            'missing': ['c.txt'],
        },
    }

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return _response(payload=payload)

    monkeypatch.setattr(channel_module.requests, 'post', post)

    result = _channel().request_download_urls(['a.txt', 'b.txt', ' c.txt '])

    assert result['missing'] == ['c.txt']
    assert result['results'][0] == {
        'filename': 'a.txt', 'ok': True,
        'url': '/api/agent/files/a.txt?sig=secret', 'expires_in': 60,
        'code': None, 'message': '',
    }
    assert result['results'][1]['ok'] is False
    assert result['results'][1]['code'] == 'forbidden'
    assert calls[0][0] == f'{SERVER_URL}/api/agent/files/download-urls/'
    assert calls[0][1]['json'] == {'filenames': ['a.txt', 'b.txt', 'c.txt']}
    assert calls[0][1]['headers'] == {'Authorization': f'Bearer {CLIENT_TOKEN}'}


@pytest.mark.parametrize(('status', 'code'), [
    (401, AUTH_FAILED),
    (403, FORBIDDEN),
    (410, LINK_EXPIRED),
    (500, DOWNLOAD_FAILED),
])
def test_request_download_urls_maps_http_status(monkeypatch, status, code):
    monkeypatch.setattr(
        channel_module.requests, 'post', lambda *args, **kwargs: _response(status=status))

    with pytest.raises(FileChannelError) as info:
        _channel().request_download_urls(['a.txt'])

    assert info.value.code == code


def test_request_download_urls_without_filenames_skips_request(monkeypatch):
    monkeypatch.setattr(
        channel_module.requests, 'post',
        lambda *args, **kwargs: pytest.fail('空文件名不应发请求'))

    assert _channel().request_download_urls([]) == {'results': [], 'missing': []}


def test_fetch_file_streams_destination_and_hashes(monkeypatch, tmp_path):
    calls = []
    response = _response(chunks=[b'abc', b'def'], headers={'Content-Length': '6'})

    def get(url, **kwargs):
        calls.append((url, kwargs))
        return response

    monkeypatch.setattr(channel_module.requests, 'get', get)

    result = _channel().fetch_file(
        'report.txt', '/api/agent/files/report.txt?sig=secret', tmp_path)

    assert Path(result['path']).read_bytes() == b'abcdef'
    assert result['size'] == 6
    assert result['sha256'] == hashlib.sha256(b'abcdef').hexdigest()
    assert calls[0][0] == f'{SERVER_URL}/api/agent/files/report.txt?sig=secret'
    assert calls[0][1]['stream'] is True
    assert calls[0][1]['headers'] == {'Authorization': f'Bearer {CLIENT_TOKEN}'}
    response.close.assert_called_once_with()


def test_fetch_file_keeps_token_off_external_storage(monkeypatch, tmp_path):
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        return _response(chunks=[b'x'])

    monkeypatch.setattr(channel_module.requests, 'get', get)

    _channel().fetch_file('x.txt', 'https://storage.example.com/x.txt?sig=1', tmp_path)

    assert calls[0][0] == 'https://storage.example.com/x.txt?sig=1'
    assert calls[0][1]['headers'] == {}


def test_fetch_file_streaming_limit_removes_partial_file(monkeypatch, tmp_path):
    response = _response(chunks=[b'1234', b'5678'])
    monkeypatch.setattr(
        channel_module.requests, 'get', lambda *args, **kwargs: response)

    with pytest.raises(FileChannelError) as info:
        _channel(max_file_bytes=5).fetch_file('big.bin', '/download/big.bin', tmp_path)

    assert info.value.code == SIZE_EXCEEDED
    assert list(tmp_path.iterdir()) == []
    response.close.assert_called_once_with()


def test_fetch_file_rejects_declared_content_length_before_writing(monkeypatch, tmp_path):
    response = _response(chunks=[], headers={'Content-Length': '999'})
    monkeypatch.setattr(
        channel_module.requests, 'get', lambda *args, **kwargs: response)

    with pytest.raises(FileChannelError) as info:
        _channel(max_file_bytes=10).fetch_file('big.bin', '/download/big.bin', tmp_path)

    assert info.value.code == SIZE_EXCEEDED
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(('status', 'code'), [
    (401, AUTH_FAILED),
    (403, FORBIDDEN),
    (404, DOWNLOAD_FAILED),
    (410, LINK_EXPIRED),
])
def test_fetch_file_maps_http_status(monkeypatch, tmp_path, status, code):
    response = _response(status=status)
    monkeypatch.setattr(
        channel_module.requests, 'get', lambda *args, **kwargs: response)

    with pytest.raises(FileChannelError) as info:
        _channel().fetch_file('x.txt', '/download/x.txt', tmp_path)

    assert info.value.code == code
    assert list(tmp_path.iterdir()) == []


def test_sanitize_strips_query_fragment_userinfo_and_token():
    channel = _channel()
    text = channel._sanitize(
        'GET https://user:pass@platform.test:8000/a/b?X-Amz-Signature=abc#frag '
        f'failed for {CLIENT_TOKEN}')

    assert text == 'GET https://platform.test:8000/a/b failed for ***'
    assert channel._sanitize(f'token={CLIENT_TOKEN}') == 'token=***'


def test_upload_artifact_posts_multipart_and_returns_safe_metadata(monkeypatch, tmp_path):
    path = tmp_path / 'report.txt'
    path.write_bytes(b'data')
    calls = []
    payload = {
        'code': 0,
        'data': {
            'accepted': True, 'artifact_ref': 'downloads/5/report.txt',
            'filename': 'report.txt', 'size': 4, 'sha256': 'abc',
            'url': 'https://storage.example.com/report.txt?sig=1',
            'token': CLIENT_TOKEN,
        },
    }

    def post(url, **kwargs):
        calls.append((url, kwargs))
        assert kwargs['files']['file'][1].read() == b'data'
        return _response(payload=payload)

    monkeypatch.setattr(channel_module.requests, 'post', post)

    result = _channel().upload_artifact(
        path, session_id=5, size=4, sha256='abc')

    assert result == {
        'artifact_ref': 'downloads/5/report.txt', 'filename': 'report.txt',
        'size': 4, 'sha256': 'abc', 'skipped': False,
    }
    assert calls[0][0] == f'{SERVER_URL}/api/agent/files/artifacts/'
    assert calls[0][1]['headers'] == {'Authorization': f'Bearer {CLIENT_TOKEN}'}
    assert calls[0][1]['data'] == {
        'filename': 'report.txt', 'session_id': 5, 'size': 4, 'sha256': 'abc',
    }
    filename, _handle, content_type = calls[0][1]['files']['file']
    assert filename == 'report.txt'
    assert content_type == 'application/octet-stream'


def test_upload_artifact_skipped_sends_metadata_without_file(monkeypatch):
    calls = []
    payload = {
        'data': {
            'accepted': True, 'artifact_ref': '',
            'filename': 'big.bin', 'size': 10, 'sha256': 'abc', 'skipped': True,
        },
    }

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return _response(payload=payload)

    monkeypatch.setattr(channel_module.requests, 'post', post)

    result = _channel().upload_artifact(
        None, 'big.bin', session_id=5, size=10, sha256='abc',
        skipped=True, reason='size_exceeded')

    assert 'files' not in calls[0][1]
    assert calls[0][1]['data'] == {
        'filename': 'big.bin', 'session_id': 5, 'size': 10, 'sha256': 'abc',
        'skipped': 'true', 'reason': 'size_exceeded',
    }
    assert result['skipped'] is True
    assert not result['artifact_ref']


@pytest.mark.parametrize(('status', 'code'), [
    (401, AUTH_FAILED),
    (403, FORBIDDEN),
    (500, UPLOAD_FAILED),
])
def test_upload_artifact_maps_http_status(monkeypatch, tmp_path, status, code):
    path = tmp_path / 'report.txt'
    path.write_bytes(b'data')
    monkeypatch.setattr(
        channel_module.requests, 'post', lambda *args, **kwargs: _response(status=status))

    with pytest.raises(FileChannelError) as info:
        _channel().upload_artifact(path)

    assert info.value.code == code


class _RecordingBrowser:
    def __init__(self, on_step, on_error, on_stop_requested, file_channel=None):
        self.file_channel = file_channel
        self.active = False

    def start(self, session_id, config):
        self.active = True
        return {'ok': True}

    def stop(self, timeout=10):
        self.active = False


def test_runtime_builds_file_channel_for_normal_session_only(tmp_path):
    async def scenario():
        browsers = []
        channel_calls = []

        def browser_factory(**callbacks):
            browser = _RecordingBrowser(**callbacks)
            browsers.append(browser)
            return browser

        def file_channel_factory(server_url, client_token):
            channel_calls.append((server_url, client_token))
            return {'server_url': server_url, 'token': client_token}

        runtime = AgentRuntime(
            AgentConfig(server='http://platform.test', name='agent',
                        token_path=tmp_path / 'agent_token'),
            browser_factory=browser_factory,
            file_channel_factory=file_channel_factory,
        )
        runtime._identity = {'agent_id': 1, 'client_token': 'runtime-token'}

        await runtime.handle_message(create_message('start_session', 1, {
            'session_id': 1, 'config': {},
        }, ts=1.0))
        assert channel_calls == [('http://platform.test', 'runtime-token')]
        assert browsers[0].file_channel == {
            'server_url': 'http://platform.test', 'token': 'runtime-token',
        }
        await runtime.handle_message(create_message('stop_session', 2, {
            'session_id': 1,
        }, ts=1.0))

        await runtime.handle_message(create_message('start_session', 3, {
            'session_id': 2, 'config': {'kind': 'pick'},
        }, ts=1.0))
        assert len(channel_calls) == 1
        assert browsers[1].file_channel is None
        await runtime.handle_message(create_message('stop_session', 4, {
            'session_id': 2,
        }, ts=1.0))

    asyncio.run(scenario())
