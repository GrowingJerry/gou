"""US-AGENT-02 真实浏览器验收：headed Chromium + 本地 data URL，不依赖外网。

默认跳过，仅在 RUN_AGENT_BROWSER_INTEGRATION=1 时执行：

    cd backend/client_runtime
    RUN_AGENT_BROWSER_INTEGRATION=1 ../.venv/Scripts/python.exe -m pytest \
        tests/test_agent_browser_real.py -v

覆盖：start 启动带精确会话标签的 headed Chromium；open/click/fill/key_press/
dblclick/contextmenu/scroll 真实动作；断言/拖拽（含终点在 iframe 内）/多标签切换/
iframe 帧链真实动作；recorder.js 经 saveStep 回传真实步骤；默认 evaluate/script
禁用；stop 后 is_active=False 且进程表无标签残留。
"""
import hashlib
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import psutil
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_runtime.browser import BrowserSession  # noqa: E402


pytestmark = pytest.mark.skipif(
    os.environ.get('RUN_AGENT_BROWSER_INTEGRATION') != '1',
    reason='真实浏览器验收默认跳过（需要 headed Chromium；设置 RUN_AGENT_BROWSER_INTEGRATION=1 执行）',
)

STEP_TIMEOUT = 15
PROCESS_TIMEOUT = 15
INPUT_TEXT = 'agent 真实输入'

# iframe 内容单独维护（srcdoc 只允许单引号，避免与属性双引号冲突）：
# 内层按钮验帧链点击、内层放置区验「拖拽终点在 iframe 内」
IFRAME_HTML = """<!doctype html><html><body>
<button id='inner-btn' type='button'>内层按钮</button>
<div id='inner-status'>idle</div>
<div id='inner-drop'>内层放置区</div>
<script>
  document.getElementById('inner-btn').addEventListener('click', function () {
    document.getElementById('inner-status').textContent = 'inner-clicked';
  });
  var innerDrop = document.getElementById('inner-drop');
  innerDrop.addEventListener('dragover', function (event) {
    event.preventDefault();
  });
  innerDrop.addEventListener('drop', function (event) {
    event.preventDefault();
    document.getElementById('inner-status').textContent =
      'inner-dropped:' + event.dataTransfer.getData('text/plain');
  });
</script>
</body></html>"""

PAGE_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>US-AGENT-02 真实浏览器验收</title>
<style>
  body { margin: 0; padding: 220px 40px 1400px; font-family: sans-serif; }
  #field { display: block; width: 280px; margin: 16px 0; }
  #box { width: 220px; height: 80px; line-height: 80px; text-align: center;
         background: #eef; cursor: pointer; }
  #result { margin-top: 16px; }
  #drag-src { width: 120px; height: 40px; line-height: 40px; text-align: center;
              background: #fee; margin-top: 16px; }
  #drop-zone { width: 200px; height: 60px; line-height: 60px; text-align: center;
               background: #efe; margin-top: 8px; }
  #frame { width: 320px; height: 120px; margin-top: 8px; }
</style>
</head>
<body>
<button id="save" type="button">保存</button>
<input id="field" name="field" placeholder="输入内容">
<input id="upload" type="file">
<div id="box">双击或右键</div>
<div id="result">idle</div>
<a id="download-link" href="#" download="agent-download.txt">下载文件</a>
<a id="open-tab" href="about:blank" target="_blank">打开新标签</a>
<div id="drag-src" draggable="true">拖拽源</div>
<div id="drop-zone">放置区</div>
<ul id="list">
  <li class="item">1</li>
  <li class="item">2</li>
  <li class="item">3</li>
</ul>
<iframe id="frame" srcdoc="__IFRAME_HTML__"></iframe>
<script>
  var result = document.getElementById('result');
  document.getElementById('save').addEventListener('click', function () {
    result.textContent = 'clicked';
  });
  document.getElementById('field').addEventListener('keydown', function (event) {
    result.textContent = 'key:' + event.key;
  });
  document.getElementById('box').addEventListener('dblclick', function () {
    result.textContent = 'dblclicked';
  });
  document.getElementById('box').addEventListener('contextmenu', function (event) {
    event.preventDefault();
    result.textContent = 'contextmenu';
  });
  document.getElementById('download-link').addEventListener('click', function (event) {
    event.preventDefault();
    var blob = new Blob(['agent download payload'], {type: 'text/plain'});
    var url = URL.createObjectURL(blob);
    var link = document.createElement('a');
    link.href = url;
    link.download = 'agent-download.txt';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  });
  var dragSrc = document.getElementById('drag-src');
  var dropZone = document.getElementById('drop-zone');
  dragSrc.addEventListener('dragstart', function (event) {
    event.dataTransfer.setData('text/plain', 'drag-src');
  });
  dropZone.addEventListener('dragover', function (event) {
    event.preventDefault();
  });
  dropZone.addEventListener('drop', function (event) {
    event.preventDefault();
    dropZone.textContent = 'dropped:' + event.dataTransfer.getData('text/plain');
  });
