"""Provider 自动加载（导入即注册）。"""
from .base import (  # noqa: F401
    AIProvider, _REGISTRY, get_current, get_provider_class, list_providers, register,
)
from . import ollama  # noqa: F401
from . import openai_compat  # noqa: F401

__all__ = [
    'AIProvider', 'register', 'get_provider_class', 'list_providers', 'get_current',
]
