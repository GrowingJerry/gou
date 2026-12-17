import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CLIENT_ROOT = REPO_ROOT / 'backend/client_runtime'
DIRECT_PACKAGES = (
    'playwright', 'requests', 'websockets', 'openpyxl', 'Levenshtein', 'psutil',
    'greenlet', 'pyee', 'typing_extensions.py', 'certifi', 'charset_normalizer',
    'idna', 'urllib3', 'et_xmlfile', 'rapidfuzz',
)
DISTRIBUTIONS = (
    'playwright', 'requests', 'websockets', 'openpyxl', 'python-Levenshtein', 'psutil',
    'greenlet', 'pyee', 'typing_extensions', 'certifi', 'charset_normalizer', 'idna',
    'urllib3', 'et_xmlfile', 'rapidfuzz',
)
ENTRYPOINT = (
    'try:\n'
    '    from .agent_runtime.cli import main\n'
    'except ImportError:\n'
    '    from agent_runtime.cli import main\n\n\n'
)
START_AGENT = (
    '@echo off\r\n'
    'setlocal\r\n'
    'set "AGENT_ROOT=%~dp0"\r\n'
    'set "PYTHONHOME=%AGENT_ROOT%runtime\\python"\r\n'
    'set "PYTHONPATH=%AGENT_ROOT%agent;%AGENT_ROOT%runtime\\site-packages"\r\n'
    'set "PYTHONNOUSERSITE=1"\r\n'
    'set "PYTHONUTF8=1"\r\n'
    'set "PLAYWRIGHT_BROWSERS_PATH=%AGENT_ROOT%chromium"\r\n'
    '"%AGENT_ROOT%runtime\\python\\python.exe" "%AGENT_ROOT%selfcheck.py"\r\n'
    'if errorlevel 1 exit /b 1\r\n'
    '"%AGENT_ROOT%runtime\\python\\python.exe" "%AGENT_ROOT%agent\\agent_main.py" %*\r\n'
)
SELFCHECK = '''import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.environ['PYTHONHOME'] = str(ROOT / 'runtime/python')
os.environ['PYTHONPATH'] = str(ROOT / 'agent') + os.pathsep + str(ROOT / 'runtime/site-packages')
os.environ['PYTHONNOUSERSITE'] = '1'
os.environ['PLAYWRIGHT_BROWSERS_PATH'] = str(ROOT / 'chromium')
sys.path.insert(0, str(ROOT / 'runtime/site-packages'))
DLL_DIRECTORIES = []
if hasattr(os, 'add_dll_directory'):
    for relative in ('runtime/python', 'runtime/site-packages',
                     'runtime/site-packages/levenshtein.libs',
                     'runtime/site-packages/rapidfuzz.libs'):
        DLL_DIRECTORIES.append(os.add_dll_directory(str(ROOT / relative)))

try:
    manifest = json.loads((ROOT / 'manifest.json').read_text(encoding='utf-8'))
    for relative in manifest['critical_files']:
        path = ROOT / relative
        if not path.is_file():
            raise RuntimeError(f'缺少必要文件：{relative}')
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != manifest['sha256'][relative]:
            raise RuntimeError(f'文件校验失败：{relative}')
    for name in ('playwright', 'requests', 'websockets', 'openpyxl', 'Levenshtein', 'psutil'):
        __import__(name)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p, tempfile.TemporaryDirectory(prefix='agent-selfcheck-') as temp_dir:
        browser = p.chromium.launch(headless=False)
        try:
            page = browser.new_page()
            page.goto('data:text/html,<title>Agent Selfcheck</title><h1>OK</h1>')
            if page.title() != 'Agent Selfcheck' or page.evaluate('1 + 2') != 3:
                raise RuntimeError('Chromium 页面自检结果不正确')
            for attempt in range(3):
                try:
                    page.screenshot(path=str(Path(temp_dir) / 'selfcheck.png'))
                    break
                except Exception:
                    if attempt == 2:
                        raise
                    print('截图捕获失败，正在重试...')
        finally:
            browser.close()
except Exception as exc:
    print(f'[AGENT_ENV_FAILED] Agent 环境自检失败：{exc}')
    print('请重新解压完整包，确认未缺少文件，并检查 Windows 桌面和系统运行库；不要执行 pip 或 playwright install。')
    raise SystemExit(1)
print('Agent 环境自检通过：私有 Python、关键依赖和 Chromium 可用。')
'''
USAGE = r'''Windows x64 Agent 使用手册
========================

一、这个 Agent 是做什么的
------------------------
Agent 安装在你的 Windows 电脑上，负责打开本机 Chromium 浏览器，
接收测试平台下发的录制、拾取和回放任务。测试项目、用例、步骤和报告仍保存在平台。

本包已经包含：
  私有 Python、所需依赖、Chromium、Agent 程序和启动自检。
不需要安装 Python、pip、Playwright，也不要执行以下命令：
  pip install ...
  playwright install ...

当前验证环境：Windows 11 x64。Windows 10 尚未完成独立真机验收。


二、使用前需要准备什么
------------------------
1. 一台可访问测试平台的 Windows x64 电脑，并已登录桌面。
2. 平台地址能被本机访问，例如 http://192.168.1.66:8000。
   - 平台和 Agent 在同一台电脑：可用 http://localhost:8000。
   - Agent 在其他电脑：填写平台所在电脑的局域网 IP，不要写 localhost。
3. 一个你有权访问的平台项目，以及该项目的登录账号。
4. 如果目标网站使用自签 HTTPS 证书，先在项目设置中开启“HTTPS 证书放行”。

安装和启动都不需要访问外网，但必须能访问测试平台。


三、下载并完整解压
------------------------
1. 登录平台，进入你的项目。
2. 点击“Agent”→“Agent 下载”，选择“Windows x64”。
3. 下载 agent-windows-x64.zip 后，右键“全部解压”。
4. 解压到你有读写权限的位置，例如 D:\agent-windows-x64。
   不要只解压 start_agent.cmd，也不要只复制部分文件。
   不建议放在 C:\Windows、C:\Program Files 等需要管理员权限的目录。

解压后应直接看到以下结构：
  start_agent.cmd       启动器，双击命令行执行
  selfcheck.py          环境自检程序
  manifest.json         包版本和关键文件校验信息
  使用说明.txt          本手册
  runtime\             私有 Python 和依赖
  chromium\            内置浏览器
  agent\               Agent 程序和录制脚本

“直接看到”是指进入解压后的第一层目录就能看到它们，不要多套一层目录。

平台页面操作顺序（照着点）
------------------------
1. 在浏览器打开平台地址，使用平台账号登录。
2. 进入你的项目，点击顶部“Agent”，再点二级菜单“Agent”。
3. 点击“Agent 下载”，选择“Windows x64”，再点击“下载 Agent”。
   这里下载的是免环境 Agent 包，不是项目客户端源码 ZIP。
4. 下载并解压后，回到同一个页面，点击“添加 Agent”：
   - “启动平台”选择 Windows x64；
   - 可填写“名称提示”，例如“办公室电脑”；
   - 点击“复制命令”。
   绑定码只在当前弹窗中显示。关闭后无法再次查看，只能重新生成。
5. 在 Windows 解压目录执行命令后，回到这个页面：
   - 设备出现在列表中；
   - “状态”显示“在线”；
   - 表示可以开始录制或回放。
6. 以后录制时，进入“用例”页面，点击“人工录制”，在执行设备中选择该 Agent。


四、第一次启动：绑定 Agent
------------------------
1. 在平台的项目 Agent 页面点击“添加 Agent”。
2. “启动平台”选择 Windows x64。
3. 可输入便于识别的名称，例如“办公室电脑”，再复制完整启动命令。
4. 在解压后的目录中打开 PowerShell 或 CMD，例如：
     cd /d D:\agent-windows-x64
5. 粘贴平台生成的命令并回车。命令格式如下：
     start_agent.cmd --mode=agent --server=http://平台地址 --bind=一次性绑定码 --name=办公室电脑

参数说明：
  --mode=agent   固定工作模式，按平台命令原样执行即可。
  --server       平台地址，必须包含 http:// 或 http(s):// 和实际端口。
  --bind         平台生成的一次性绑定码，30 分钟内有效且只能使用一次。
  --name         本机在平台中显示的名称，同项目内不能重复。

启动器会先做环境自检：
  - 检查私有 Python、关键依赖和关键文件哈希；
  - 启动一次 Chromium，验证页面、JavaScript 和截图；
  - 自检用的浏览器窗口可能短暂出现后自动关闭，这是正常现象。
看到“Agent 环境自检通过”后，Agent 才会继续绑定并连接平台。
平台 Agent 列表出现你的设备且状态为“在线”，说明绑定成功。


五、以后再次启动
------------------------
第一次绑定成功后，本地会保存 Agent 凭据：
  用户主目录\.uitest\agent_token
该文件包含敏感凭据，不要转发、分享或上传到公开位置。
凭据有效期为 90 天；失效或被吊销后，需要重新执行首次绑定命令。

以后在同一台电脑启动，不需要 --bind：
  start_agent.cmd --mode=agent --server=http://平台地址 --name=办公室电脑

服务器地址和 Agent 名称仍需要填写。不要复制其他电脑的 agent_token 文件混用。
如果更换了名称，平台会把它作为另一台 Agent 处理，避免同名冲突。


六、日常使用与停止
------------------------
1. Agent 保持命令行窗口打开，平台即可给它分配录制、拾取或回放任务。
2. 任务需要浏览器时，Agent 会在本机桌面打开 Chromium；请保持桌面已解锁。
3. 不要同时运行多个同名 Agent，否则可能互相挤下线或产生名称冲突。
4. 需要停止 Agent 时，在命令行窗口按 Ctrl+C，等待清理完成后退出。
5. 不需要 Agent 长期运行时，可以停止；下次按“第五部分”的命令重新启动即可。


七、离线环境说明
------------------------
完整解压后，以下操作都不需要访问外网：
  启动自检、启动 Agent、使用内置 Chromium、执行平台下发的任务。

但以下连接必须可用：
  Agent → 测试平台地址（HTTP 和 WebSocket）。
  Agent → 被测网站地址。

“不需要外网”不等于“不需要网络”。平台不可达时，绑定和任务都无法进行。


八、常见问题处理
------------------------
1. 提示“绑定码无效、已使用或已过期”
   回到平台“添加 Agent”，重新生成命令。旧绑定码不能重复使用。

2. 提示“Agent 名称已存在”
   换一个新的名称，或使用平台允许的方式重新绑定原设备，不要强行启动第二个同名实例。

3. 一直无法连接平台
   检查 --server 是否写错、平台是否启动、端口是否放行、公司代理或防火墙是否拦截。
   在其他电脑上运行时，不要使用 localhost 或 127.0.0.1 作为平台地址。

4. 提示“Agent 环境自检失败”
   先确认完整解压，没有移动 runtime、chromium 或 agent 目录。
   保持 Windows 桌面已登录并解锁，然后重新执行 start_agent.cmd。
   可在本目录单独运行自检定位：
     runtime\python\python.exe selfcheck.py
   不要通过 pip 或 playwright install 补环境，本包不需要这些操作。

5. 页面没有一直打开浏览器
   自检浏览器只会短暂出现。真正录制或回放时才会按任务需要打开浏览器，这是正常行为。

6. 浏览器闪退或截图失败
   先重新运行自检。启动器会对截图失败做有限重试；仍失败时，检查桌面会话、
   显卡驱动、远程桌面限制和系统运行库，不要删除包内文件后重试。

7. HTTPS 证书错误
   在平台项目设置中开启“HTTPS 证书放行”，再重新执行任务。

8. 想查看包版本
   打开 manifest.json，可查看 agent_version、build_id、Chromium 版本和关键文件校验值。


九、安全注意事项
------------------------
- 安装包本身不包含项目 Token、登录态或一次性绑定码。
- 平台生成的绑定命令含明文绑定码，只发给需要在目标电脑上执行的人。
- 不要分享 agent_token、storage_state、密码、认证请求头或包含这些内容的日志。
- 换电脑使用时，重新从平台下载完整包并绑定，不要复制旧电脑凭据。
'''