</script>
</body>
</html>
""".replace('__IFRAME_HTML__', IFRAME_HTML)


def _page_url():
    return 'data:text/html;charset=utf-8,' + quote(PAGE_HTML)


def _tagged_processes(tag):
    """返回命令行参数中精确包含 tag 的进程（不做子串匹配）。"""
    matched = []
    for proc in psutil.process_iter(['pid', 'cmdline']):
        try:
            argv = proc.info.get('cmdline') or []
            if isinstance(argv, (str, bytes)):
                continue
            if tag in argv:
                matched.append((proc, list(argv)))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return matched


def _wait_for_tagged_processes(tag, timeout):
    deadline = time.monotonic() + timeout
    matched = _tagged_processes(tag)
    while not matched and time.monotonic() < deadline:
        time.sleep(0.1)
        matched = _tagged_processes(tag)
    return matched


def _wait_for_no_tagged_processes(tag, timeout):
    deadline = time.monotonic() + timeout
    matched = _tagged_processes(tag)
    while matched and time.monotonic() < deadline:
        time.sleep(0.2)
        matched = _tagged_processes(tag)
    return matched


def _terminate_tagged_processes(tag):
    """失败兜底：只终止带本次唯一会话标签的进程，避免残留浏览器。"""
    for proc, _argv in _tagged_processes(tag):
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except psutil.TimeoutExpired:
            try:
                proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue


class _StepCollector:
    def __init__(self):
        self._lock = threading.Lock()
        self._steps = []
        self.session_ids = []

    def __call__(self, session_id, step):
        with self._lock:
            self.session_ids.append(session_id)
            self._steps.append(step)

    def snapshot(self):
        with self._lock:
            return list(self._steps)

    def wait_for(self, predicate, timeout=STEP_TIMEOUT):
        deadline = time.monotonic() + timeout
        while True:
            for step in self.snapshot():
                if predicate(step):
                    return step
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.1)


class StubFileChannel:
    """本地文件通道替身：不上行网络，只记录取件/回传并落地临时文件。"""

    def __init__(self, files=None, max_file_bytes=1024 * 1024):
        self.files = dict(files or {})
        self.max_file_bytes = max_file_bytes
        self.url_requests = []
        self.fetched = []
        self.uploaded = []

    def request_download_urls(self, filenames):
        self.url_requests.append(list(filenames))
        results = []
        missing = []
        for filename in filenames:
            ok = filename in self.files
            if not ok:
                missing.append(filename)
            results.append({
                'filename': filename,
                'ok': ok,
                'url': f'/download/{filename}' if ok else '',
                'expires_in': 60,
            })
        return {'results': results, 'missing': missing}

    def fetch_file(self, filename, url, dest_dir):
        data = self.files[filename]
        path = Path(dest_dir) / filename
        path.write_bytes(data)
        self.fetched.append(str(path))
        return {
            'path': str(path),
            'size': len(data),
            'sha256': hashlib.sha256(data).hexdigest(),
        }

    def upload_artifact(self, path, filename=None, session_id=None, size=None,
                        sha256=None, skipped=False, reason=''):
        data = Path(path).read_bytes() if path is not None else b''
        metadata = {
            'filename': filename,
            'session_id': session_id,
            'size': size if size is not None else len(data),
            'sha256': sha256 or hashlib.sha256(data).hexdigest(),
            'skipped': skipped,
            'reason': reason,
        }
        self.uploaded.append(metadata)
        return dict(metadata, artifact_ref=f'downloads/{session_id}/{filename}')


def test_headed_session_real_actions_steps_and_clean_stop():
    session_id = f'agent-browser-real-{uuid.uuid4().hex}'
    tag = f'--uitest-agent-session={session_id}'
    url = _page_url()
    collector = _StepCollector()
    errors = []
    session = BrowserSession(
        collector,
        lambda sid, code, message: errors.append((sid, code, message)),
        lambda sid: None,
    )
    stopped = False
    try:
        start_result = session.start(session_id, {})
        assert start_result == {'ok': True}
        assert session.is_active is True

        browser_processes = _wait_for_tagged_processes(tag, PROCESS_TIMEOUT)
        assert browser_processes, '未找到带精确会话标签的 Chromium 进程'
        assert all(
            not any(arg.startswith('--headless') for arg in argv)
            for _proc, argv in browser_processes
        ), '会话应为 headed Chromium（进程命令行不应含 --headless）'

        assert session.execute({'action': 'open', 'url': url}) == {'ok': True}
        assert session.execute({'action': 'click', 'selector': '#save'}) == {'ok': True}
        assert session.execute({
            'action': 'fill', 'method': 'placeholder', 'value': '输入内容',
            'input_value': INPUT_TEXT,
        }) == {'ok': True}
        assert session.execute({
            'action': 'key_press', 'selector': '#field', 'key': 'Enter',
        }) == {'ok': True}
        assert session.execute({'action': 'dblclick', 'selector': '#box'}) == {'ok': True}
        assert session.execute({'action': 'contextmenu', 'selector': '#box'}) == {'ok': True}
        # recorder 用首个 scroll 事件建立位置基线（首次增量为 0），
        # 因此先 hover 到内容区再连续滚两次，才能得到可录制的 delta_y。
        assert session.execute({'action': 'hover', 'selector': '#box'}) == {'ok': True}
        assert session.execute({
            'action': 'scroll', 'selector': 'html', 'extra': {'delta_y': 600},
        }) == {'ok': True}
        assert session.execute({'action': 'wait', 'ms': 120}) == {'ok': True}
        assert session.execute({
            'action': 'scroll', 'selector': 'html', 'extra': {'delta_y': 600},
        }) == {'ok': True}
        assert session.execute({'action': 'wait', 'ms': 1200}) == {'ok': True}

        # #92 一期：断言/拖拽/多标签/iframe 帧链与本地执行器同源（tools 工具库）
        assert session.execute({
            'action': 'assert_visible', 'selector': '#result',
        }) == {'ok': True}
        assert session.execute({
            'action': 'assert_text', 'selector': '#result', 'expected': 'contextmenu',
        }) == {'ok': True}
        assert session.execute({
            'action': 'assert_count', 'selector': '.item', 'expected': 3,
        }) == {'ok': True}
        assert session.execute({
            'action': 'drag', 'selector': '#drag-src',
            'extra': {'target_value': '#drop-zone'},
        }) == {'ok': True}
        assert session.execute({
            'action': 'assert_text', 'selector': '#drop-zone', 'expected': 'dropped:drag-src',
        }) == {'ok': True}
        assert session.execute({
            'action': 'click',
            'selector': {'method': 'css selector', 'value': '#inner-btn',
                         'frame_chain': ['iframe#frame']},
        }) == {'ok': True}
        assert session.execute({
            'action': 'assert_text',
            'selector': {'method': 'css selector', 'value': '#inner-status',
                         'frame_chain': ['iframe#frame']},
            'expected': 'inner-clicked',
        }) == {'ok': True}
        # 拖拽终点在 iframe 内：extra.target_frame_chain 让终点经帧链定位后拖入
        assert session.execute({
            'action': 'drag', 'selector': '#drag-src',
            'extra': {'target_value': '#inner-drop',
                      'target_frame_chain': ['iframe#frame']},
        }) == {'ok': True}
        assert session.execute({
            'action': 'assert_text',
            'selector': {'method': 'css selector', 'value': '#inner-status',
                         'frame_chain': ['iframe#frame']},
            'expected': 'inner-dropped:drag-src',
        }) == {'ok': True}
        assert session.execute({
            'action': 'click', 'selector': '#open-tab',
        }) == {'ok': True}
        assert session.execute({
            'action': 'switch_tab', 'extra': {'tab_id': 'tab_2'},
        }) == {'ok': True}
        assert session.execute({
            'action': 'switch_tab', 'extra': {'tab_id': 'tab_1'},
        }) == {'ok': True}
        # 切回后仍能在原页面动作：证明 worker 后续动作落在 tab_1
        assert session.execute({
            'action': 'assert_text', 'selector': '#result', 'expected': 'contextmenu',
        }) == {'ok': True}

        for action_name in ('evaluate', 'script'):
            result = session.execute({'action': action_name, 'script': '1 + 1'})
            assert result['ok'] is False
            assert result['code'] == 'script_not_allowed'
        assert session.is_active is True

        def wait_step(predicate):
            step = collector.wait_for(predicate)
            assert step is not None, f'未收到预期录制步骤，已收到: {collector.snapshot()!r}'
            return step

        open_step = wait_step(
            lambda step: step.get('action') == 'open'
            and str(step.get('value', '')).startswith('data:text/html'))
        click_step = wait_step(
            lambda step: step.get('action') == 'click' and step.get('value') == '#save')
        input_step = wait_step(
            lambda step: step.get('action') == 'input' and step.get('value') == '#field')
        key_step = wait_step(
            lambda step: step.get('action') == 'key_press'
            and (step.get('extra') or {}).get('key') == 'Enter')
        dblclick_step = wait_step(
            lambda step: step.get('action') == 'dblclick' and step.get('value') == '#box')
        contextmenu_step = wait_step(
            lambda step: step.get('action') == 'contextmenu' and step.get('value') == '#box')
        scroll_step = wait_step(
            lambda step: step.get('action') == 'scroll' and step.get('value') == 'html')

        assert input_step.get('input_value') == INPUT_TEXT
        assert abs(float((scroll_step.get('extra') or {}).get('delta_y', 0))) >= 100
        for step in (open_step, click_step, input_step, key_step,
                     dblclick_step, contextmenu_step, scroll_step):
            assert (step.get('extra') or {}).get('tab_id') == 'tab_1'
        assert set(collector.session_ids) == {session_id}

        actions = [step.get('action') for step in collector.snapshot()]
        expected_order = [
            'open', 'click', 'input', 'key_press', 'dblclick', 'contextmenu', 'scroll',
        ]
        positions = [actions.index(name) for name in expected_order]
        assert positions == sorted(positions), actions
        assert errors == []

        session.stop(timeout=PROCESS_TIMEOUT)
        stopped = True

        assert session.is_active is False
        leftover = _wait_for_no_tagged_processes(tag, PROCESS_TIMEOUT)
        assert leftover == [], f'停止后仍有带会话标签的进程残留: {leftover!r}'
        assert session.execute(
            {'action': 'click', 'selector': '#save'}, timeout=1,
        ) == {'ok': False, 'code': 'session_inactive', 'error': '浏览器会话未激活'}
    finally:
        if not stopped:
            session.stop(timeout=PROCESS_TIMEOUT)
        _terminate_tagged_processes(tag)


def test_file_channel_upload_and_download_real():
    session_id = f'agent-browser-real-{uuid.uuid4().hex}'
    tag = f'--uitest-agent-session={session_id}'
    upload_payload = b'agent upload payload'
    download_payload = b'agent download payload'
    channel = StubFileChannel({'agent-upload.txt': upload_payload})
    session = BrowserSession(
        lambda *args: None,
        lambda *args: None,
        lambda *args: None,
        allow_script=True,
        file_channel=channel,
    )
    stopped = False
    try:
        assert session.start(session_id, {}) == {'ok': True}
        assert session.execute({'action': 'open', 'url': _page_url()}) == {'ok': True}

        uploaded = session.execute({
            'action': 'upload', 'selector': '#upload',
            'extra': {'filenames': ['agent-upload.txt']},
        })
        assert uploaded == {'ok': True, 'uploaded': ['agent-upload.txt']}
        assert channel.url_requests == [['agent-upload.txt']]
        assert len(channel.fetched) == 1
        assert not Path(channel.fetched[0]).exists(), '上传取件临时目录未清理'

        selected = session.execute({
            'action': 'evaluate',
            'script': "document.getElementById('upload').files[0].name",
        })
        assert selected == {'ok': True, 'result': 'agent-upload.txt'}

        downloaded = session.execute({
            'action': 'download', 'selector': '#download-link',
            'extra': {'filename': 'agent-download.txt'},
        })
        digest = hashlib.sha256(download_payload).hexdigest()
        artifact_ref = f'downloads/{session_id}/agent-download.txt'
        assert downloaded == {
            'ok': True, 'filename': 'agent-download.txt',
            'size': len(download_payload), 'sha256': digest,
            'artifact_ref': artifact_ref,
            'artifact': {
                'filename': 'agent-download.txt',
                'size': len(download_payload), 'sha256': digest,
                'artifact_ref': artifact_ref,
                'skipped': False, 'reason': '',
            },
            'warnings': [],
        }
        assert channel.uploaded == [{
            'filename': 'agent-download.txt',
            'session_id': session_id,
            'size': len(download_payload),
            'sha256': digest,
            'skipped': False,
            'reason': '',
        }]
        assert 'url' not in downloaded

        session.stop(timeout=PROCESS_TIMEOUT)
        stopped = True

        assert session.is_active is False
        leftover = _wait_for_no_tagged_processes(tag, PROCESS_TIMEOUT)
        assert leftover == [], f'停止后仍有带会话标签的进程残留: {leftover!r}'
    finally:
        if not stopped:
            session.stop(timeout=PROCESS_TIMEOUT)
        _terminate_tagged_processes(tag)
