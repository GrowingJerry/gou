#!/bin/sh
set -eu

usage() {
  cat <<'EOF'
用法：
  build_kylin_agent_package.sh -c CLIENT_RUNTIME_DIR -o OUTPUT.tar.gz [选项]

必填：
  -c  client_runtime 源码目录
  -o  输出 agent-kylin-v10-arm64.tar.gz 路径

可选：
  -r  已有私有运行时目录（含 python/ 与 site-packages/）
  -b  已有 Chromium 目录（含 chrome-linux/chrome）
  -w  构建工作目录，默认 $PWD/.agent-build/kylin-v10-arm64

环境变量：
  AGENT_WHEELS_DIR  离线 wheel 目录；设置后 pip 使用 --no-index
EOF
}

CLIENT_DIR=
OUTPUT=
RUNTIME_INPUT=
CHROMIUM_INPUT=
WORK_DIR="$PWD/.agent-build/kylin-v10-arm64"
while getopts "c:o:r:b:w:h" opt; do
  case "$opt" in
    c) CLIENT_DIR=$OPTARG ;;
    o) OUTPUT=$OPTARG ;;
    r) RUNTIME_INPUT=$OPTARG ;;
    b) CHROMIUM_INPUT=$OPTARG ;;
    w) WORK_DIR=$OPTARG ;;
    h) usage; exit 0 ;;
    *) usage; exit 2 ;;
  esac
done
[ -n "$CLIENT_DIR" ] && [ -n "$OUTPUT" ] || { usage; exit 2; }
[ "$(uname -s)" = Linux ] || { echo '必须在 Linux 上原生构建' >&2; exit 1; }
[ "$(uname -m)" = aarch64 ] || { echo '必须在麒麟 ARM64/aarch64 上原生构建' >&2; exit 1; }
CLIENT_DIR=$(CDPATH= cd -- "$CLIENT_DIR" && pwd)
[ -f "$CLIENT_DIR/requirements-client.txt" ] || { echo 'client_runtime 目录无效' >&2; exit 1; }
mkdir -p "$WORK_DIR"
WORK_DIR=$(CDPATH= cd -- "$WORK_DIR" && pwd)
RUNTIME_DIR=${RUNTIME_INPUT:-$WORK_DIR/runtime}
CHROMIUM_DIR=${CHROMIUM_INPUT:-$WORK_DIR/chromium/chromium-1234}

if [ ! -f "$RUNTIME_DIR/python/bin/python3" ]; then
  mkdir -p "$WORK_DIR/downloads" "$RUNTIME_DIR"
  if [ ! -f "$WORK_DIR/downloads/Python-3.13.9.tgz" ]; then
    curl -L --fail --retry 3 -o "$WORK_DIR/downloads/Python-3.13.9.tgz" \
      'https://mirrors.huaweicloud.com/python/3.13.9/Python-3.13.9.tgz'
  fi
  if [ ! -d "$WORK_DIR/Python-3.13.9" ]; then
    tar -xzf "$WORK_DIR/downloads/Python-3.13.9.tgz" -C "$WORK_DIR"
  fi
  cd "$WORK_DIR/Python-3.13.9"
  ./configure --prefix="$RUNTIME_DIR/python" --with-ensurepip=install
  make -j2
  make install
fi

if [ ! -f "$CHROMIUM_DIR/chrome-linux/chrome" ]; then
  mkdir -p "$WORK_DIR/downloads" "$CHROMIUM_DIR"
  if [ ! -f "$WORK_DIR/downloads/chromium.zip" ]; then
    curl -L --fail --retry 3 -o "$WORK_DIR/downloads/chromium.zip" \
      'https://cdn.playwright.dev/dbazure/download/playwright/builds/chromium/1234/chromium-linux-arm64.zip'
  fi
  unzip -q "$WORK_DIR/downloads/chromium.zip" -d "$CHROMIUM_DIR"
fi

if [ ! -d "$RUNTIME_DIR/site-packages/playwright" ]; then
  chmod +x "$RUNTIME_DIR/python/bin/python3"
  if [ -n "${AGENT_WHEELS_DIR:-}" ]; then
    "$RUNTIME_DIR/python/bin/python3" -m pip install --no-index \
      --find-links "$AGENT_WHEELS_DIR" --target "$RUNTIME_DIR/site-packages" \
      -r "$CLIENT_DIR/requirements-client.txt"
  else
    "$RUNTIME_DIR/python/bin/python3" -m pip install \
      --target "$RUNTIME_DIR/site-packages" -r "$CLIENT_DIR/requirements-client.txt"
  fi
fi

