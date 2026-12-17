import asyncio

import pytest
import websockets

from agent_runtime.protocol import create_message, decode_message, encode_message
from agent_runtime.registration import BindingRequired
from agent_runtime.runtime import AgentRuntime

from .test_agent_runtime import FakeBrowser, make_config, save_identity


def test_server_close_4401_after_auth_requires_rebinding(tmp_path):
    async def scenario():
        tokens = []

        async def handler(ws):
            auth_message = decode_message(await ws.recv())
            tokens.append(auth_message['payload']['token'])
            await ws.send(encode_message(create_message('auth_ok', 1)))
            await ws.close(code=4401, reason='token expired')

        def register(config):
            raise AssertionError('凭证失效后不应匿名自动重新注册')

        async with websockets.serve(handler, '127.0.0.1', 0) as server:
            port = server.sockets[0].getsockname()[1]
            config = make_config(
                tmp_path,
                server=f'http://127.0.0.1:{port}',
                request_timeout=2,
            )
            runtime = AgentRuntime(
                config,
                ws_factory=lambda url: websockets.connect(url, proxy=None),
                register_client=register,
            )
            save_identity(runtime, agent_id=7, token='stale-token')

            with pytest.raises(BindingRequired, match='请到平台重新生成绑定命令'):
                await asyncio.wait_for(runtime.run(), 5)

        assert tokens == ['stale-token']
        assert runtime.token_store.load(config.server_url) is None

    asyncio.run(scenario())


def test_default_ws_factory_ignores_proxy_env_over_real_websocket(
        tmp_path, monkeypatch):
    async def scenario():
        authenticated = asyncio.Event()

        async def handler(ws):
            decode_message(await ws.recv())
            await ws.send(encode_message(create_message('auth_ok', 1)))
            authenticated.set()
            await ws.wait_closed()

        # 代理指向不可用端口：proxy=True 的默认连接会失败，proxy=None 才能回环直连
        for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY',
                     'http_proxy', 'https_proxy', 'all_proxy'):
            monkeypatch.setenv(name, 'http://127.0.0.1:9')
        for name in ('NO_PROXY', 'no_proxy'):
            monkeypatch.delenv(name, raising=False)

        async with websockets.serve(handler, '127.0.0.1', 0) as server:
            port = server.sockets[0].getsockname()[1]
            url = f'ws://127.0.0.1:{port}/ws/agent/7/'
            with pytest.raises((
                    OSError, asyncio.TimeoutError,
                    websockets.exceptions.WebSocketException)):
                async with websockets.connect(url):
                    pass

            runtime = AgentRuntime(
                make_config(tmp_path, server=f'http://127.0.0.1:{port}', request_timeout=2),
            )
            save_identity(runtime, agent_id=7, token='loopback-token')
            task = asyncio.create_task(runtime.run())
            try:
                await asyncio.wait_for(authenticated.wait(), 5)
            finally:
                runtime.stop()
                await asyncio.wait_for(task, 5)

    asyncio.run(scenario())


def test_real_websocket_auth_start_and_stop_roundtrip(tmp_path):
    async def scenario():
        browsers = []
        observed = {}
        errors = []
        finished = asyncio.Event()

        def browser_factory(**callbacks):
            browser = FakeBrowser(**callbacks)
            browsers.append(browser)
            return browser

        async def handler(ws):
            try:
                observed['path'] = ws.request.path
                observed['auth'] = decode_message(await ws.recv())
                await ws.send(encode_message(create_message('auth_ok', 1)))
                # 连上即播报空现场（D2：服务端据此对账旧会话），随后才收 start_session
                observed['idle'] = decode_message(await ws.recv())
                await ws.send(encode_message(create_message('start_session', 101, {
                    'session_id': 71, 'config': {'host': 'https://example.test'},
                })))
                observed['ready'] = decode_message(await ws.recv())
                await ws.send(encode_message(create_message('stop_session', 102, {
                    'session_id': 71,
                })))
                observed['closed'] = decode_message(await ws.recv())
            except Exception as exc:
                errors.append(exc)
            finally:
                finished.set()

        async with websockets.serve(handler, '127.0.0.1', 0) as server:
            port = server.sockets[0].getsockname()[1]
            runtime = AgentRuntime(
                make_config(
                    tmp_path,
                    server=f'http://127.0.0.1:{port}',
                    request_timeout=2,
                ),
                ws_factory=lambda url: websockets.connect(url, proxy=None),
                browser_factory=browser_factory,
            )
            save_identity(runtime, agent_id=7, token='integration-token')
            task = asyncio.create_task(runtime.run())
            try:
                await asyncio.wait_for(finished.wait(), 5)
            finally:
                runtime.stop()
                await asyncio.wait_for(task, 5)

        assert not errors, errors
        assert observed['path'] == '/ws/agent/7/'
        assert 'integration-token' not in observed['path']
        assert observed['auth']['type'] == 'auth'
        assert observed['auth']['payload'] == {
            'agent_id': 7, 'token': 'integration-token',
        }
        assert observed['idle']['type'] == 'session_state'
        assert observed['idle']['payload'] == {'session_id': None, 'active': False}
        assert observed['ready']['type'] == 'session_ready'
        assert observed['ready']['payload']['ok'] is True
        assert observed['ready']['payload']['request_seq'] == 101
        assert observed['closed']['type'] == 'session_closed'
        assert observed['closed']['payload']['request_seq'] == 102
        assert browsers[0].start_calls == [(71, {'host': 'https://example.test'})]
        assert browsers[0].stop_calls == [10.0]

    asyncio.run(scenario())
