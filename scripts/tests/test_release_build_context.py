import os
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]


def test_release_context_only_copies_public_inputs(tmp_path):
    docker = shutil.which('docker')
    if docker is None:
        pytest.skip('需要 Linux Docker 引擎')
    engine = subprocess.run([docker, 'info', '--format', '{{.OSType}}'], capture_output=True, text=True, timeout=20)
    if engine.returncode or engine.stdout.strip() != 'linux':
        pytest.skip('需要 Linux Docker 引擎')

    context = tmp_path / 'context'
    public = {'.env.example.docker', 'backend/requirements.txt', 'agent_packages/release.json',
              'agent_packages/agent-windows-x64.zip', 'agent_packages/agent-kylin-v10-arm64.tar.gz'}
    private = {'.env', 'backend/.env', 'backend/.env.local', 'backend/.env~', 'backend/.env.example.docker',
               'backend/history.sqlite', 'backend/db.sqlite3.bak', 'backend/history.sqlite3-wal',
               'backend/history.sqlite3-shm', 'backend/history.db', 'backend/history.db-journal',
               'agent_packages/uitest-platform-offline-0fc59f0.zip', 'agent_packages/other.zip'}
    for name in public | private:
        target = context / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('synthetic fixture\n', encoding='utf-8')
    (context / 'Dockerfile').write_text('FROM scratch\nCOPY . /\n', encoding='utf-8')
    shutil.copyfile(ROOT / '.dockerignore', context / '.dockerignore')
    output = tmp_path / 'output'
    subprocess.run([docker, 'buildx', 'build', '--network=none', '--output', f'type=local,dest={output}', str(context)],
                   env={**os.environ, 'BUILDX_CONFIG': str(tmp_path / 'buildx')}, check=True, capture_output=True,
                   timeout=90)
    copied = {p.relative_to(output).as_posix() for p in output.rglob('*') if p.is_file()}
    assert copied.isdisjoint(private), copied & private
    assert public <= copied, public - copied
