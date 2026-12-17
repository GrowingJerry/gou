import hashlib
import io
import json
import tarfile
import zipfile
from pathlib import Path

import pytest

from .. import build_release_image as release


FILENAMES = {'windows-x64': 'agent-windows-x64.zip', 'kylin-v10-arm64': 'agent-kylin-v10-arm64.tar.gz'}


def tar_bytes(files, mode='w'):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode=mode) as tar:
        for name, value in files:
            member = tarfile.TarInfo(name)
            member.size = len(value)
            tar.addfile(member, io.BytesIO(value))
    return data.getvalue()


def make_bundle(root, monkeypatch, *, omit=None, corrupt=None):
    directory = root / 'agent_packages'
    directory.mkdir()
    packages, members = [], [('app/backend/unrelated.txt', b'not a package')]
    for platform, filename in FILENAMES.items():
        manifest = {'platform': platform, 'build_id': platform + '-test', 'release_status': 'preview'}
        encoded = json.dumps(manifest).encode()
        if platform == 'windows-x64':
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, 'w') as package:
                package.writestr('manifest.json', encoded)
            payload = buffer.getvalue()
        else:
            payload = tar_bytes([('agent-kylin/manifest.json', encoded)], 'w:gz')
        packages.append(dict(platform=platform, filename=filename, build_id=manifest['build_id'],
                             sha256=hashlib.sha256(payload).hexdigest()))
        if platform != omit:
            members.append(('app/agent_packages/' + filename, b'damaged' if platform == corrupt else payload))
    (directory / 'release.json').write_text(json.dumps(dict(source_commit='a' * 40, packages=packages)))
    archive = root / 'offline.zip'
    with zipfile.ZipFile(archive, 'w') as bundle:
        bundle.writestr(release.OFFLINE_IMAGE_TAR, tar_bytes([(release.AGENT_LAYER, tar_bytes(members))]))
    monkeypatch.setattr(release, 'OFFLINE_SHA256', hashlib.sha256(archive.read_bytes()).hexdigest())
    return archive, directory


def test_installs_only_verified_packages_and_can_be_repeated(tmp_path, monkeypatch):
    archive, directory = make_bundle(tmp_path, monkeypatch)
    first = release.install_offline_packages(archive, tmp_path)
    stamps = {p.name: p.stat().st_mtime_ns for p in directory.iterdir()}
    assert first == release.verify_release_packages(tmp_path) == release.install_offline_packages(archive, tmp_path)
    assert set(stamps) == {'release.json', *FILENAMES.values()}
    assert stamps == {p.name: p.stat().st_mtime_ns for p in directory.iterdir()}
    assert not (tmp_path / 'backend').exists()


@pytest.mark.parametrize('options', [{'omit': 'kylin-v10-arm64'}, {'corrupt': 'windows-x64'}])
def test_rejects_incomplete_or_damaged_pair_before_install(tmp_path, monkeypatch, options):
    archive, directory = make_bundle(tmp_path, monkeypatch, **options)
    with pytest.raises((ValueError, RuntimeError)):
        release.install_offline_packages(archive, tmp_path)
    assert [p.name for p in directory.iterdir()] == ['release.json']


def test_rejects_other_archive(tmp_path, monkeypatch):
    archive, directory = make_bundle(tmp_path, monkeypatch)
    archive.write_bytes(archive.read_bytes() + b'different bundle')
    with pytest.raises(ValueError, match='SHA-256'):
        release.install_offline_packages(archive, tmp_path)
    assert [p.name for p in directory.iterdir()] == ['release.json']


def test_conflicting_file_is_preserved_without_installing_the_other_package(tmp_path, monkeypatch):
    archive, directory = make_bundle(tmp_path, monkeypatch)
    existing = directory / FILENAMES['kylin-v10-arm64']
    existing.write_bytes(b'existing installation')
    with pytest.raises(FileExistsError):
        release.install_offline_packages(archive, tmp_path)
    assert existing.read_bytes() == b'existing installation'
    assert not (directory / FILENAMES['windows-x64']).exists()


def test_conflict_appearing_during_preflight_is_not_reported_as_verified(tmp_path, monkeypatch):
    archive, directory = make_bundle(tmp_path, monkeypatch)
    dest = directory / FILENAMES['windows-x64']
    original = Path.exists

    def appears_after_lookup(path):
        present = original(path)
        if path == dest and not present:
            dest.write_bytes(b'other installation')
        return present

    monkeypatch.setattr(Path, 'exists', appears_after_lookup)
    with pytest.raises(FileExistsError, match=dest.name):
        release.install_offline_packages(archive, tmp_path)
    assert dest.read_bytes() == b'other installation'
