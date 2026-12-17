"""WP4：Agent 元素通道（Agent Token）契约测试。

前置链里绑定元素库的步骤必须按 ``element_id`` 回源（停用阻断、自愈回写），而 Agent
侧只有 Agent Token 可用。本模块只验证通道自身的鉴权载体、错误收敛与项目边界口径；
自愈回写的字段语义由服务端 ``/api/agent/elements/<id>/self-heal/``（复用 client 实现）
的接口测试覆盖。
"""
from unittest.mock import MagicMock

import pytest

from agent_runtime.element_channel import AgentElementChannel, ElementChannelError

ELEMENT = {
    'id': 9, 'name': '登录按钮', 'page': '登录页',
    'method': 'css selector', 'value': '#login', 'elem_index': 0,
    'tag_html': '<button id="login">', 'locators': [],
    'locator_stats': {}, 'frame_chain': [], 'disabled': False,
}


def response(status=200, data=None, message=''):
    resp = MagicMock(name=f'response-{status}')
    resp.status_code = status
    resp.ok = status < 400
    resp.json.return_value = {'code': status, 'message': message, 'data': data or {}}
    resp.text = 'body'
    return resp


def channel(**kwargs):
    return AgentElementChannel('http://platform.test/', 'agent-token-1', **kwargs)


def test_get_element_uses_agent_token_and_project_paths(monkeypatch):
    get = MagicMock(return_value=response(data=ELEMENT))
    monkeypatch.setattr('agent_runtime.element_channel.requests.get', get)

    result = channel().get_element(9)

    assert result['method'] == 'css selector'
    assert result['value'] == '#login'
    url = get.call_args.args[0]
    assert url == 'http://platform.test/api/agent/elements/9/'
    assert get.call_args.kwargs['headers'] == {'X-Client-Token': 'agent-token-1'}
    assert get.call_args.kwargs['timeout'] == 10


def test_disabled_element_blocks_with_same_message_as_client_channel(monkeypatch):
    monkeypatch.setattr('agent_runtime.element_channel.requests.get', MagicMock(
        return_value=response(data=dict(ELEMENT, disabled=True))))

    with pytest.raises(RuntimeError) as excinfo:
        channel().get_element(9)
    assert '已停用' in str(excinfo.value)
    assert '登录按钮' in str(excinfo.value)


@pytest.mark.parametrize('status,code', [
    (401, 'auth_failed'), (403, 'element_forbidden'), (404, 'element_not_found'),
    (500, 'element_request_failed'),
])
def test_get_element_maps_status_to_redacted_error(monkeypatch, status, code):
    monkeypatch.setattr('agent_runtime.element_channel.requests.get', MagicMock(
        return_value=response(status=status,
                              message='boom http://x.test/?token=agent-token-1')))

    with pytest.raises(ElementChannelError) as excinfo:
        channel().get_element(9)
    assert excinfo.value.code == code
    assert 'agent-token-1' not in str(excinfo.value)


def test_get_element_network_failure_is_redacted(monkeypatch):
    import requests

    monkeypatch.setattr('agent_runtime.element_channel.requests.get', MagicMock(
        side_effect=requests.RequestException('connect failed for agent-token-1')))

    with pytest.raises(ElementChannelError) as excinfo:
        channel().get_element(9)
    assert excinfo.value.code == 'element_request_failed'
    assert 'agent-token-1' not in str(excinfo.value)


def test_self_heal_posts_without_token_in_body(monkeypatch):
    post = MagicMock(return_value=response(data={'updated': 1}))
    monkeypatch.setattr('agent_runtime.element_channel.requests.post', post)

    channel().self_heal(9, 'css selector', '#login2', confidence=0.9,
                        tag_html='<button id="login2">')

    url = post.call_args.args[0]
    assert url == 'http://platform.test/api/agent/elements/9/self-heal/'
    body = post.call_args.kwargs['json']
    assert body == {'method': 'css selector', 'value': '#login2',
                    'confidence': 0.9, 'tag_html': '<button id="login2">'}
    assert 'run_id' not in body  # 前置无正式 run，不伪造运行记录
    assert post.call_args.kwargs['headers'] == {'X-Client-Token': 'agent-token-1'}


def test_self_heal_includes_run_id_only_when_provided(monkeypatch):
    post = MagicMock(return_value=response())
    monkeypatch.setattr('agent_runtime.element_channel.requests.post', post)

    channel().self_heal(9, 'xpath', '//b', confidence=0.5, run_id=12)
    assert post.call_args.kwargs['json']['run_id'] == 12


def test_self_heal_failure_raises_element_channel_error(monkeypatch):
    monkeypatch.setattr('agent_runtime.element_channel.requests.post', MagicMock(
        return_value=response(status=403, message='无权修改此元素')))

    with pytest.raises(ElementChannelError) as excinfo:
        channel().self_heal(9, 'css', '#x', confidence=1.0)
    assert excinfo.value.code == 'element_forbidden'
