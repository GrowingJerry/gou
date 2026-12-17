"""截图同画面分组（#91-C）：渲染时 md5 判同 + 失败行安全例外。

规格来源：issue #91 comment #2（DESIGN_READY）。三渲染面（HTML 报告 / 时间线端点 /
试跑面板）共用本模块，只做只读计算，不改 steps.jsonl 协议。

两条核心规则：
1. 渲染时判同：相邻步骤截图字节相同（md5 相同）才成组；动画/时间控件导致字节漂移
   时 hash 不同 → 保守漏判、绝不误判；
2. 失败行安全例外：「失败」「失败-已继续」行永不入组且强制断组，失败证据零稀释。

边界：无截图步骤（含文件读失败）不参与分组、也不打断两侧同 hash 组合。
"""
import hashlib
import logging
import os
import threading

logger = logging.getLogger(__name__)

FAIL_PREFIX = '失败'
CACHE_LIMIT = 512

_cache = {}
_cache_lock = threading.Lock()


def _read_file(path: str) -> bytes:
    """读截图字节（独立函数便于单测计数缓存命中）。"""
    with open(path, 'rb') as handle:
        return handle.read()


def file_md5(path) -> str | None:
    """截图文件 md5（按 路径+mtime+大小 缓存，上限 512 条）；读不到返回 None。"""
    if not path:
        return None
    try:
        stat = os.stat(path)
    except (OSError, TypeError):
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _cache_lock:
        cached = _cache.get(key)
    if cached is not None:
        return cached
    try:
        digest = hashlib.md5(_read_file(path)).hexdigest()
    except OSError:
        return None
    with _cache_lock:
        if len(_cache) >= CACHE_LIMIT:
            _cache.clear()
        _cache[key] = digest
    return digest


def reset_cache_for_tests():
    with _cache_lock:
        _cache.clear()


def is_failure_step(step: dict) -> bool:
    return str((step or {}).get('result') or '').startswith(FAIL_PREFIX)


def group_same_shots(steps, digest=None):
    """就地规则、返回浅拷贝列表：相邻同 hash 成功步成组，附 ``group`` 字段。

    ``group`` 载荷：``{head, size, start, end}``（start/end 为步骤 seq，供角标文案；
    head/size 为冻结字段，start/end 为向后兼容的附加字段）。
    """
    digest = digest or file_md5
    result = [dict(step) for step in (steps or [])]
    current = []  # [(index, digest)]

    def flush():
        if len(current) < 2:
            current.clear()
            return
        start = result[current[0][0]].get('seq', current[0][0] + 1)
        end = result[current[-1][0]].get('seq', current[-1][0] + 1)
        size = len(current)
        for position, (index, _digest) in enumerate(current):
            result[index]['group'] = {
                'head': position == 0,
                'size': size,
                'start': start,
                'end': end,
            }
        current.clear()

    for index, step in enumerate(result):
        if is_failure_step(step):
            flush()
            continue
        shot = step.get('screenshot')
        if not shot:
            continue  # 无图步不参与也不断组
        value = digest(shot)
        if not value:
            continue  # 读图失败按无图处理
        if current and current[-1][1] == value:
            current.append((index, value))
        else:
            flush()
            current.append((index, value))
    flush()
    return result
