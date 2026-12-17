"""AI Provider 抽象接口 + 注册表（可插拔）。

新增 Provider = 新增一个文件 + register() 一行，不动其他代码。
"""
from typing import Protocol, runtime_checkable


# ============ 异常体系 ============

class AIProviderError(Exception):
    """Provider 基类异常。"""


class AIProviderNotAvailable(AIProviderError):
    """Provider 不可用（环境变量缺失、服务不可达）→ 视图层映射 HTTP 503。"""


class AIProviderTimeout(AIProviderError):
    """Provider 调用超时 → 视图层映射 HTTP 504。"""


class AIProviderResponseError(AIProviderError):
    """Provider 返回异常（格式错误、内容为空、API 错误码）→ 视图层映射 HTTP 502。"""


@runtime_checkable
class AIProvider(Protocol):
    """AI Provider 抽象接口。"""

    name: str

    def __init__(self, model: str = '', base_url: str = '', **extra):
        ...

    def generate(self, prompt: str, *, context: dict) -> str:
        """调用 AI 生成内容。

        - prompt: 提示词全文（含 System + User 段）
        - context: 上下文（录制步骤 JSON、元素库样例等）
        - 返回：生成的脚本文本
        """
        ...

    @staticmethod
    def is_available() -> tuple[bool, str]:
        """检查 Provider 是否可用（环境变量、依赖等）。返回 (available, reason_if_not)。"""
        ...


# ============ 注册表 ============
_REGISTRY: dict[str, type] = {}


def register(name: str, cls: type):
    """注册 Provider（重复注册抛错，防静默覆盖）。"""
    if name in _REGISTRY:
        raise ValueError(f'Provider "{name}" 已注册')
    _REGISTRY[name] = cls


def get_provider_class(name: str) -> type:
    """获取 Provider 类。"""
    if name not in _REGISTRY:
        raise KeyError(f'Provider "{name}" 未注册')
    return _REGISTRY[name]


def list_providers() -> list[dict]:
    """列出所有已注册 Provider（含可用性探测）。"""
    result = []
    for name, cls in _REGISTRY.items():
        try:
            available, reason = cls.is_available()
        except Exception as e:
            available, reason = False, str(e)
        result.append({'name': name, 'available': available, 'reason': reason})
    return result


def get_current() -> AIProvider:
    """获取当前生效的 Provider 实例（从 AIProviderConfig 单行表读配置）。"""
    from apps.core.ai_service.models import AIProviderConfig
    conf = AIProviderConfig.get_solo()
    cls = get_provider_class(conf.current_provider)
    return cls(model=conf.model, base_url=conf.base_url, **(conf.extra or {}))