PACKAGE_DIR="$WORK_DIR/package/agent-kylin"
rm -rf "$PACKAGE_DIR"
mkdir -p "$PACKAGE_DIR/runtime" "$PACKAGE_DIR/chromium" "$PACKAGE_DIR/agent"
cp -a "$RUNTIME_DIR/python" "$PACKAGE_DIR/runtime/"
cp -a "$RUNTIME_DIR/site-packages" "$PACKAGE_DIR/runtime/"
cp -a "$CHROMIUM_DIR" "$PACKAGE_DIR/chromium/chromium-1234"
chmod +x "$PACKAGE_DIR/runtime/python/bin/python3" \
  "$PACKAGE_DIR/runtime/python/bin/python3.13" \
  "$PACKAGE_DIR/runtime/site-packages/playwright/driver/node" \
  "$PACKAGE_DIR/chromium/chromium-1234/chrome-linux/chrome" \
  "$PACKAGE_DIR/chromium/chromium-1234/chrome-linux/chrome_sandbox" \
  "$PACKAGE_DIR/chromium/chromium-1234/chrome-linux/chrome_crashpad_handler"
cp -a "$CLIENT_DIR/agent_runtime" "$PACKAGE_DIR/agent/"
cp -a "$CLIENT_DIR/public" "$PACKAGE_DIR/agent/"
cp "$CLIENT_DIR/requirements-client.txt" "$PACKAGE_DIR/agent/"
rm -rf "$PACKAGE_DIR/agent/public/tests" "$PACKAGE_DIR/agent/public/reports"
find "$PACKAGE_DIR" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$PACKAGE_DIR" -type f -name '*.pyc' -delete
rm -f "$PACKAGE_DIR/agent/public/.step_labels_cache.json"

cat > "$PACKAGE_DIR/agent/agent_main.py" <<'EOF'
from agent_runtime.cli import main


if __name__ == '__main__':
    raise SystemExit(main())
EOF
cat > "$PACKAGE_DIR/agent/__main__.py" <<'EOF'
from agent_runtime.cli import main


raise SystemExit(main())
EOF
cat > "$PACKAGE_DIR/start_agent.sh" <<'EOF'
#!/bin/sh
set -eu
AGENT_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
export PYTHONHOME="$AGENT_ROOT/runtime/python"
export PYTHONPATH="$AGENT_ROOT/agent:$AGENT_ROOT/runtime/site-packages"
export PYTHONNOUSERSITE=1
export PYTHONUTF8=1
export PLAYWRIGHT_BROWSERS_PATH="$AGENT_ROOT/chromium"
export DISPLAY="${DISPLAY:-:0}"
"$AGENT_ROOT/runtime/python/bin/python3" "$AGENT_ROOT/selfcheck.py"
exec "$AGENT_ROOT/runtime/python/bin/python3" "$AGENT_ROOT/agent/agent_main.py" "$@"
EOF
chmod +x "$PACKAGE_DIR/start_agent.sh"
cat > "$PACKAGE_DIR/selfcheck.py" <<'EOF'
import hashlib
import json
import os
import platform
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
manifest = json.loads((ROOT / 'manifest.json').read_text(encoding='utf-8'))
for relative in manifest['critical_files']:
    path = ROOT / relative
    if not path.is_file():
        raise RuntimeError(f'缺少必要文件：{relative}')
    if hashlib.sha256(path.read_bytes()).hexdigest() != manifest['sha256'][relative]:
        raise RuntimeError(f'文件校验失败：{relative}')
sys.path.insert(0, str(ROOT / 'runtime/site-packages'))

from playwright.sync_api import sync_playwright

result = {'python': platform.python_version(), 'architecture': platform.machine(), 'packages': {}}
for name in ('playwright', 'requests', 'websockets', 'openpyxl', 'Levenshtein', 'psutil'):
    __import__(name)
    result['packages'][name] = True

with sync_playwright() as p, tempfile.TemporaryDirectory(prefix='agent-selfcheck-') as temp_dir:
    browser = p.chromium.launch(headless=False)
    try:
        page = browser.new_page()
        page.goto('data:text/html,<title>Kylin ARM64 Agent</title><h1>Kylin ARM64 OK</h1>')
        result['title'] = page.title()
        result['evaluate'] = page.evaluate('1 + 2')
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

print(json.dumps(result, ensure_ascii=False))
EOF
cat > "$PACKAGE_DIR/使用说明.txt" <<'EOF'
麒麟 V10 ARM64 Agent 使用手册
=============================

