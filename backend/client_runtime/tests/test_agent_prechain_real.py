"""WP4 真实浏览器验收：前置链 → arm 注入 → 终点页续录（headed Chromium + 本地 data URL）。

默认跳过，仅在 RUN_AGENT_BROWSER_INTEGRATION=1 时执行：

    cd backend/client_runtime
    RUN_AGENT_BROWSER_INTEGRATION=1 ../.venv/Scripts/python.exe -m pytest \
        tests/test_agent_prechain_real.py -v

覆盖（任务书 WP4 出口：真实浏览器证明核心链路成立）：
- 同一 headed context 跑完整链，终点页不刷新、不换浏览器；
- 前置步骤不产录制步骤（不进主用例）；chain/extract 变量只在内存并随 result 上行；
- arm 先把 init script 注册进 context，再对现有页 evaluate 注入：终点页可直接录；
- arm 之后新开的 tab 也能录（init script 覆盖新文档）；重复 arm 不重复绑定；
- 取消/停止后浏览器与带标签进程清理干净。
"""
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

STEP_TIMEOUT = 20
PROCESS_TIMEOUT = 20

PAGE_HTML = """<!doctype html><html><head><meta charset='utf-8'><title>前置终点页</title></head>
<body>
  <h1 id='title'>前置终点页</h1>
  <button id='pre-btn' type='button'>前置按钮</button>
  <div id='pre-status'>idle</div>
  <button id='main-btn' type='button'>主流程按钮</button>
  <div id='order-no'>ORDER-77</div>
<script>
  document.getElementById('pre-btn').addEventListener('click', function () {
    document.getElementById('pre-status').textContent = 'pre-clicked';
  });
  document.getElementById('main-btn').addEventListener('click', function () {
    document.getElementById('title').textContent = '已录制';
  });
</script>
</body></html>"""


def _page_url():
    return 'data:text/html;charset=utf-8,' + quote(PAGE_HTML)


def _tagged_processes(tag):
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


def _wait_for_no_tagged_processes(tag, timeout):
    deadline = time.monotonic() + timeout
    matched = _tagged_processes(tag)
    while matched and time.monotonic() < deadline:
        time.sleep(0.2)
        matched = _tagged_processes(tag)
    return matched


def _terminate_tagged_processes(tag):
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


class _Events:
    def __init__(self):
        self._lock = threading.Lock()
        self._items = []

    def __call__(self, session_id, event, payload):
        with self._lock:
            self._items.append((session_id, event, dict(payload or {})))

    def snapshot(self):
        with self._lock:
            return list(self._items)

    def names(self):
        return [event for _sid, event, _payload in self.snapshot()]

    def wait_for(self, name, timeout=STEP_TIMEOUT):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for _sid, event, payload in self.snapshot():
                if event == name:
                    return payload
            time.sleep(0.1)
        return None


class _Steps:
    def __init__(self):
        self._lock = threading.Lock()
        self._steps = []

    def __call__(self, session_id, step):
        with self._lock:
            self._steps.append(step)

    def snapshot(self):
        with self._lock:
            return list(self._steps)

    def wait_for(self, predicate, timeout=STEP_TIMEOUT):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for step in self.snapshot():
                if predicate(step):
                    return step
            time.sleep(0.1)
        return None


class _StubElementProvider:
    """元素通道替身：只按 element_id 返回定位（真实浏览器下不访问平台）。"""

    def __init__(self, payload):
        self.payload = payload
        self.calls = []
        self.heal_calls = []

    def get_element(self, element_id):
        self.calls.append(element_id)
        return dict(self.payload)

    def self_heal(self, element_id, method, value, confidence=0.0, run_id=None,
                  tag_html=''):
        self.heal_calls.append((element_id, method, value))
        return {'updated': 0}


