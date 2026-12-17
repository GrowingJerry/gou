"""执行步骤流读取（US-METRICS-03 抽取）：run_<id>/steps.jsonl 容错读取。

时间线端点、试跑轮询、Word 导出共用；文件缺失/半行/坏行一律跳过，不抛异常。
"""
import json
import logging
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)


def read_run_steps(run_id):
    path = (Path(settings.BASE_DIR) / 'client_runtime' / 'reports'
            / f'run_{run_id}' / 'steps.jsonl')
    steps = []
    try:
        for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                steps.append(json.loads(line))
            except ValueError:
                continue  # 半行写入/坏行跳过
    except OSError:
        pass  # 文件未生成/被清理
    return steps
