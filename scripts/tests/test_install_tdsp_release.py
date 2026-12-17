import hashlib
import json
import zipfile

import pytest

from scripts import install_tdsp_release as tdsp


def sample_package(tmp_path, monkeypatch, *, file_digest=None):
    package = tmp_path / 'release.zip'
    meta = {'application': '2.0.0', 'buildId': '20261129-165705-272'}
    files = {'版本信息.json': json.dumps(meta).encode(), 'tdsp.jar': b'qa-only',
             'data-v2/tdsp.mv.db': b'clean seed', 'start.sh': b'#!/bin/sh\n'}
    checks = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    if file_digest:
        checks['tdsp.jar'] = file_digest
    files['文件校验.json'] = json.dumps(checks).encode()
    with zipfile.ZipFile(package, 'w') as archive:
        for name, data in files.items():
            archive.writestr(f'{tdsp.ARCHIVE_ROOT}/{name}', data)
    monkeypatch.setattr(tdsp, 'ARCHIVE_SHA256', hashlib.sha256(package.read_bytes()).hexdigest())
    return package, files


def test_verify_then_install_exact_contents(tmp_path, monkeypatch):
    package, files = sample_package(tmp_path, monkeypatch)
    target = tmp_path / 'install'
    assert tdsp.import_release(package, None) == len(files)
    assert not target.exists()
    assert tdsp.import_release(package, target) == len(files)
    assert {p.relative_to(target).as_posix(): p.read_bytes() for p in target.rglob('*') if p.is_file()} == files


def test_never_overwrites_existing_business_data(tmp_path, monkeypatch):
    package, _ = sample_package(tmp_path, monkeypatch)
    target = tmp_path / 'existing'
    database = target / 'data-v2' / 'tdsp.mv.db'
    database.parent.mkdir(parents=True)
    database.write_bytes(b'project edited after installation')
    with pytest.raises(FileExistsError):
        tdsp.import_release(package, target)
    assert database.read_bytes() == b'project edited after installation'
    assert not (target / 'tdsp.jar').exists()


def test_rejects_different_archive_before_writing(tmp_path, monkeypatch):
    package, _ = sample_package(tmp_path, monkeypatch)
    with package.open('ab') as stream:
        stream.write(b'other release')
    with pytest.raises(ValueError, match='ZIP'):
        tdsp.import_release(package, tmp_path / 'install')
    assert not (tmp_path / 'install').exists()


def test_invalid_member_checksum_leaves_no_install(tmp_path, monkeypatch):
    package, _ = sample_package(tmp_path, monkeypatch, file_digest='0' * 64)
    with pytest.raises(ValueError, match='tdsp.jar'):
        tdsp.import_release(package, tmp_path / 'install')
    assert not (tmp_path / 'install').exists()


def test_write_failure_leaves_no_partial_release(tmp_path, monkeypatch):
    package, _ = sample_package(tmp_path, monkeypatch)
    target = tmp_path / 'install'

    def fail_copy(_, output):
        output.write(b'incomplete')
        raise OSError('disk full')

    monkeypatch.setattr(tdsp.shutil, 'copyfileobj', fail_copy)
    with pytest.raises(OSError, match='disk full'):
        tdsp.import_release(package, target)
    assert not target.exists()


def test_concurrent_empty_destination_is_not_replaced(tmp_path, monkeypatch):
    package, _ = sample_package(tmp_path, monkeypatch)
    target = tmp_path / 'install'
    mkdir, rename = tdsp.Path.mkdir, tdsp.Path.rename

    def concurrent_mkdir(path, *args, **kwargs):
        if path == target and not path.exists():
            mkdir(target)
        return mkdir(path, *args, **kwargs)

    def concurrent_rename(path, dest):
        if dest == target and not dest.exists():
            mkdir(target)
        return rename(path, dest)

    monkeypatch.setattr(tdsp.Path, 'mkdir', concurrent_mkdir)
    monkeypatch.setattr(tdsp.Path, 'rename', concurrent_rename)
    with pytest.raises(FileExistsError):
        tdsp.import_release(package, target)
    assert list(target.iterdir()) == []