def _plan(entries):
    return {
        'attempt_id': 'attempt-real-' + uuid.uuid4().hex[:8],
        'plan_fingerprint': 'c' * 64,
        'deadline_ts': time.time() + 120,
        'entries': entries,
        'estimated_ms': 1000,
        'timeout_seconds': 120,
        'host': _page_url(),
        'viewport': {'width': 1024, 'height': 768},
        'ignore_https_errors': False,
    }


def test_prechain_real_context_arm_and_continue_recording():
    session_id = 'agent-prechain-real-' + uuid.uuid4().hex
    tag = f'--uitest-agent-session={session_id}'
    url = _page_url()
    events = _Events()
    steps = _Steps()
    errors = []
    session = BrowserSession(
        steps,
        lambda sid, code, message: errors.append((sid, code, message)),
        lambda sid: None,
    )
    session.bind_prep_events(events)
    session.bind_element_provider(_StubElementProvider({
        'method': 'css selector', 'value': '#pre-btn', 'elem_index': 0,
        'tag_html': '', 'locators': [], 'frame_chain': [], 'name': '前置按钮',
    }))
    armed = False
    try:
        plan = _plan([
            {
                'case_id': 31, 'index': 0, 'name': '前置一', 'host': url,
                'source_session_id': 5, 'source_deleted': False,
                'steps': [
                    {'action': 'open', 'seq': 1, 'value': url},
                    {'action': 'click', 'seq': 2, 'element_id': 9},
                    {'action': 'assert_text', 'seq': 3, 'input_value': 'pre-clicked',
                     'method': 'css selector', 'value': '#pre-status'},
                    {'action': 'assert_text', 'seq': 4,
                     'extra': {'extract_var': 'order'},
                     'method': 'css selector', 'value': '#order-no'},
                ],
                'storage_state': None, 'secrets': {}, 'error': None,
                'last_duration_ms': 800,
            },
        ])
        start_result = session.start(session_id, {'pre_chain': plan})
        assert start_result == {'ok': True, 'preparing': True}
        assert session.is_active is True

        # 前置模式启动时不得注入 recorder：前置步骤一条都不进录制流
        assert steps.wait_for(lambda step: step.get('action') == 'click') is None

        result = events.wait_for('result')
        assert result is not None and result['ok'] is True
        assert result['chain_vars'] == {'order': 'ORDER-77'}
        assert events.names().count('cleanup') == 0
        assert steps.snapshot() == []
        assert errors == []

        # arm：注册 init script + 逐现有页注入；终点页可直接录
        armed_result = session.arm_recorder()
        assert armed_result == {'ok': True, 'pages': 1}
        assert events.wait_for('armed') == {'pages': 1}
        armed = True
        assert session.arm_recorder()['already_armed'] is True

        assert session.execute({'action': 'click', 'selector': '#main-btn'}) == {'ok': True}
        recorded = steps.wait_for(lambda step: step.get('action') == 'click')
        assert recorded is not None
        assert recorded.get('extra', {}).get('tab_id') == 'tab_1'

        # arm 之后新开的 tab 也带录制能力（init script 覆盖新文档）：
        # tab_2 不存在 → switch_tab 按手动开 tab 语义新建，再由 open 导航过去
        assert session.execute(
            {'action': 'switch_tab', 'extra': {'tab_id': 'tab_2'}}) == {'ok': True}
        assert session.execute({'action': 'open', 'url': url}) == {'ok': True}
        assert session.execute({'action': 'click', 'selector': '#main-btn'}) == {'ok': True}
        second = steps.wait_for(
            lambda step: step.get('action') == 'click'
            and step.get('extra', {}).get('tab_id') == 'tab_2')
        assert second is not None
        # 重复 arm 不得重复绑定（否则同一动作会成两条步骤）
        assert session.arm_recorder()['already_armed'] is True

        session.stop(timeout=STEP_TIMEOUT)
        armed = False
        assert session.is_active is False
        assert _wait_for_no_tagged_processes(tag, PROCESS_TIMEOUT) == []
    finally:
        if armed:
            session.stop(timeout=STEP_TIMEOUT)
        _terminate_tagged_processes(tag)
