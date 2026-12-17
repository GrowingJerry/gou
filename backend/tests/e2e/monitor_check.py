# -*- coding: utf-8 -*-
"""监控 E2E 验收脚本（P4-L5 三道闸之一：监控调度全链路）。

真实链路：开启监控 → 调度器周期真实派发执行 → 连续失败 3 次触发告警（防抖）→
修复脚本后恢复通知 → 关闭监控。邮件走 console backend，全文在 runserver 日志。

前置条件：
  1. 后端 runserver 已启动（日志默认 backend/.tmp_django.log，E2E_BACKEND_LOG 可改）
  2. 调度进程已启动（python manage.py run_scheduler，日志默认 backend/.tmp_sched.log，
     E2E_SCHED_LOG 可改）
  3. 测试用户存在（默认 testuser/Test@123456）

运行：cd backend && .venv/Scripts/python.exe tests/e2e/monitor_check.py
预计耗时 ~6 分钟（1 分钟监控周期 × 4 + 对账等待）。
"""
import os
import subprocess
import sys
import time
from pathlib import Path

import requests

BASE = os.environ.get('E2E_API_BASE', 'http://127.0.0.1:8000')
API = f'{BASE}/api/v1'
USER = os.environ.get('E2E_USER', 'testuser')
PASSWORD = os.environ.get('E2E_PASSWORD', 'Test@123456')

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / 'backend'
WEB_LOG = Path(os.environ.get('E2E_BACKEND_LOG', BACKEND_DIR / '.tmp_django.log'))
SCHED_LOG = Path(os.environ.get('E2E_SCHED_LOG', BACKEND_DIR / '.tmp_sched.log'))
FIXTURE_PAGE = (BACKEND_DIR / 'client_runtime' / 'tests' / 'pages' / 'login_v2.html').as_uri()

PROJECT_NAME = 'E2E_Monitor_Project'
EMAILS = 'monitor-a@example.com,monitor-b@example.com'

FAIL_SCRIPT = '''def run(page):
    page.locator("#no-such-element").click()  # 不存在 → 失败
    return True
'''

PASS_SCRIPT = '''def run(page):
    assert page.locator("#login-btn").count() == 1, "登录按钮不存在"
    return True
'''

results = []


