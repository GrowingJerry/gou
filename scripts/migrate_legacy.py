#!/usr/bin/env python
"""旧库（Django 2.2 时代 db.sqlite3）→ 新库数据迁移脚本。

用法：
    python scripts/migrate_legacy.py [--dry-run] [--skip-backup] [--old-db PATH]

特性：幂等（migration_map.json 断点续迁）、单项目单事务（atomic 整体回滚）、
      迁移前自动快照、孤儿数据（无属主项目的用例/元素）检测。
"""
import argparse
import json
import os
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

# Django 环境（脚本在项目根目录运行）
sys.path.insert(0, str(Path(__file__).parent.parent / 'backend'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')
import django  # noqa: E402

django.setup()

from django.contrib.auth.models import User  # noqa: E402
from django.db import transaction  # noqa: E402

from apps.core.accounts import is_supervisor  # noqa: E402
from apps.core.models import Project  # noqa: E402
from apps.ui_auto.models import Element, ProjectConfig, TestCase  # noqa: E402

ROOT_DIR = Path(__file__).parent.parent
DEFAULT_OLD_DB = ROOT_DIR / 'db.sqlite3'
MAP_FILE = ROOT_DIR / 'migration_map.json'
# ⚠️ P4-L3 验收实测：git 历史真实旧库（8ce8f7a）表名为
# MyApp_db_duan / MyApp_db_case / MyApp_db_herf（无元素表），与下面假设不符；
# 未来若恢复真实迁移，必须先按实际库结构调整表名映射（scripts/verify_migration.py 可自动识别两种命名）。
LEGACY_TABLES = ('db_duan', 'db_case', 'db_object')


def parse_users(user_str):
    """逗号分隔用户名字符串 → (owner, members)。第一个为 owner，其余为 members。"""
    if not user_str:
        return None, []
    users, missing = [], []
    for name in [n.strip() for n in str(user_str).split(',') if n.strip()]:
        try:
            users.append(User.objects.get(username=name))
        except User.DoesNotExist:
            missing.append(name)
            users.append(None)
    if missing:
        print(f"   [WARN] 用户不存在（进人工清单）: {', '.join(missing)}")
    if not users or not users[0]:
        return None, []
    return users[0], [user for user in users[1:] if user is not None]


def to_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@transaction.atomic
def migrate_one_project(row, conn):
    """db_duan 一行 → core_project + ui_projectconfig + 用例 + 元素（同生同滚）。"""
    owner, members = parse_users(row['user'])
    if not is_supervisor(owner):
        raise ValueError(f"项目 {row['id']} 的原负责人缺失、已停用或不是测试主管，请人工核对")

    project = Project.objects.create(
        name=row['name'] or f"legacy-{row['id']}",
        environments=[h.strip() for h in (row['host'] or '').split(',') if h.strip()],
        owner=owner,
        created_by=owner,
    )
    if members:
        project.members.set(members)

    ProjectConfig.objects.update_or_create(  # post_save 信号已建默认行，此处更新为旧库值
        project=project,
        defaults={
            'max_concurrency': to_int(row['max_bf'], 5),
            'monitor_interval_minutes': to_int(row['monitor_time'], 30),
            'monitor_host': row['monitor_host'] or '',
            'monitor_email': row['monitor_email'] or '',
            'monitor_enabled': False,
        },
    )

    cursor = conn.cursor()
    cursor.execute("SELECT * FROM db_case WHERE duan_id = ?", (str(row['id']),))
    for r in cursor.fetchall():
        TestCase.objects.create(
            id=r['id'],  # 保留原 ID
            project_id=project.id,
            name=r['name'] or '-',
            script_name=r['script_name'] or '',
            retry_counts=to_int(r['retry_counts'], 1),
            join_concurrency=bool(r['BF']),
            join_monitor=bool(r['JK']),
        )

    cursor.execute("SELECT * FROM db_object WHERE duan_id = ?", (str(row['id']),))
    for r in cursor.fetchall():
        Element.objects.create(
            id=r['id'],
            project_id=project.id,
            name=r['name'] or '',
            page=r['page'] or '',
            method=r['tmp_method'] or '',
            value=r['tmp_value'] or '',
            tag_html=r['tag'] or '',
            elem_index=to_int(r['index'], 0),
        )

    return project.id


def count_orphans(conn, valid_duan_ids):
    """统计 duan_id 无对应 db_duan 的孤儿用例/元素。"""
    cursor = conn.cursor()
    orphans = {'orphan_cases': [], 'orphan_elements': []}
    for table, key in (('db_case', 'orphan_cases'), ('db_object', 'orphan_elements')):
        cursor.execute(f"SELECT id, duan_id FROM {table}")
        for r in cursor.fetchall():
            if str(r['duan_id']) not in valid_duan_ids:
                orphans[key].append(r['id'])
    return orphans


def main():
    parser = argparse.ArgumentParser(description='旧库数据迁移到新库')
    parser.add_argument('--dry-run', action='store_true', help='只预览映射关系，不写入')
    parser.add_argument('--skip-backup', action='store_true', help='跳过迁移前自动备份')
    parser.add_argument('--old-db', default=str(DEFAULT_OLD_DB), help='旧库路径（默认项目根目录 db.sqlite3）')
    args = parser.parse_args()

    old_db = Path(args.old_db)
    if not old_db.exists():
        print(f"[ERROR] 旧数据库不存在: {old_db}")
        sys.exit(1)

    conn = sqlite3.connect(str(old_db))
    conn.row_factory = sqlite3.Row

    # 预检：旧表是否存在（空旧库友好退出而非崩溃）
    cursor = conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
    existing = {r[0] for r in cursor.fetchall()}
    missing = [t for t in LEGACY_TABLES if t not in existing]
    if missing:
        print(f"[INFO] 旧库 {old_db} 中不存在旧表 {missing}，无数据可迁移，正常退出")
        conn.close()
        return

    # 加载/初始化映射表（断点续迁）
    if MAP_FILE.exists():
        mapping = json.loads(MAP_FILE.read_text(encoding='utf-8'))
        print(f"[INFO] 发现已有映射表，断点续迁（已迁 {len(mapping['mapped'])} 个项目）")
    else:
        mapping = {'mapped': {}, 'failed': [], 'orphan_cases': [], 'orphan_elements': []}

    # 备份旧库
    if not args.skip_backup and not args.dry_run:
        backup = old_db.parent / f"{old_db.name}.bak.{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        shutil.copy(old_db, backup)
        print(f"[OK] 旧库已备份到: {backup}")

    cursor.execute("SELECT * FROM db_duan ORDER BY id")
    rows = cursor.fetchall()
    print(f"[INFO] 旧库共 {len(rows)} 个项目（db_duan）")

    for row in rows:
        old_id = row['id']
        if str(old_id) in mapping['mapped']:
            print(f"[SKIP] 项目 {old_id} 已迁移（→ {mapping['mapped'][str(old_id)]}），跳过")
            continue
        print(f"[..] 迁移项目: {old_id} - {row['name']}")
        try:
            if args.dry_run:
                owner, members = parse_users(row['user'])
                print(f"     计划: name={row['name']!r} owner={owner.username if owner else None} "
                      f"members={[m.username for m in members]} env={row['host']!r}")
            else:
                new_id = migrate_one_project(row, conn)
                mapping['mapped'][str(old_id)] = new_id
                if old_id in mapping['failed']:  # 曾失败的项目成功后移出 failed
                    mapping['failed'].remove(old_id)
                print(f"[OK] 项目 {old_id} → {new_id} 迁移成功")
        except Exception as e:  # 事务已回滚，不影响其他项目
            print(f"[FAIL] 项目 {old_id} 迁移失败: {e}")
            if old_id not in mapping['failed']:
                mapping['failed'].append(old_id)

    # 孤儿检测
    if rows:
        valid_ids = {str(r['id']) for r in rows}
        orphans = count_orphans(conn, valid_ids)
        mapping['orphan_cases'] = orphans['orphan_cases']
        mapping['orphan_elements'] = orphans['orphan_elements']
        for key, ids in orphans.items():
            if ids:
                print(f"[WARN] 孤儿数据 {key}: {ids}（duan_id 无对应项目，需人工处理）")

    mapping['migrated_at'] = datetime.now().isoformat()
    if not args.dry_run:
        MAP_FILE.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f"[OK] 映射表已保存: {MAP_FILE}")
    else:
        print("[DRY-RUN] 预览完成，未写入任何数据")
    conn.close()


if __name__ == '__main__':
    main()
