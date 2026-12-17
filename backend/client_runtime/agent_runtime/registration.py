import requests


class RegistrationError(RuntimeError):
    """注册暂时失败（5xx/网络异常），可按退避重试。"""

    retryable = True


class RegistrationRejected(RegistrationError):
    """注册被服务端拒绝（409/其它 4xx），需人工处理后才能重试。"""

    retryable = False


class BindingRequired(RegistrationError):
    """缺少有效绑定（403/无本地凭证/凭证失效），需到平台重新生成绑定命令。"""

    retryable = False


class AuthenticationError(RegistrationRejected):
    """注册端点返回 401（保留旧口径）。"""


def _server_message(response):
    try:
        body = response.json()
    except (TypeError, ValueError):
        return ''
    if not isinstance(body, dict):
        return ''
    for key in ('message', 'detail', 'error'):
        value = body.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ''


def register_client(config, *, http_post=None):
    post = http_post or requests.post
    url = f'{config.server_url}/api/agent/register/'
    try:
        response = post(url, json=config.registration_payload(), timeout=config.request_timeout)
    except requests.RequestException as exc:
        raise RegistrationError(f'Agent 注册请求失败: {type(exc).__name__}') from exc

    status_code = getattr(response, 'status_code', 0)
    message = _server_message(response)
    if status_code == 403:
        raise BindingRequired(
            message or '绑定码无效或已过期，请到平台重新生成绑定命令')
    if status_code == 409:
        raise RegistrationRejected(message or 'Agent 名称已存在，请改名后重试')
    if 400 <= status_code < 500:
        if status_code == 401:
            raise AuthenticationError(message or 'Agent 注册未通过认证')
        raise RegistrationRejected(message or f'Agent 注册被拒绝: HTTP {status_code}')
    if not 200 <= status_code < 300:
        raise RegistrationError(f'Agent 注册失败: HTTP {status_code}')
    try:
        body = response.json()
    except (TypeError, ValueError) as exc:
        raise RegistrationError('Agent 注册响应不是有效 JSON') from exc
    if not isinstance(body, dict):
        raise RegistrationError('Agent 注册响应格式无效')
    if 'code' in body and body['code'] not in (0, 200, '0', '200'):
        raise RegistrationError('Agent 注册被服务端拒绝')
    data = body.get('data', body)
    if not isinstance(data, dict):
        raise RegistrationError('Agent 注册响应缺少数据')
    agent_id = data.get('agent_id')
    client_token = data.get('client_token')
    if (
        isinstance(agent_id, bool)
        or not isinstance(agent_id, int)
        or not isinstance(client_token, str)
        or not client_token
    ):
        raise RegistrationError('Agent 注册响应缺少有效身份')
    return {'agent_id': agent_id, 'client_token': client_token}