def _copy_package_files(site_packages, target):
    for name in DIRECT_PACKAGES:
        source = site_packages / name
        if source.is_dir():
            shutil.copytree(source, target / name)
        elif source.exists():
            shutil.copy2(source, target / name)
        else:
            raise RuntimeError(f'缺少客户端依赖：{name}')
    for distribution in DISTRIBUTIONS:
        dist = metadata.distribution(distribution)
        info = Path(dist._path)
        if info.is_dir():
            shutil.copytree(info, target / info.name)
    for source in site_packages.glob('*.libs'):
        shutil.copytree(source, target / source.name)
    for source in site_packages.glob('msvcp140-*.dll'):
        shutil.copy2(source, target / source.name)


def _git_revision():
    return subprocess.check_output(
        ['git', 'rev-parse', 'HEAD'], cwd=REPO_ROOT, text=True).strip()


def build_windows_x64(output_root):
    if os.name != 'nt' or platform.machine().lower() not in ('amd64', 'x86_64'):
        raise RuntimeError('Windows x64 包必须在 Windows x64 上原生构建')
    import playwright

    output_root.mkdir(parents=True, exist_ok=True)
    revision = _git_revision()
    build_id = 'windows-x64-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + revision[:12]
    with tempfile.TemporaryDirectory(prefix='agent-windows-x64-') as temp_dir:
        root = Path(temp_dir) / 'agent-windows-x64'
        for relative in ('runtime/python', 'runtime/site-packages', 'agent'):
            (root / relative).mkdir(parents=True)
        shutil.copytree(
            sys.base_prefix, root / 'runtime/python', dirs_exist_ok=True,
            ignore=shutil.ignore_patterns('site-packages', '__pycache__', '*.pyc'))
        site_packages = Path(sys.prefix) / 'Lib/site-packages'
        _copy_package_files(site_packages, root / 'runtime/site-packages')
        for source in (Path(os.environ['SystemRoot']) / 'System32').glob('msvcp140*.dll'):
            shutil.copy2(source, root / 'runtime/python' / source.name)

        shutil.copytree(CLIENT_ROOT / 'agent_runtime', root / 'agent/agent_runtime',
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        shutil.copytree(
            CLIENT_ROOT / 'public', root / 'agent/public',
            ignore=shutil.ignore_patterns(
                'tests', '__pycache__', 'reports', '.step_labels_cache.json', '*.pyc'))
        shutil.copy2(CLIENT_ROOT / 'requirements-client.txt', root / 'agent/requirements-client.txt')
        (root / 'agent/agent_main.py').write_text(
            ENTRYPOINT + "if __name__ == '__main__':\n    raise SystemExit(main())\n", encoding='utf-8')
        (root / 'agent/__main__.py').write_text(
            ENTRYPOINT + 'raise SystemExit(main())\n', encoding='utf-8')

        browser_data = json.loads(
            (Path(playwright.__file__).parent / 'driver/package/browsers.json').read_text(encoding='utf-8'))
        chromium = next(item for item in browser_data['browsers'] if item['name'] == 'chromium')
        chromium_revision = f"chromium-{chromium['revision']}"
        browser_cache = Path(os.environ.get(
            'PLAYWRIGHT_BROWSERS_PATH', Path.home() / 'AppData/Local/ms-playwright'))
        executable = browser_cache / chromium_revision / 'chrome-win64/chrome.exe'
        if not executable.is_file():
            raise RuntimeError(f'构建机缺少匹配 Chromium：{executable}')
        shutil.copytree(executable.parent.parent, root / 'chromium' / chromium_revision)

        (root / 'start_agent.cmd').write_text(START_AGENT, encoding='utf-8', newline='')
        (root / 'selfcheck.py').write_text(
            'import hashlib\n' + SELFCHECK, encoding='utf-8')
        (root / '使用说明.txt').write_text(USAGE, encoding='utf-8')
        dependencies = {name: metadata.version(name) for name in DISTRIBUTIONS}
        manifest = {
            'agent_version': '1.0.0-preview.1',
            'build_id': build_id,
            'protocol_version': 'agent-v1',
            'capabilities': ['record', 'pick', 'capture', 'pre_chain'],
            'platform': 'windows-x64',
            'release_status': 'preview',
            'validated_os': ['Windows 11 x64'],
            'desktop_required': True,
            'source_revision': revision,
            'python': platform.python_version(),
            'playwright': metadata.version('playwright'),
            'chromium_revision': chromium_revision,
            'dependencies': dependencies,
            'critical_files': [
                'runtime/python/python.exe',
                f'chromium/{chromium_revision}/chrome-win64/chrome.exe',
                'agent/agent_main.py',
                'agent/public/recorder.js',
                'agent/public/selector_chain.js',
                'agent/public/repicker.js',
            ],
            'credentials': 'not included',
        }
        manifest['sha256'] = {
            relative: hashlib.sha256((root / relative).read_bytes()).hexdigest()
            for relative in manifest['critical_files']
        }
        (root / 'manifest.json').write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')

        output = output_root / 'agent-windows-x64.zip'
        temporary_output = output.with_suffix('.zip.tmp')
        with zipfile.ZipFile(temporary_output, 'w', zipfile.ZIP_DEFLATED, allowZip64=True) as package:
            for path in sorted(root.rglob('*')):
                if path.is_file() and '__pycache__' not in path.parts and path.suffix != '.pyc':
                    package.write(path, path.relative_to(root))
        temporary_output.replace(output)
    return output


def main():
    parser = argparse.ArgumentParser(description='原生构建免 Python 的 Windows x64 Agent 预研包')
    parser.add_argument('--output', type=Path, default=REPO_ROOT / 'agent_packages')
    args = parser.parse_args()
    output = build_windows_x64(args.output.resolve())
    print(json.dumps({'package': str(output), 'size': output.stat().st_size}, ensure_ascii=False))


if __name__ == '__main__':
    main()
