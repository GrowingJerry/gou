"""Agent 元素通道：前置链的元素库回源与自愈回写（Agent Token）。

前置链里绑定元素库的步骤必须按 ``element_id`` 回源：既保证用库里最新定位，也让
「元素已停用」在执行前阻断；定位失败自愈成功后按新定位重试并回写。本模块就是
``step_executor.ActionContext.element_provider`` 的 Agent 实现，契约与
``public.tools.PlatformClient`` 的 ``get_element``/``self_heal`` 一致。

边界：
- 鉴权只走 Agent 自己的长期令牌（``AgentTokenAuthentication``），与 ZIP 客户端的
  ``X-Client-Token`` 两套认证互不混用；
- 项目由服务端按令牌反查，请求里不带 project_id，也不做本地路径/文件系统访问；
- 令牌、元素 tag_html 与页面内容不进日志；错误文本脱敏后仅暴露 code/摘要。
"""
import logging

import requests

logger = logging.getLogger(__name__)

ELEMENTS_PATH = '/api/agent/elements/{element_id}/'
SELF_HEAL_PATH = '/api/agent/elements/{element_id}/self-heal/'
DEFAULT_TIMEOUT = 10

AUTH_FAILED = 'auth_failed'
ELEMENT_FORBIDDEN = 'element_forbidden'
ELEMENT_NOT_FOUND = 'element_not_found'
ELEMENT_REQUEST_FAILED = 'element_request_failed'
SELF_HEAL_FAILED = 'self_heal_failed'

_STATUS_CODES = {
    401: AUTH_FAILED,
    403: ELEMENT_FORBIDDEN,
    404: ELEMENT_NOT_FOUND,
}


class ElementChannelError(RuntimeError):
    """元素通道失败：code 为固定枚举，message 已脱敏（不含令牌/页面内容）。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class AgentElementChannel:
    """Agent 侧元素读取/自愈回写（HTTPS 走服务端 Agent 元素端点）。

    ``get_element`` 返回与 ZIP 客户端同形的定位字段（method/value/elem_index/
    tag_html/frame_chain/locators/locator_stats），停用元素按既有文案抛错阻断。
    """

    def __init__(self, server_url, client_token, *, timeout=DEFAULT_TIMEOUT):
        self.server_url = str(server_url or '').rstrip('/')
        self._client_token = str(client_token or '')
        self.timeout = timeout

    def get_element(self, element_id: int) -> dict:
        url = self.server_url + ELEMENTS_PATH.format(element_id=int(element_id))
        data = self._request('get', url)
        element = data.get('data') if isinstance(data, dict) else None
        if not isinstance(element, dict):
            raise ElementChannelError(ELEMENT_REQUEST_FAILED, '元素读取响应格式无效')
        if element.get('disabled'):
            name = element.get('name') or element_id
            raise RuntimeError(f'元素『{name}』已停用，请改绑')
        return element

    def self_heal(self, element_id: int, method: str, value: str,
                  confidence: float = 0.0, run_id=None, tag_html: str = ''):
        """自愈回写（前置无正式 run：run_id 缺省不带，服务端不计历史统计）。"""
        payload = {'method': method, 'value': value, 'confidence': confidence}
        if run_id:
            payload['run_id'] = run_id
        if tag_html:
            payload['tag_html'] = str(tag_html)[:500]
        url = self.server_url + SELF_HEAL_PATH.format(element_id=int(element_id))
        return self._request('post', url, payload, default_code=SELF_HEAL_FAILED)

    def _request(self, method, url, payload=None, default_code=ELEMENT_REQUEST_FAILED):
        headers = {'X-Client-Token': self._client_token}
        try:
            if method == 'post':
                response = requests.post(url, json=payload, headers=headers,
                                         timeout=self.timeout)
            else:
                response = requests.get(url, headers=headers, timeout=self.timeout)
        except requests.RequestException as exc:
            # requests 的异常正文可能带 URL/令牌片段：只记录异常类型
            logger.warning(f'Agent 元素通道请求失败: {type(exc).__name__}')
            raise ElementChannelError(default_code, '元素通道请求失败（网络不可达）') from exc

        status = getattr(response, 'status_code', None)
        if status in _STATUS_CODES:
            raise ElementChannelError(_STATUS_CODES[status], _status_message(status))
        if not getattr(response, 'ok', status == 200):
            raise ElementChannelError(default_code, f'元素通道返回异常（{status}）')
        try:
            return response.json()
        except ValueError as exc:
            raise ElementChannelError(default_code, '元素通道响应不是有效 JSON') from exc


_MESSAGES = {
    AUTH_FAILED: 'Agent 令牌无效或已过期，元素通道已拒绝',
    ELEMENT_FORBIDDEN: '元素不属于该 Agent 绑定项目，已拒绝',
    ELEMENT_NOT_FOUND: '元素不存在或已删除',
}


def _status_message(status):
    """只返回白名单文案：服务端响应正文可能含内部细节，不回显。"""
    return _MESSAGES.get(_STATUS_CODES.get(status), f'元素通道返回异常（{status}）')