一、这个 Agent 是做什么的
------------------------
Agent 安装在你的麒麟 ARM64 电脑上，负责打开本机 Chromium 浏览器，
接收测试平台下发的录制、拾取和回放任务。项目、用例、步骤和报告仍保存在平台。

本包已经包含私有 Python、依赖、Chromium、Agent 程序和启动自检。
不需要安装 Python、pip、Playwright，也不要执行：
  pip install ...
  playwright install ...

当前验证环境：麒麟 V10 ARM64，MATE / X11 桌面。
其他 Linux 发行版、CPU 架构或桌面环境不能视为已验证。


二、使用前需要准备什么
------------------------
1. 麒麟 V10 ARM64 电脑，已登录 MATE / X11 图形桌面。
2. 平台地址能被本机访问，例如 http://192.168.1.66:8000。
   - 平台和 Agent 在同一台电脑：可用 http://localhost:8000。
   - Agent 在其他电脑：填写平台所在电脑的 IP，不要写 localhost。
3. 一个你有权访问的平台项目，以及平台登录账号。
4. 如果目标网站使用自签 HTTPS 证书，先在项目设置中开启“HTTPS 证书放行”。

安装和启动不需要访问外网，但必须能访问测试平台。


三、下载并完整解压
------------------------
1. 登录平台，进入项目，点击“Agent”→“Agent 下载”。
2. 选择“麒麟 V10 ARM64”，下载 agent-kylin-v10-arm64.tar.gz。
3. 将文件放到有读写权限的目录，例如 /home/你的用户名/agent-kylin。
4. 在该目录执行：
     tar -xzf agent-kylin-v10-arm64.tar.gz
   不要只解压 start_agent.sh 或只复制部分文件。

解压后应看到：
  start_agent.sh        启动器
  selfcheck.py          环境自检程序
  manifest.json         包版本和关键文件校验信息
  使用说明.txt          本手册
  runtime/             私有 Python 和依赖
  chromium/            内置浏览器
  agent/               Agent 程序和录制脚本

进入 agent-kylin 目录后应直接看到这些内容，不要多套一层目录。

平台页面操作顺序（照着点）
------------------------
1. 在浏览器打开平台地址，使用平台账号登录。
2. 进入你的项目，点击顶部“Agent”，再点二级菜单“Agent”。
3. 点击“Agent 下载”，选择“麒麟 V10 ARM64”，再点击“下载 Agent”。
   这里下载的是免环境 Agent 包，不是项目客户端源码 ZIP。
4. 下载并解压后，回到同一个页面，点击“添加 Agent”：
   - “启动平台”选择“麒麟 V10 ARM64”；
   - 可填写“名称提示”，例如“麒麟录制机”；
   - 点击“复制命令”。
   绑定码只在当前弹窗中显示。关闭后无法再次查看，只能重新生成。
5. 在麒麟终端执行命令后，回到这个页面：
   - 设备出现在列表中；
   - “状态”显示“在线”；
   - 表示可以开始录制或回放。
6. 以后录制时，进入“用例”页面，点击“人工录制”，在执行设备中选择该 Agent。


四、第一次启动：绑定 Agent
------------------------
1. 在平台的项目 Agent 页面点击“添加 Agent”。
2. “启动平台”选择“麒麟 V10 ARM64”。
3. 可输入便于识别的名称，例如“麒麟录制机”，再复制完整启动命令。
4. 在解压后的 agent-kylin 目录中打开终端并执行该命令。格式如下：
     sh start_agent.sh --mode=agent --server=http://平台地址 --bind=一次性绑定码 --name=麒麟录制机

参数说明：
  --mode=agent   固定工作模式，按平台命令原样执行。
  --server       平台地址，必须包含 http:// 或 http(s):// 和实际端口。
  --bind         平台生成的一次性绑定码，30 分钟内有效且只能使用一次。
  --name         本机在平台中显示的名称，同项目内不能重复。

启动器会先做环境自检：
  - 检查私有 Python、关键依赖和关键文件哈希；
  - 启动一次 Chromium，验证页面、JavaScript 和截图；
  - 自检浏览器窗口可能短暂出现后自动关闭，这是正常现象。
看到自检通过的 JSON 输出后，Agent 才会继续绑定并连接平台。
平台 Agent 列表出现设备且状态为“在线”，说明绑定成功。


五、以后再次启动
------------------------
第一次绑定成功后，本地会保存 Agent 凭据：
  用户主目录/.uitest/agent_token
该文件包含敏感凭据，不要转发、分享或上传到公开位置。
凭据有效期为 90 天；失效或被吊销后，需要重新执行首次绑定命令。

