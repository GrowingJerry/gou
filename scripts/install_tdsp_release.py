"""验证指定的 TDSP 发布包；传入新目录时才安装，不启动服务或迁移业务库。"""
import argparse
import hashlib
import json
import os
import shutil
import zipfile
from contextlib import suppress
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

ARCHIVE_ROOT = 'TDSP-2.0.0-基础模板-20261202'
ARCHIVE_SHA256 = 'dbb1166400329583f5e1eeeaa04221b8a55a3e73f7e9e6af887c961fc10c4e05'


def import_release(package, destination):
    """先验证同一文件句柄的整包指纹及完整清单；不合并目录，也不替换已存在的数据库。"""
    with package.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != ARCHIVE_SHA256:
            raise ValueError('ZIP SHA-256 与本次验收版本不一致')
        stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            files = {}
            for entry in archive.infolist():
                path = PurePosixPath(entry.filename)
                if (len(path.parts) < 2 or path.parts[0] != ARCHIVE_ROOT or '..' in path.parts
                        or '\\' in entry.filename or ':' in entry.filename or entry.is_dir()):
                    raise ValueError('ZIP 目录结构与本版不符')
                name = path.relative_to(ARCHIVE_ROOT).as_posix()
                if name in files:
                    raise ValueError(f'ZIP 中存在重复文件：{name}')
                files[name] = entry
            checks = json.loads(archive.read(files['文件校验.json']))
            if set(checks) != files.keys() - {'文件校验.json'}:
                raise ValueError('文件校验清单不完整')
            for name, expected in checks.items():
                with archive.open(files[name]) as member:
                    if hashlib.file_digest(member, 'sha256').hexdigest() != expected:
                        raise ValueError(f'文件 SHA-256 不匹配：{name}')
            if destination is not None:
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists() or destination.is_symlink():
                    raise FileExistsError(f'目标已存在，不覆盖：{destination}')
                with TemporaryDirectory(dir=destination.parent) as tmp:
                    staged = Path(tmp) / 'release'
                    for name, entry in files.items():
                        out = staged / name
                        out.parent.mkdir(parents=True, exist_ok=True)
                        with archive.open(entry) as member, out.open('xb') as target:
                            shutil.copyfileobj(member, target)
                    (staged / 'start.sh').chmod(0o755)
                    if os.name == 'nt':
                        staged.rename(destination)  # Windows 的 rename 不替换已有目标。
                    else:
                        # POSIX rename 可替换空目录，先独占目的名称，只替换本次预留的空目录。
                        destination.mkdir()
                        try:
                            staged.replace(destination)
                        except OSError:
                            with suppress(OSError):
                                destination.rmdir()  # 已产生其他文件时不递归删除。
                            raise
            return len(files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('zip', type=Path)
    parser.add_argument('--dest', type=Path, help='仅接受尚不存在的新目录；省略时只校验')
    args = parser.parse_args()
    try:
        count = import_release(args.zip, args.dest)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        parser.exit(1, f'TDSP：{exc}\n')
    print(f'已核验 {count} 个发布文件。' + (f' 已安装到 {args.dest}。' if args.dest else ' 未写入文件。'))


if __name__ == '__main__':
    main()
