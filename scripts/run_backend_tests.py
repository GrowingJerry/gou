"""后端测试分批跑测器（容器并发 / 本机串行 两种模式，支持断点续跑）。

推荐口径（全量回归）：WSL 容器 + PostgreSQL + 批次并发，迭代无需重建镜像（源码 bind mount）。

用法（仓库根目录或 backend 目录均可）：
    # 全量：容器 + PG，4 批并发（镜像默认 nav01-web:latest，PG 自动起临时容器）
    backend/.venv/Scripts/python.exe scripts/run_backend_tests.py --docker --jobs 4
    # 只补跑未通过/未跑的批次（同一输出目录，不重跑已过批次）
    ... --docker --jobs 4 --resume
    # 单批 / 列清单 / 强制重跑
    ... --docker --only ui-auto-03 | --list | --force
    # 小范围冒烟（本机 Windows + SQLite，串行）
    backend/.venv/Scripts/python.exe scripts/run_backend_tests.py --only core

设计要点：
- 分批确定：apps.core 单独一批；apps/ui_auto/tests 按文件名字典序切成固定大小的批次；其余 app 合为一批。
- 每批独立进程 + 独立日志 + 独立退出码：某批崩了不影响已完成批次，日志不会被 tail 截断。
- manifest.json 逐批落盘（原子写）：进程被杀/超时后带 --resume 只跑未 ok 的批次，不重跑已通过批次。
- 分批内容变化（新增/删除测试文件）会让该批标记 stale 并自动重跑，避免续跑误判。
- 容器模式每批用独立 PG 库（uitest_<批次>）：批次可并发、互不干扰；测试库 test_uitest_<批次> 由 Django 自建自删。
- Django 自带 --parallel 在本仓库不可用（Windows 挂死 / PG 容器内 pickle 崩），提速靠批次并发而非进程内并行。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / 'backend'
TEST_ROOT = BACKEND / 'apps'
RAN_RE = re.compile(r'^Ran (\d+) tests?', re.MULTILINE)

DEFAULT_IMAGE = 'uitestplatform-web:latest'
DEFAULT_TEST_SUFFIX = '-test'
DEFAULT_PG_CONTAINER = 'uitest-test-pg'
DEFAULT_PG_PORT = 15432
PG_USER = 'uitest'
PG_PASSWORD = 'uitest'
MANIFEST_LOCK = threading.Lock()


# ---------------------------------------------------------------- 基础设施


def on_windows() -> bool:
    return os.name == 'nt'


def docker_prefix() -> list[str]:
    """Windows 侧通过 wsl.exe -e docker 调用；argv 直传，不经 shell 引号处理。"""
    return ['wsl.exe', '-e', 'docker'] if on_windows() else ['docker']


def docker(args: list[str], capture: bool = True, timeout: int = 300) -> subprocess.CompletedProcess:
    cmd = docker_prefix() + args
    return subprocess.run(cmd, capture_output=capture, text=True, timeout=timeout)


def wsl_path(path: Path) -> str:
    """Windows 路径 → WSL 路径（D:\\a\\b → /mnt/d/a/b）；非 Windows 直接原样。"""
    posix = path.as_posix()
    if not on_windows():
        return posix
    drive, _, rest = posix.partition(':')
    return f'/mnt/{drive.lower()}{rest}'


def ensure_pg(container: str, port: int) -> None:
    """确保测试专用 PG 容器存在并可用（仅监听 127.0.0.1，用完可留作复用）。"""
    inspect = docker(['inspect', '-f', '{{.State.Running}}', container])
    if inspect.returncode != 0:
        print(f'[pg  ] 创建临时 PG 容器 {container}（127.0.0.1:{port}）…', flush=True)
        run = docker([
            'run', '-d', '--name', container,
            '-e', f'POSTGRES_USER={PG_USER}',
            '-e', f'POSTGRES_PASSWORD={PG_PASSWORD}',
            '-e', 'POSTGRES_DB=postgres',
            '-p', f'127.0.0.1:{port}:5432',
            'postgres:16',
        ])
        if run.returncode != 0:
            raise SystemExit(f'启动 PG 失败：{run.stderr.strip()[:400]}')
    elif inspect.stdout.strip() != 'true':
        docker(['start', container])

    deadline = time.time() + 60
    while time.time() < deadline:
        ready = docker(['exec', container, 'pg_isready', '-U', PG_USER, '-d', 'postgres'])
        if ready.returncode == 0:
            return
        time.sleep(1)
    raise SystemExit(f'PG 容器 {container} 未在 60s 内就绪')


def ensure_database(container: str, name: str) -> None:
    exists = docker(['exec', container, 'psql', '-U', PG_USER, '-d', 'postgres', '-tAc',
                     f"select 1 from pg_database where datname='{name}'"])
    if exists.stdout.strip() == '1':
        return
    created = docker(['exec', container, 'psql', '-U', PG_USER, '-d', 'postgres', '-c',
                      f'CREATE DATABASE "{name}"'])
    if created.returncode != 0:
        raise SystemExit(f'建库 {name} 失败：{created.stderr.strip()[:300]}')


def test_image_name(base_image: str) -> str:
    name, _, tag = base_image.partition(':')
    return f'{name}:test' if not tag or tag == 'latest' else f'{name}:{tag}-test'


def ensure_test_image(base_image: str) -> str:
    """测试镜像 = 运行时镜像 + 开发期依赖（fakeredis 等）；缺失时自动构建一次，之后长期复用。"""
    target = test_image_name(base_image)
    if docker(['image', 'inspect', target]).returncode == 0:
        return target
    if docker(['image', 'inspect', base_image]).returncode != 0:
        raise SystemExit(f'基础镜像 {base_image} 不存在：先执行 docker compose build web')
    print(f'[img ] 构建测试镜像 {target}（基于 {base_image}，缓存命中时数秒）…', flush=True)
    build = docker([
        'build', '-f', f'{wsl_path(REPO / "docker" / "test.Dockerfile")}',
        '--build-arg', f'BASE_IMAGE={base_image}',
        '-t', target, wsl_path(REPO),
    ], timeout=1800)
    if build.returncode != 0:
        raise SystemExit(f'构建测试镜像失败：{(build.stderr or build.stdout)[-500:]}')
    return target


def database_of(batch_name: str) -> str:
    return f"uitest_{batch_name.replace('-', '_')}"


# ---------------------------------------------------------------- 批次与执行


def discover_batches(batch_size: int) -> list[dict]:
    batches: list[dict] = []

    core_dir = TEST_ROOT / 'core' / 'tests'
    if core_dir.is_dir():
        batches.append({'name': 'core', 'labels': ['apps.core']})

    ui_dir = TEST_ROOT / 'ui_auto' / 'tests'
    if ui_dir.is_dir():
        modules = sorted(p.stem for p in ui_dir.glob('test_*.py'))
        for index in range(0, len(modules), batch_size):
            chunk = modules[index:index + batch_size]
            name = f'ui-auto-{index // batch_size + 1:02d}'
            batches.append({'name': name, 'labels': [f'apps.ui_auto.tests.{m}' for m in chunk]})

    others = []
    for app_dir in sorted(TEST_ROOT.iterdir()):
        tests_dir = app_dir / 'tests'
        if app_dir.name in ('core', 'ui_auto'):
            continue
        if any(app_dir.glob('test*.py')) or any(tests_dir.glob('test_*.py')):
            others.append(f'apps.{app_dir.name}')
    if others:
        batches.append({'name': 'other', 'labels': others})

    return batches


def load_manifest(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return {}


def save_manifest(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def local_command(batch: dict, parallel: int, keepdb: bool) -> tuple[list[str], str]:
    cmd = [sys.executable, 'manage.py', 'test', *batch['labels'], '--noinput']
    if parallel > 1:
        cmd.append(f'--parallel={parallel}')
    if keepdb:
        cmd.append('--keepdb')
    return cmd, str(BACKEND)


def drop_test_database(container: str, batch_name: str) -> None:
    """强制清理该批的测试库（先断开残留连接，再 DROP），用于模型变更后重建 schema。"""
    test_db = f'test_{database_of(batch_name)}'
    docker(['exec', container, 'psql', '-U', PG_USER, '-d', 'postgres', '-tAc',
            f"select pg_terminate_backend(pid) from pg_stat_activity where datname='{test_db}'"])
    dropped = docker(['exec', container, 'psql', '-U', PG_USER, '-d', 'postgres', '-c',
                      f'DROP DATABASE IF EXISTS "{test_db}"'])
    if dropped.returncode == 0:
        print(f"[db  ] 已清理残留测试库 {test_db}", flush=True)


def docker_command(batch: dict, opts: argparse.Namespace) -> tuple[list[str], str]:
    database = database_of(batch['name'])
    ensure_database(opts.pg_container, database)
    args = [
        'run', '--rm', '--network', 'host',
        '-v', f'{wsl_path(BACKEND)}:/app/backend',
        '-e', f'DATABASE_URL=postgres://{PG_USER}:{PG_PASSWORD}@127.0.0.1:{opts.pg_port}/{database}',
        '-e', 'DJANGO_SETTINGS_MODULE=config.settings.prod',
        '-e', 'DJANGO_SECRET_KEY=uitest-local-test-only',
        '-e', 'ALLOWED_HOSTS=localhost,127.0.0.1',
        '-e', 'RUN_INIT=0',
        # 人工交互类用例（登录态捕获/录制）需要 headed 浏览器：保留容器内 Xvfb（勿设 DISABLE_XVFB），
        # 并显式声明可见桌面，否则 auth_service 会按「无窗口」直接拒绝
        '-e', 'UITEST_HEADED_VISIBLE=1',
        '-w', '/app/backend',
        opts.image,
        'python', 'manage.py', 'test', *batch['labels'], '--noinput',
        # 容器模式固定复用测试库：并发下部分用例残留后台连接，teardown 的 DROP DATABASE 会失败；
        # keepdb 同时省掉每批 20~30s 建库+迁移。模型变更后用 --fresh-db 重建。
        '--keepdb',
    ]
    return docker_prefix() + args, str(REPO)


def run_batch(batch: dict, out_dir: Path, opts: argparse.Namespace) -> dict:
    log_path = out_dir / f"{batch['name']}.log"
    if opts.docker:
        cmd, cwd = docker_command(batch, opts)
    else:
        cmd, cwd = local_command(batch, opts.parallel, opts.keepdb)
    started = time.time()
    with log_path.open('w', encoding='utf-8', errors='replace') as log:
        log.write(f"# {' '.join(cmd)}\n")
        log.flush()
        proc = subprocess.run(cmd, cwd=cwd, stdout=log, stderr=subprocess.STDOUT)
    elapsed = round(time.time() - started, 1)
    text = log_path.read_text(encoding='utf-8', errors='replace')
    match = RAN_RE.search(text)
    return {
        'status': 'ok' if proc.returncode == 0 else 'failed',
        'exit_code': proc.returncode,
        'tests': int(match.group(1)) if match else None,
        'seconds': elapsed,
        'log': str(log_path),
        'labels': batch['labels'],
        'finished_at': datetime.now().isoformat(timespec='seconds'),
    }


# ---------------------------------------------------------------- 汇总


def print_summary(manifest: dict, batches: list[dict], out_dir: Path) -> int:
    lines = ['批次            用例数  状态    耗时(s)  日志']
    total = 0
    failed = []
    for batch in batches:
        entry = manifest.get(batch['name'], {})
        status = entry.get('status', 'pending')
        tests = entry.get('tests')
        if status == 'ok' and tests:
            total += tests
        label = {'ok': 'OK', 'failed': 'FAILED', 'pending': '未跑', 'stale': '待重跑'}.get(status, status)
        if status != 'ok':
            failed.append(batch['name'])
        lines.append(
            f"{batch['name']:<14} {str(tests or '-'):>6}  {label:<6} {str(entry.get('seconds', '-')):>7}  "
            f"{batch['name']}.log")
    lines.append('')
    lines.append(f'通过批次用例合计: {total}')
    lines.append(f'失败/未完成批次: {", ".join(failed) if failed else "无"}')
    lines.append(f'日志目录: {out_dir}')
    if failed:
        lines.append('提示：修好后带 --resume 只补跑失败批次，不必重跑已通过批次。')
    summary = '\n'.join(lines)
    (out_dir / 'summary.txt').write_text(summary + '\n', encoding='utf-8')
    print(summary)
    return 0 if not failed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='后端测试分批跑测器（容器并发 / 本机串行，支持断点续跑）')
    parser.add_argument('--docker', action='store_true',
                        help='在容器里跑（WSL + PostgreSQL；推荐用于全量回归）')
    parser.add_argument('--jobs', type=int, default=1,
                        help='批次并发数（仅 --docker 有意义，默认 1；建议 4）')
    parser.add_argument('--image', default=DEFAULT_IMAGE, help=f'测试镜像（默认 {DEFAULT_IMAGE}）')
    parser.add_argument('--pg-container', default=DEFAULT_PG_CONTAINER, help='测试 PG 容器名')
    parser.add_argument('--pg-port', type=int, default=DEFAULT_PG_PORT, help='测试 PG 宿主端口')
    parser.add_argument('--keepdb', action='store_true',
                        help='本机模式复用测试库（容器模式恒为复用，无需该开关）')
    parser.add_argument('--fresh-db', action='store_true',
                        help='容器模式：跑前强制清理残留测试库（改了模型/迁移后使用）')
    parser.add_argument('--parallel', type=int, default=1,
                        help='单批进程内并行数（默认 1；Windows+SQLite 与 PG 容器内实测均不可用）')
    parser.add_argument('--batch-size', type=int, default=18,
                        help='ui_auto 每批包含的测试模块数（默认 18）')
    parser.add_argument('--out', default=None, help='日志与 manifest 输出目录（默认系统临时目录下的新目录）')
    parser.add_argument('--resume', action='store_true', help='复用已有 manifest，只跑未通过/未跑的批次')
    parser.add_argument('--force', action='store_true', help='忽略已通过状态，强制重跑（可与 --resume 组合）')
    parser.add_argument('--only', default='', help='只跑指定批次（逗号分隔，如 core,ui-auto-03）')
    parser.add_argument('--list', action='store_true', help='只打印分批清单后退出')
    args = parser.parse_args(argv)

    batches = discover_batches(max(1, args.batch_size))
    if args.only:
        wanted = {name.strip() for name in args.only.split(',') if name.strip()}
        unknown = wanted - {b['name'] for b in batches}
        if unknown:
            print(f'未知批次: {", ".join(sorted(unknown))}')
            return 2
        batches = [b for b in batches if b['name'] in wanted]

    if args.list:
        for batch in batches:
            print(f"{batch['name']:<14} {len(batch['labels']):>3} 个模块")
        return 0

    base_dir = Path(os.environ.get('TEMP', '/tmp')) / 'uitest-backend-tests'
    if args.out:
        out_dir = Path(args.out)
    elif args.resume:
        existing = sorted(p for p in base_dir.glob('*') if (p / 'manifest.json').is_file())
        out_dir = existing[-1] if existing else base_dir / datetime.now().strftime('%Y%m%d_%H%M%S')
    else:
        out_dir = base_dir / datetime.now().strftime('%Y%m%d_%H%M%S')
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.docker:
        args.image = ensure_test_image(args.image)
        ensure_pg(args.pg_container, args.pg_port)

    manifest_path = out_dir / 'manifest.json'
    manifest = load_manifest(manifest_path) if args.resume else {}

    pending = []
    print(f'批次 {len(batches)} 个，模式 {"docker" if args.docker else "local"}，'
          f'并发 {args.jobs if args.docker else 1}，输出 {out_dir}')
    if args.parallel > 1:
        print('警告：进程内 --parallel 在本仓库不可用（Windows 挂死 / PG 容器 pickle 崩），'
              '提速请用 --docker --jobs N。', flush=True)
    for batch in batches:
        entry = manifest.get(batch['name'])
        if entry and entry.get('labels') != batch['labels']:
            entry['status'] = 'stale'
        if entry and entry.get('status') == 'ok' and not args.force:
            print(f"[skip] {batch['name']} 已通过（{entry.get('tests')} 例），带 --force 可强制重跑")
            continue
        pending.append(batch)

    if args.docker and args.fresh_db:
        for batch in pending:
            drop_test_database(args.pg_container, batch['name'])

    def worker(batch: dict) -> tuple[str, dict]:
        print(f"[run ] {batch['name']}（{len(batch['labels'])} 模块）…", flush=True)
        result = run_batch(batch, out_dir, args)
        result['labels'] = batch['labels']
        with MANIFEST_LOCK:
            manifest[batch['name']] = result
            save_manifest(manifest_path, manifest)
        print(f"[{result['status']:<6}] {batch['name']} 用例 {result['tests']} 耗时 {result['seconds']}s",
              flush=True)
        if result['status'] != 'ok':
            print(f"        失败日志: {result['log']}（先修该批，带 --resume 续跑）", flush=True)
        return batch['name'], result

    if pending:
        jobs = max(1, args.jobs) if args.docker else 1
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            list(pool.map(worker, pending))

    return print_summary(manifest, batches, out_dir)


if __name__ == '__main__':
    sys.exit(main())
