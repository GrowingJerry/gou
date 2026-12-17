"""LLM 输出清洗器：剥离 markdown 代码围栏（```python / ```），去 BOM/空白。

背景：本地 Qwen2.5-Coder-14B GGUF 常输出带围栏的代码，
直接写入脚本文件无法执行（首行是 ```python）。
围栏剥离职责归本模块（2.4），Provider 层保持纯粹不剥离。
"""
import logging
import re

logger = logging.getLogger(__name__)

# 匹配 ```python / ```json / ```（任意语言标识）整体单围栏
FENCE_PATTERN = re.compile(
    r'^\s*```[a-z]*\s*\n(.*?)\n\s*```\s*$',
    re.DOTALL | re.IGNORECASE,
)


def strip_code_fence(text: str) -> str:
    """剥离 markdown 代码围栏。

    场景覆盖：```python/```py/``` 围栏、CRLF、BOM、无围栏原样、
    多围栏合并、围栏外文字只留代码、异常结构降级清理、空输入。
    """
    if not text:
        return ''

    cleaned = text.lstrip('\ufeff').strip()

    m = FENCE_PATTERN.match(cleaned)
    if m:
        result = m.group(1).strip()
        logger.debug(f'围栏已剥离（整体匹配），{len(text)} → {len(result)} 字符')
        return result

    if '```' not in cleaned:
        return cleaned

    blocks = re.findall(
        r'```[a-z]*\s*\n(.*?)\n\s*```',
        cleaned,
        re.DOTALL | re.IGNORECASE,
    )
    if blocks:
        result = '\n\n'.join(b.strip() for b in blocks if b.strip())
        logger.debug(f'围栏已剥离（提取 {len(blocks)} 块），{len(text)} → {len(result)} 字符')
        return result

    result = re.sub(r'```[a-z]*', '', cleaned).strip()
    logger.warning('围栏结构异常，已做降级清理')
    return result


def clean_output(text: str) -> str:
    """完整清洗：剥离围栏 + 去尾部多余空行 + 保证末尾换行。"""
    cleaned = strip_code_fence(text)
    if not cleaned:
        return ''
    return cleaned.rstrip() + '\n'
