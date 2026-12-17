"""共享校验工具（core 层；ui_auto 等子系统单向依赖 core 使用）。"""
from urllib.parse import urlparse


def is_valid_host(host: str) -> bool:
    """环境地址格式校验（BUG-023/024）：http(s):// 完整 URL 且主机名合法。

    拦截 https://.com 这类畸形地址——执行时只会 DNS 解析失败产无效记录。
    允许 localhost/IP/端口。
    """
    try:
        parsed = urlparse(str(host or '').strip())
    except (ValueError, AttributeError):
        return False
    if parsed.scheme not in ('http', 'https'):
        return False
    netloc = parsed.netloc
    return (
        bool(netloc)
        and not netloc.startswith('.')
        and ' ' not in netloc
        and any(c.isalnum() for c in netloc)
    )