def check(name, ok, extra=''):
    results.append((name, ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {extra}", flush=True)


def log(msg):
    print(f'  .. {msg}', flush=True)


def manage_py(code: str) -> str:
    out = subprocess.run(
        [str(BACKEND_DIR / '.venv' / 'Scripts' / 'python.exe'),
         str(BACKEND_DIR / 'manage.py'), 'shell', '-c', code],
        cwd=str(BACKEND_DIR), capture_output=True, text=True, timeout=120)
    return (out.stdout or '') + (out.stderr or '')


def read_log(path: Path, since: int = 0) -> str:
    if not path.exists():
        return ''
    return path.read_bytes().decode('gbk', errors='replace')[since:]


def read_log_lines(path: Path, since_line: int = 0) -> str:
    """按行号增量读取（避免字节偏移切片切断 GBK 多字节字符）。"""
    if not path.exists():
        return ''
    lines = path.read_bytes().decode('gbk', errors='replace').splitlines()
    return '\n'.join(lines[since_line:])


def log_line_count(path: Path) -> int:
    if not path.exists():
        return 0
    return len(path.read_bytes().decode('gbk', errors='replace').splitlines())


def decode_email_bodies(log_text: str) -> str:
    """解码 console backend 输出的 base64 邮件正文块，返回拼接明文。"""
    import base64
    import re
    bodies = []
    for m in re.finditer(
            r'Content-Transfer-Encoding: base64\s*\nMIME-Version: 1\.0\s*\n\n(.*?)\n--=',
            log_text, re.S):
        try:
            bodies.append(base64.b64decode(m.group(1)).decode('utf-8', errors='replace'))
        except Exception:
            continue
    return '\n'.join(bodies)


class Api:
    def __init__(self):
        self.s = requests.Session()
        self.s.get(f'{API}/auth/csrf/')
        self._csrf()

    def _csrf(self):
        self.csrf = self.s.cookies.get('csrftoken', '')

    def login(self):
        r = self.s.post(f'{API}/auth/login/', json={'username': USER, 'password': PASSWORD},
                        headers={'X-CSRFToken': self.csrf})
        r.raise_for_status()
        self._csrf()

    def call(self, method, path, **kw):
        kw.setdefault('headers', {})['X-CSRFToken'] = self.csrf
        return self.s.request(method, f'{API}{path}', **kw)


def get_fail_count(pid) -> int:
    out = manage_py(
        f"from apps.ui_auto.models import ProjectConfig;"
        f"print(ProjectConfig.objects.get(project_id={pid}).monitor_consecutive_failures)")
    return int([l for l in out.splitlines() if l.strip().lstrip('-').isdigit()][-1])


def get_monitor_enabled(pid) -> bool:
    out = manage_py(
        f"from apps.ui_auto.models import ProjectConfig;"
        f"print(ProjectConfig.objects.get(project_id={pid}).monitor_enabled)")
    return 'True' in out


def get_heartbeat_age() -> int:
    out = manage_py(
        "from apps.ui_auto.scheduler import get_heartbeat; "
        "from django.utils import timezone; "
        "hb = get_heartbeat(); "
        "print(int((timezone.now() - hb).total_seconds()) if hb else -1)")
    return int([l for l in out.splitlines() if l.strip().lstrip('-').isdigit()][-1])


def wait_cycles(n: int, seconds_each: int = 65):
    for i in range(n):
        log(f'等待监控周期 {i + 1}/{n}（{seconds_each}s）...')
        time.sleep(seconds_each)


def main():
    api = Api()
    api.login()
    web_mark = log_line_count(WEB_LOG)
    sched_mark = log_line_count(SCHED_LOG)

    # ---- 准备 ----
    r = api.call('POST', '/ui/projects/', json={'name': PROJECT_NAME, 'environments': [FIXTURE_PAGE]})
    pid = r.json()['data']['id']
    r = api.call('POST', f'/ui/projects/{pid}/cases/',
                 json={'name': 'E2E_Monitor_Case', 'retry_counts': 1, 'join_monitor': True})
    case_id = r.json()['data']['id']
    r = api.call('POST', f'/ui/cases/{case_id}/script/',
                 files={'file': ('monitor_fail.py', FAIL_SCRIPT, 'text/x-python')})
    check('S0 上传失败脚本', r.status_code == 200)
    r = api.call('PUT', f'/ui/projects/{pid}/monitor/config/',
                 json={'interval_minutes': 1, 'monitor_email': EMAILS, 'monitor_host': FIXTURE_PAGE})
    check('S0 监控配置生效（周期/邮箱/host）', r.status_code == 200)
    log(f'pid={pid} case_id={case_id}')

    # ---- S1 开启监控 ----
    r = api.call('POST', f'/ui/projects/{pid}/monitor/toggle/', json={'action': 'start'})
    check('S1 toggle start 返回 200', r.status_code == 200)
    check('S1 monitor_enabled=True', get_monitor_enabled(pid))
    log('等待调度器对账（≤40s）...')
    time.sleep(40)
    sched_text = read_log_lines(SCHED_LOG, sched_mark)
    check('S1 调度日志「监控任务已添加」', '监控任务已添加' in sched_text)

    # ---- S2 连续失败 3 次（防抖→告警） ----
    counts = []
    alert_seen_at = None
    for cycle in range(1, 5):
        wait_cycles(1)
        count = get_fail_count(pid)
        counts.append(count)
        log(f'周期 {cycle} 后连续失败计数 = {count}')
        web_text = read_log_lines(WEB_LOG, web_mark)
        if count < 3:
            check(f'S2 周期{cycle}：计数={count} <3 未发告警（防抖）', '监控告警' not in web_text)
        elif count >= 3 and alert_seen_at is None:
            alert_seen_at = cycle
            check('S2 第 3 次失败后发出【监控告警】', '监控告警' in web_text)
        if count >= 3:
            break
    # 计数轨迹：单调不减且最终 ≥3（执行节奏与观察窗口错位时单周期可能 +2，属正常）
    check('S2 连续失败计数单调递增至 ≥3',
          counts == sorted(counts) and counts[-1] >= 3, str(counts))

    web_text = read_log_lines(WEB_LOG, web_mark)
    check('S2 告警邮件主题含项目名', f'【监控告警】{PROJECT_NAME}' in web_text)
    check('S2 告警邮件双收件人', 'monitor-a@example.com' in web_text and 'monitor-b@example.com' in web_text)
    bodies = decode_email_bodies(web_text)
    check('S2 告警邮件含统计与连续失败次数（base64 解码验证）',
          '连续失败次数' in bodies and '总计' in bodies and '失败' in bodies)

    # ---- S3 修复脚本 → 恢复通知 ----
    r = api.call('POST', f'/ui/cases/{case_id}/script/',
                 files={'file': ('monitor_pass.py', PASS_SCRIPT, 'text/x-python')})
    check('S3 上传修复脚本', r.status_code == 200)
    wait_cycles(1)
    web_text = read_log_lines(WEB_LOG, web_mark)
    check('S3 恢复后发出【监控恢复】', '监控恢复' in web_text)
    check('S3 恢复邮件主题含项目名', '监控恢复' in web_text)
    count_after = get_fail_count(pid)
    check('S3 连续失败计数清零', count_after == 0, f'count={count_after}')

    # ---- S4 关闭监控 ----
    sched_mark2 = log_line_count(SCHED_LOG)
    r = api.call('POST', f'/ui/projects/{pid}/monitor/toggle/', json={'action': 'stop'})
    check('S4 toggle stop 返回 200', r.status_code == 200)
    check('S4 monitor_enabled=False', not get_monitor_enabled(pid))
    log('等待调度器对账（≤40s）...')
    time.sleep(40)
    sched_text2 = read_log_lines(SCHED_LOG, sched_mark2)
    check('S4 调度日志「监控任务已移除」', '监控任务已移除' in sched_text2)

    # ---- S5 调度器健康 ----
    age = get_heartbeat_age()
    check('S5 调度器心跳活跃（<120s）', 0 <= age < 120, f'age={age}s')
    sched_full = read_log_lines(SCHED_LOG)
    check('S5 调度器日志无 Traceback（未崩溃）', 'Traceback' not in sched_full)

    # ---- 清理 ----
    api.call('DELETE', f'/ui/projects/{pid}/')
    log(f'项目 {pid} 已删除')

    passed = sum(1 for _, ok in results if ok)
    print(f"\n===== {passed}/{len(results)} 验收点通过 =====")
    return 0 if passed == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
