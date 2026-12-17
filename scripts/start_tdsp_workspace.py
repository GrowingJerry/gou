"""用测管主题启动已安装的 TDSP 原系统，复用发布包的页面、启动参数及业务数据。"""
import argparse
import hashlib
import os
import subprocess
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory


def write_web_theme(jar, dest):
    styles = Path(__file__).resolve().parents[1] / 'frontend' / 'src' / 'styles'
    css = b'\n'.join((styles / name).read_bytes() for name in (
        'workspace-palette.css', 'tdsp-workspace.css', 'workspace-controls.css',
    ))
    asset = 'workspace-' + hashlib.sha256(css).hexdigest()[:16] + '.css'
    with zipfile.ZipFile(jar) as archive:
        index = archive.read('web/index.html').decode('utf-8')
    if index.count('</head>') != 1:
        raise ValueError('文档助手入口缺少可识别的 head。')
    themed = index.replace('</head>', f'<link rel="stylesheet" href="./{asset}">\n  </head>')
    dest.mkdir()
    (dest / asset).write_bytes(css)
    (dest / 'index.html').write_text(themed, encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('install_dir', type=Path, help='包含原版 tdsp.jar 和启动脚本的安装目录')
    parser.add_argument('--prepare-only', type=Path, metavar='新目录', help='为已有服务生成静态主题目录，随后用 --tdsp.web-dir 加载')
    args, forwarded = parser.parse_known_args()
    install = args.install_dir.resolve()
    if any(arg.startswith('--tdsp.web-dir') for arg in forwarded):
        parser.error('主题启动器会设置 --tdsp.web-dir，请将其他 TDSP 参数直接传入。')
    try:
        if args.prepare_only:
            write_web_theme(install / 'tdsp.jar', args.prepare_only.resolve())
            print('主题目录已生成：', args.prepare_only.resolve())
            return 0
        with TemporaryDirectory(prefix='tdsp-workspace-') as tmp:
            web = Path(tmp) / 'web'
            write_web_theme(install / 'tdsp.jar', web)
            launcher = [str(install / 'start.bat')] if os.name == 'nt' else ['sh', str(install / 'start.sh')]
            return subprocess.run([*launcher, f'--tdsp.web-dir={web}', *forwarded], cwd=install, check=False).returncode
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
        parser.exit(1, f'TDSP：{exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
