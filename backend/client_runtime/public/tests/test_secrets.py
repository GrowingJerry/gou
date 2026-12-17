"""US-SECRET-01 执行器侧敏感值渲染与打码测试。

覆盖：_render_secrets 内存替换/缺失报错、_mask_sensitive 打码、
_load_py_script 占位符渲染后可执行、PlatformClient.get_case_secrets 通道。
"""
from pathlib import Path
from unittest.mock import patch

import pytest

from ..tools import (
    PlatformClient, _load_py_script, _mask_sensitive, _render_secrets,
)
from .. import tools


SCRIPT_WITH_PLACEHOLDER = (
    'def run(page, client=None):\n'
    "    pw = '{{SECRET:登录密码}}'\n"
    '    return pw\n'
)


def test_render_secrets_replaces_placeholder():
    out = _render_secrets(SCRIPT_WITH_PLACEHOLDER, {'登录密码': 'Admin@123456'})
    assert '{{SECRET:' not in out
    assert 'Admin@123456' in out


def test_render_secrets_registers_values_for_masking():
    _render_secrets(SCRIPT_WITH_PLACEHOLDER, {'登录密码': 'Admin@123456'})
    assert 'Admin@123456' in tools._SECRET_VALUES


def test_render_secrets_missing_raises():
    """AC-3：占位符存在但无对应 secrets → 敏感值缺失，不静默空值执行"""
    with pytest.raises(RuntimeError, match='敏感值缺失'):
        _render_secrets(SCRIPT_WITH_PLACEHOLDER, {})


def test_render_secrets_no_placeholder_untouched():
    src = 'def run(page):\n    return True\n'
    assert _render_secrets(src, {'k': 'v'}) == src


def test_mask_sensitive_replaces_values():
    _render_secrets(SCRIPT_WITH_PLACEHOLDER, {'登录密码': 'Admin@123456'})
    masked = _mask_sensitive('fill 成功「Admin@123456」')
    assert masked == 'fill 成功「***」'


def test_load_py_script_renders_and_executes(tmp_path):
    """含占位符脚本：内存渲染 → compile → run() 返回真实值（磁盘文件仍是占位符）"""
    script = tmp_path / 'case.py'
    script.write_text(SCRIPT_WITH_PLACEHOLDER, encoding='utf-8')
    module = _load_py_script(str(script), {'登录密码': 'Admin@123456'})
    assert module.run(None) == 'Admin@123456'
    # 磁盘文件未被改写（BR-3 红线：渲染仅在内存）
    assert '{{SECRET:登录密码}}' in script.read_text(encoding='utf-8')


def test_load_py_script_no_placeholder_fast_path(tmp_path):
    script = tmp_path / 'plain.py'
    script.write_text('def run(page):\n    return 42\n', encoding='utf-8')
    module = _load_py_script(str(script))
    assert module.run(None) == 42


def test_load_py_script_missing_secret_raises(tmp_path):
    script = tmp_path / 'case.py'
    script.write_text(SCRIPT_WITH_PLACEHOLDER, encoding='utf-8')
    with pytest.raises(RuntimeError, match='敏感值缺失'):
        _load_py_script(str(script), {})


def test_platform_client_get_case_secrets():
    """get_case_secrets 走 /client/cases/<cid>/secrets/ 并解析 data.secrets"""
    client = PlatformClient('http://test.com', 'fake-token')
    with patch('requests.get') as mock_get:
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {
            'code': 0, 'data': {'secrets': {'登录密码': 'Admin@123456'}},
        }
        mock_get.return_value.raise_for_status = lambda: None
        out = client.get_case_secrets(7)
        assert out == {'登录密码': 'Admin@123456'}
        called_url = mock_get.call_args[0][0]
        assert '/api/v1/ui/client/cases/7/secrets/' in called_url
