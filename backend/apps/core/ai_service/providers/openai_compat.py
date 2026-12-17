"""OpenAI 兼容 Provider 实现：requests 直连 OpenAI 兼容协议的 /chat/completions。

统一覆盖以下在线厂商（仅 base_url + model 不同，均为 OpenAI 兼容协议）：
- DeepSeek:      https://api.deepseek.com               model=deepseek-chat / deepseek-reasoner
- Kimi:          https://api.moonshot.ai/v1             model=moonshot-v1-8k / kimi-k2.6
- Kimi Code:     https://api.kimi.com/coding/v1         model=kimi-for-coding
                 （sk-kimi- 前缀订阅 Key 专用，与 Moonshot 开放平台 Key 不通用；
                 该模型仅允许 temperature=1，需经 extra 透传：extra={"temperature": 1}）
- 智谱 GLM:       https://open.bigmodel.cn/api/paas/v4   model=glm-4-plus / glm-4-flash
- 通义千问:       https://dashscope.aliyuncs.com/compatible-mode/v1  model=qwen-max / qwen-plus
- OpenAI:        https://api.openai.com/v1              model=gpt-4o-mini（备选）

环境变量：
- AI_ONLINE_API_KEY    必填，各厂商控制台申请
- AI_ONLINE_BASE_URL   可选，覆盖 AIProviderConfig.base_url（后者由 get_current 经参数传入）
- AI_ONLINE_TIMEOUT    可选，默认 120 秒

说明：Provider 层不剥离代码围栏（```python），围栏剥离属 2.4 提示词工程职责。
"""
import logging
import os

import requests

from .base import (
    AIProviderNotAvailable, AIProviderResponseError, AIProviderTimeout, register,
)

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = 'https://api.deepseek.com'   # 默认指向国内最常用厂商
DEFAULT_TIMEOUT = 120


class OpenAICompatProvider:
    name = 'openai_compat'

    def __init__(self, model: str = '', base_url: str = '', **extra):
        self.model = model or extra.get('model', '')
        # base_url 优先级：显式参数 > AI_ONLINE_BASE_URL 环境变量 > 默认
        self.base_url = (
            base_url or os.environ.get('AI_ONLINE_BASE_URL', '') or DEFAULT_BASE_URL
        ).rstrip('/')
        self.api_key = os.environ.get('AI_ONLINE_API_KEY', '')
        self.timeout = int(os.environ.get('AI_ONLINE_TIMEOUT', DEFAULT_TIMEOUT))
        self.extra = extra

    def generate(self, prompt: str, *, context: dict) -> str:
        """调用 OpenAI 兼容的 /chat/completions 生成内容。

        异常映射：401→NotAvailable（密钥无效）/ 402→NotAvailable（余额不足）/
        429→ResponseError（限流）/ 5xx→NotAvailable（服务端异常）/
        超时→AIProviderTimeout / 连接失败→NotAvailable / 结构异常·空内容→ResponseError。
        """
        if not self.api_key:
            raise AIProviderNotAvailable('未配置 AI_ONLINE_API_KEY，请在 .env 中设置')
        if not self.model:
            raise AIProviderNotAvailable(
                'OpenAI 兼容 Provider 未配置模型名（AIProviderConfig.model 为空）')

        url = f'{self.base_url}/chat/completions'
        payload = {
            'model': self.model,
            'messages': [{'role': 'user', 'content': prompt}],
            'temperature': self.extra.get('temperature', 0.2),
            'max_tokens': self.extra.get('max_tokens', 4096),
            'stream': False,
        }
        headers = {
            'Authorization': f'Bearer {self.api_key}',
            'Content-Type': 'application/json',
        }

        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=self.timeout)
        except requests.exceptions.Timeout:
            raise AIProviderTimeout(f'在线模型调用超时（{self.timeout}s）')
        except requests.exceptions.ConnectionError as e:
            raise AIProviderNotAvailable(f'在线模型服务不可达: {self.base_url} ({e})')
        except requests.exceptions.RequestException as e:
            raise AIProviderResponseError(f'在线模型请求异常: {e}')

        if resp.status_code == 401:
            raise AIProviderNotAvailable('在线模型密钥无效（401），请检查 AI_ONLINE_API_KEY')
        if resp.status_code == 402:
            raise AIProviderNotAvailable('在线模型账户余额不足（402），请充值后重试')
        if resp.status_code == 429:
            raise AIProviderResponseError('在线模型限流（429），请稍后重试或降低调用频率')
        if resp.status_code >= 500:
            raise AIProviderNotAvailable(f'在线模型服务端异常 HTTP {resp.status_code}')
        if resp.status_code >= 400:
            raise AIProviderResponseError(
                f'在线模型返回错误 HTTP {resp.status_code}: {resp.text[:200]}')

        try:
            data = resp.json()
        except Exception:
            raise AIProviderResponseError(f'在线模型响应非 JSON: {resp.text[:200]}')

        try:
            content = data['choices'][0]['message']['content']
        except (KeyError, IndexError, TypeError):
            raise AIProviderResponseError(f'在线模型响应结构异常: {str(data)[:200]}')

        if not content:
            raise AIProviderResponseError('在线模型返回内容为空')

        # 注：不剥离 ```python 围栏，剥离属 2.4 提示词工程职责
        logger.info(f'在线模型生成成功: provider={self.base_url}, model={self.model}, '
                    f'prompt_len={len(prompt)}, output_len={len(content)}')
        return content

    @staticmethod
    def is_available() -> tuple[bool, str]:
        """仅检查配置（Key 存在 + base_url 可推导），不真连——
        避免前端每次轮询 Provider 列表都发请求；真实可达性由 generate() 首次调用验证。
        """
        if not os.environ.get('AI_ONLINE_API_KEY', ''):
            return False, '未配置 AI_ONLINE_API_KEY'
        base_url = os.environ.get('AI_ONLINE_BASE_URL', '') or DEFAULT_BASE_URL
        if not base_url:
            return False, '未配置 base_url'
        return True, ''


register('openai_compat', OpenAICompatProvider)
