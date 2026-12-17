#!/usr/bin/env python
"""元素自愈结果验证脚本（P4-L4 配套运维工具）。

用法：python scripts/verify_self_healing.py --element-id <id> [--run-id <id>]
输出：元素当前定位 + 最新审计记录（ElementChangeLog），并判定自愈是否成功落库。
"""
import argparse
import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR / 'backend'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')

import django  # noqa: E402

django.setup()

from apps.ui_auto.models import Element, ElementChangeLog  # noqa: E402


def verify_self_heal(element_id: int, run_id: int = None) -> bool:
    try:
        element = Element.objects.get(id=element_id)
        print(f'元素 {element_id}: method={element.method} | value={element.value}')
    except Element.DoesNotExist:
        print(f'[FAIL] 元素 {element_id} 不存在')
        return False

    logs = ElementChangeLog.objects.filter(element_id=element_id)
    if run_id:
        logs = logs.filter(run_id=run_id)
    latest = logs.order_by('-created_at').first()
    if latest is None:
        print('[WARN] 未找到审计记录')
        return False

    print(f'最新审计记录 (ID: {latest.id}):')
    print(f'  old: {latest.old_method} | {latest.old_value}')
    print(f'  new: {latest.new_method} | {latest.new_value}')
    print(f'  confidence: {latest.confidence}')
    print(f'  run_id: {latest.run_id}')

    if latest.new_method and latest.new_value:
        print('[OK] 自愈成功：新定位已写入')
        return True
    print('[FAIL] 自愈失败：新定位为空')
    return False


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='元素自愈结果验证')
    parser.add_argument('--element-id', type=int, required=True)
    parser.add_argument('--run-id', type=int, help='指定 run_id 过滤审计记录')
    args = parser.parse_args()
    sys.exit(0 if verify_self_heal(args.element_id, args.run_id) else 1)
