"""US-ELEM-04 客户端：元素停用态（disabled）执行阻断。

覆盖：PlatformClient.get_element 对 disabled 元素显式报错（不静默拿旧定位空跑）、
tool_get_object 同口径、enabled/旧服务端无字段两路向后兼容。
"""
from unittest.mock import MagicMock, patch

import pytest

from ..tools import PlatformClient, tool_get_object


def _resp(data):
    resp = MagicMock(name='resp')
    resp.json.return_value = {'code': 200, 'message': 'ok', 'data': data}
    resp.raise_for_status.return_value = None
    return resp


class TestElementDisabled:
    def test_get_element_disabled_raises(self):
        """C1：disabled 元素 → 显式报错「已停用，请改绑」"""
        client = PlatformClient('http://server', 'token')
        with patch('requests.get',
                   return_value=_resp({'id': 1, 'name': '登录按钮', 'disabled': True})):
            with pytest.raises(RuntimeError, match='元素『登录按钮』已停用，请改绑'):
                client.get_element(1)

    def test_tool_get_object_disabled_same_message(self):
        """C2：tool_get_object 与 get_element 同口径（同一通路）"""
        client = PlatformClient('http://server', 'token')
        with patch('requests.get',
                   return_value=_resp({'id': 2, 'name': '保存', 'disabled': True})):
            with pytest.raises(RuntimeError, match='元素『保存』已停用，请改绑'):
                tool_get_object(client, 2)

    def test_enabled_element_passes(self):
        """未停用元素正常返回定位字段"""
        client = PlatformClient('http://server', 'token')
        payload = {'id': 3, 'name': '输入框', 'method': 'css selector',
                   'value': '#name', 'disabled': False}
        with patch('requests.get',
                   return_value=_resp(payload)):
            assert client.get_element(3) == payload

    def test_legacy_server_without_field_compatible(self):
        """旧服务端响应无 disabled 字段 → 不阻断（向后兼容）"""
        client = PlatformClient('http://server', 'token')
        payload = {'id': 4, 'name': '旧端元素', 'method': 'xpath', 'value': '//a'}
        with patch('requests.get',
                   return_value=_resp(payload)):
            assert client.get_element(4) == payload