以后在同一台电脑启动，不需要 --bind：
  sh start_agent.sh --mode=agent --server=http://平台地址 --name=麒麟录制机

服务器地址和 Agent 名称仍需要填写。不要复制其他电脑的 agent_token 文件混用。
如果更换名称，平台会把它作为另一台 Agent 处理，避免同名冲突。


六、日常使用与停止
------------------------
1. Agent 保持终端窗口打开，平台即可给它分配录制、拾取或回放任务。
2. 任务需要浏览器时，Agent 会在当前 MATE / X11 桌面打开 Chromium。
   请保持桌面已解锁，不要在纯 SSH 无桌面会话中期待浏览器界面。
3. 不要同时运行多个同名 Agent，否则可能互相挤下线或产生名称冲突。
4. 需要停止 Agent 时，在终端按 Ctrl+C，等待清理完成后退出。
5. 不需要长期运行时，可以停止；下次按“第五部分”的命令重新启动即可。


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
   检查 --server 是否写错、平台是否启动、端口是否放行、代理或防火墙是否拦截。
   在其他电脑上运行时，不要使用 localhost 或 127.0.0.1 作为平台地址。

4. 提示“Permission denied”
   先确认完整解压且文件权限未丢失，然后执行：
     chmod +x start_agent.sh
   再按平台命令重新启动。

5. 提示“Agent 环境自检失败”
   确认完整解压，没有移动 runtime、chromium 或 agent 目录。
   保持 MATE / X11 桌面已登录并解锁，然后重新执行 start_agent.sh。
   可在本目录单独运行自检定位：
     runtime/python/bin/python3 selfcheck.py
   不要通过 pip 或 playwright install 补环境，本包不需要这些操作。

6. 页面没有一直打开浏览器
   自检浏览器只会短暂出现。真正录制或回放时才会按任务需要打开浏览器，这是正常行为。

7. 浏览器闪退或截图失败
   先重新运行自检。启动器会对截图失败做有限重试；仍失败时，检查桌面会话、
   显卡驱动、远程桌面限制和系统运行库，不要删除包内文件后重试。

8. HTTPS 证书错误
   在平台项目设置中开启“HTTPS 证书放行”，再重新执行任务。

9. 想查看包版本
   打开 manifest.json，可查看 agent_version、build_id、Chromium 版本和关键文件校验值。


九、安全注意事项
------------------------
- 安装包本身不包含项目 Token、登录态或一次性绑定码。
- 平台生成的绑定命令含明文绑定码，只发给需要在目标电脑上执行的人。
- 不要分享 agent_token、storage_state、密码、认证请求头或包含这些内容的日志。
- 换电脑使用时，重新从平台下载完整包并绑定，不要复制旧电脑凭据。
EOF

SOURCE_REVISION=$(git -C "$CLIENT_DIR" rev-parse HEAD 2>/dev/null || printf 'unknown')
export SOURCE_REVISION
"$PACKAGE_DIR/runtime/python/bin/python3" - "$PACKAGE_DIR" <<'PY'
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

root = Path(sys.argv[1])
critical_files = [
    'runtime/python/bin/python3',
    'chromium/chromium-1234/chrome-linux/chrome',
    'agent/agent_main.py',
    'agent/public/recorder.js',
    'agent/public/selector_chain.js',
    'agent/public/repicker.js',
]
manifest = {
    'agent_version': '1.0.0-preview.1',
    'build_id': 'kylin-v10-arm64-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'),
    'protocol_version': 'agent-v1',
    'capabilities': ['record', 'pick', 'capture', 'pre_chain'],
    'platform': 'kylin-v10-arm64',
    'release_status': 'preview',
    'validated_os': ['Kylin Linux Advanced Server V10 (Lance)'],
    'architecture': 'aarch64',
    'desktop': 'MATE / X11',
    'glibc': '2.28',
    'python': '3.13.9',
    'playwright': '1.62.0',
    'chromium_revision': 'chromium-1234',
    'chromium_version': '151.0.7922.34',
    'source_revision': os.environ['SOURCE_REVISION'],
    'critical_files': critical_files,
    'credentials': 'not included',
}
manifest['sha256'] = {
    relative: hashlib.sha256((root / relative).read_bytes()).hexdigest()
    for relative in critical_files
}
(root / 'manifest.json').write_text(
    json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
PY

mkdir -p "$(dirname "$OUTPUT")"
tar --exclude='agent-kylin/selfcheck.json' --exclude='agent-kylin/selfcheck.png' \
  -czf "$OUTPUT" -C "$WORK_DIR/package" agent-kylin
sha256sum "$OUTPUT"
