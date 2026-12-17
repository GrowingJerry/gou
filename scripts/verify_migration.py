#!/usr/bin/env python
"""数据迁移核对脚本（P4-L3 三道闸之一：旧数据核对）。

功能：
  1. 旧库状态核对：不存在/0 字节/无业务表 → 判定「无数据可迁」；
     存在真实旧库时自动识别 db_* 或 MyApp_db_* 表名，与新库行数比对；
  2. 新库干净度核对：migration_map.json 残留、用例/元素孤儿数据（FK 失效引用）；
  3. 输出核对报告，全部通过退出码 0，否则 1。

注意（P4-L3 验收实测）：git 历史真实旧库（8ce8f7a）表名为
  MyApp_db_duan / MyApp_db_case / MyApp_db_herf（无元素表），
  与 scripts/migrate_legacy.py 的 LEGACY_TABLES 假设（db_duan/db_case/db_object）不符。

用法：
    python scripts/verify_migration.py [--old-db PATH]
"""
import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR / 'backend'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')

import django  # noqa: E402

django.setup()

from apps.core.models import Project  # noqa: E402
from apps.ui_auto.models import Element, TestCase  # noqa: E402

# 旧表 → (新表标签, ORM 模型)；元素表在真实旧库中不存在，缺失记 N/A 不算失败
TABLE_MAPPINGS = [
    ('db_duan', 'MyApp_db_duan', '项目', Project),
    ('db_case', 'MyApp_db_case', '用例', TestCase),
    ('db_object', 'MyApp_db_object', '元素', Element),
]

results = []


def check(name, ok, extra=''):
    results.append((name, ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {extra}")


def inspect_old_db(old_db: Path) -> dict:
    """返回 {'status': 'missing'|'empty'|'no_tables'|'ok', 'tables': [...], 'counts': {...}}"""
    if not old_db.exists():
        return {'status': 'missing', 'tables': [], 'counts': {}}
    if old_db.stat().st_size == 0:
        return {'status': 'empty', 'tables': [], 'counts': {}}
    conn = sqlite3.connect(str(old_db))
    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = [r[0] for r in cur.fetchall()]
    business = [t for t in tables if t.startswith('db_') or t.startswith('MyApp_db_')]
    counts = {}
    for t in business:
        cur.execute(f'SELECT COUNT(*) FROM {t}')
        counts[t] = cur.fetchone()[0]
    conn.close()
    if not business:
        return {'status': 'no_tables', 'tables': tables, 'counts': {}}
    return {'status': 'ok', 'tables': business, 'counts': counts}


def main():
    parser = argparse.ArgumentParser(description='数据迁移核对')
    parser.add_argument('--old-db', default=str(ROOT_DIR / 'db.sqlite3'), help='旧库路径')
    args = parser.parse_args()
    old_db = Path(args.old_db)

    print('=== 数据迁移核对报告 ===\n')
    print(f'旧库路径: {old_db}')

    # ---- 1. 旧库状态 ----
    old = inspect_old_db(old_db)
    print('\n【旧库状态】')
    if old['status'] != 'ok':
        reason = {'missing': '文件不存在', 'empty': '0 字节空壳', 'no_tables': '无业务表'}[old['status']]
        print(f'  旧库{reason} → 无数据可迁')
        check('旧库为空，无数据可迁（用户已确认无需迁移）', True, f'({reason})')
    else:
        print(f"  发现业务表: {old['tables']}")
        # 行数比对（真实迁移后使用）
        print('\n【行数比对】')
        for legacy, myapp, label, model in TABLE_MAPPINGS:
            old_count = old['counts'].get(legacy, old['counts'].get(myapp))
            if old_count is None:
                print(f'  {label}: 旧库无此表（N/A）')
                continue
            new_count = model.objects.count()
            check(f'{label} 行数一致', old_count == new_count,
                  f'旧={old_count} 新={new_count}')

    # ---- 2. 映射文件 ----
    print('\n【迁移映射文件】')
    map_path = ROOT_DIR / 'migration_map.json'
    if map_path.exists():
        with open(map_path, encoding='utf-8') as f:
            data = json.load(f)
        failed = data.get('failed', [])
        print(f"  存在：已映射 {len(data.get('mapped', {}))} 个项目，failed={failed}")
        check('映射文件 failed 列表为空', len(failed) == 0)
    else:
        print('  migration_map.json 不存在（从未执行迁移，与「无数据可迁」一致）')
        check('无迁移残留（migration_map.json 不存在）', True)

    # ---- 3. 新库孤儿数据 ----
    print('\n【新库孤儿数据】')
    orphan_cases = TestCase.objects.exclude(project_id__in=Project.objects.values('id')).count()
    orphan_elements = Element.objects.exclude(project_id__in=Project.objects.values('id')).count()
    check('无孤儿用例', orphan_cases == 0, f'{orphan_cases} 条' if orphan_cases else '')
    check('无孤儿元素', orphan_elements == 0, f'{orphan_elements} 条' if orphan_elements else '')

    # ---- 新库行数概览 ----
    print('\n【新库行数概览】')
    print(f'  Project={Project.objects.count()} TestCase={TestCase.objects.count()} '
          f'Element={Element.objects.count()}')

    passed = sum(1 for _, ok in results if ok)
    print(f'\n=== 核对结果: {passed}/{len(results)} 通过 ===')
    # Windows 控制台默认 GBK，无法用 emoji，统一用 ASCII 标记
    print('[OK] 数据迁移核对通过' if passed == len(results) else '[FAIL] 数据迁移核对失败')
    return 0 if passed == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
