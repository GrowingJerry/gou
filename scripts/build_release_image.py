import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

REPO_ROOT = Path(__file__).resolve().parents[1]
OFFLINE_SHA256 = '405f658b1600b0964c4b4f2f71a19a3e5639300935ab127d2a36bd8c799af75a'
OFFLINE_IMAGE_TAR = 'uitest-platform-offline-0fc59f0/uitest-platform-images.tar'
AGENT_LAYER = 'blobs/sha256/936ddc4c58760ca2275c1b670c5a7fafc5439dbf737411128304e4e8e5df5ec2'


def _file_sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _read_manifest(path, platform):
    if platform == 'windows-x64':
        with zipfile.ZipFile(path) as package:
            return json.loads(package.read('manifest.json'))
    with tarfile.open(path, 'r:gz') as package:
        members = {member.name: member for member in package.getmembers()}
        member = members.get('manifest.json') or members.get('agent-kylin/manifest.json')
        if member is None:
            raise RuntimeError(f'{path.name} 缺少 manifest.json')
        return json.load(package.extractfile(member))


def _verify_packages(package_root, release):
    verified = []
    for item in release['packages']:
        path = package_root / item['filename']
        if not path.is_file():
            raise RuntimeError(f'发布包缺失：{path.name}')
        digest = _file_sha256(path)
        if digest != item['sha256']:
            raise RuntimeError(f'发布包 SHA-256 与 release.json 不一致：{path.name}')
        manifest = _read_manifest(path, item['platform'])
        if manifest.get('platform') != item['platform']:
            raise RuntimeError(f'发布包平台与 release.json 不一致：{path.name}')
        if manifest.get('build_id') != item['build_id']:
            raise RuntimeError(f'发布包 build_id 与 release.json 不一致：{path.name}')
        if manifest.get('release_status') != 'preview':
            raise RuntimeError(f'发布包不是 preview 状态：{path.name}')
        verified.append({
            'platform': item['platform'],
            'filename': item['filename'],
            'build_id': item['build_id'],
            'sha256': digest,
            'size': path.stat().st_size,
        })
    return {'source_commit': release['source_commit'], 'packages': verified}


def verify_release_packages(root=REPO_ROOT):
    package_root = root / 'agent_packages'
    release = json.loads((package_root / 'release.json').read_text(encoding='utf-8'))
    return _verify_packages(package_root, release)


def _stage_agent_layer(bundle, staged, filenames):
    members = {'app/agent_packages/' + name: name for name in filenames}
    with bundle.open(OFFLINE_IMAGE_TAR) as image, tarfile.open(fileobj=image, mode='r|') as layers:
        for layer in layers:
            if layer.name != AGENT_LAYER or not layer.isreg():
                continue
            with tarfile.open(fileobj=layers.extractfile(layer), mode='r|*') as contents:
                for entry in contents:
                    if entry.name in members and entry.isreg():
                        with (staged / members[entry.name]).open('xb') as output:
                            shutil.copyfileobj(contents.extractfile(entry), output, 1024 * 1024)
            return
    raise ValueError('离线包缺少已登记的 Agent 镜像层')


def _already_installed(path, expected):
    if not path.exists() and not path.is_symlink():
        return False
    if path.is_symlink() or not path.is_file() or _file_sha256(path) != expected:
        raise FileExistsError(f'目标存在且与发布清单不符：{path.name}')
    return True


def install_offline_packages(archive, root=REPO_ROOT):
    directory = root / 'agent_packages'
    release = json.loads((directory / 'release.json').read_text(encoding='utf-8'))
    names = {item['filename'] for item in release['packages']}
    if names != {'agent-windows-x64.zip', 'agent-kylin-v10-arm64.tar.gz'} or len(release['packages']) != 2:
        raise ValueError('发布清单与本版离线包不匹配')
    with archive.open('rb') as source:
        if hashlib.file_digest(source, 'sha256').hexdigest() != OFFLINE_SHA256:
            raise ValueError('离线 ZIP 的 SHA-256 与 0fc59f0 不符')
        source.seek(0)
        pending = [item for item in release['packages']
                   if not _already_installed(directory / item['filename'], item['sha256'])]
        if not pending:
            return _verify_packages(directory, release)
        with TemporaryDirectory(dir=directory) as tmp, zipfile.ZipFile(source) as bundle:
            staged = Path(tmp)
            _stage_agent_layer(bundle, staged, names)
            verified = _verify_packages(staged, release)
            for item in pending:
                name = item['filename']
                try:
                    os.link(staged / name, directory / name)
                except FileExistsError:
                    if not _already_installed(directory / name, item['sha256']):
                        raise
            return verified


def main():
    parser = argparse.ArgumentParser(description='校验已验收 Agent 包并构建自包含发布镜像')
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--install-from', type=Path, metavar='ZIP', help='从 0fc59f0 离线包安装已核验的 Agent 资源')
    action.add_argument('--check-only', action='store_true', help='只校验发布清单和安装包，不构建镜像')
    args = parser.parse_args()
    try:
        result = install_offline_packages(args.install_from) if args.install_from else verify_release_packages()
    except (OSError, RuntimeError, ValueError, KeyError, json.JSONDecodeError,
            zipfile.BadZipFile, tarfile.TarError, EOFError) as exc:
        parser.exit(1, f'Agent 发布预检失败：{exc}\n')
    print(json.dumps(result, ensure_ascii=False))
    if not args.check_only and not args.install_from:
        subprocess.run(['docker', 'compose', 'build', 'web'], cwd=REPO_ROOT, check=True)


if __name__ == '__main__':
    main()
