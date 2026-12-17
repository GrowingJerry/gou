import hashlib
import io
import json
import tarfile
import zipfile

import pytest

from ..build_release_image import verify_release_packages


def _write_release(root, platform='windows-x64'):
    package_root = root / 'agent_packages'
    package_root.mkdir(parents=True)
    filename = 'agent.zip' if platform == 'windows-x64' else 'agent.tar.gz'
    path = package_root / filename
    manifest = {
        'platform': platform,
        'build_id': f'{platform}-test',
        'release_status': 'preview',
    }
    if platform == 'windows-x64':
        with zipfile.ZipFile(path, 'w') as package:
            package.writestr('manifest.json', json.dumps(manifest))
    else:
        with tarfile.open(path, 'w:gz') as package:
            payload = json.dumps(manifest).encode('utf-8')
            member = tarfile.TarInfo('agent-kylin/manifest.json')
            member.size = len(payload)
            package.addfile(member, io.BytesIO(payload))
    release = {
        'source_commit': 'a' * 40,
        'packages': [{
            'platform': platform,
            'filename': filename,
            'build_id': manifest['build_id'],
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'validated_os': ['test-os'],
        }],
    }
    (package_root / 'release.json').write_text(json.dumps(release), encoding='utf-8')
    return path


def test_verify_windows_package(tmp_path):
    _write_release(tmp_path)

    result = verify_release_packages(tmp_path)

    assert result['source_commit'] == 'a' * 40
    assert result['packages'][0]['platform'] == 'windows-x64'
    assert result['packages'][0]['build_id'] == 'windows-x64-test'


def test_verify_kylin_package(tmp_path):
    _write_release(tmp_path, platform='kylin-v10-arm64')

    result = verify_release_packages(tmp_path)

    assert result['packages'][0]['platform'] == 'kylin-v10-arm64'
    assert result['packages'][0]['build_id'] == 'kylin-v10-arm64-test'


def test_missing_package_is_rejected(tmp_path):
    path = _write_release(tmp_path)
    path.unlink()

    with pytest.raises(RuntimeError, match='发布包缺失'):
        verify_release_packages(tmp_path)


def test_hash_mismatch_is_rejected(tmp_path):
    path = _write_release(tmp_path)
    with zipfile.ZipFile(path, 'a') as package:
        package.writestr('extra.txt', 'changed')

    with pytest.raises(RuntimeError, match='SHA-256'):
        verify_release_packages(tmp_path)
