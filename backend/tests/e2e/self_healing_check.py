# -*- coding: utf-8 -*-
"""元素自愈 E2E 验收脚本（P4-L4 三道闸之一：自愈全链路）。

场景 A（高置信度全链路）：基线通过 → 改坏定位 → 自愈通过（回写+审计）→ 稳定复跑；
场景 B（低置信度）：自愈拒绝 → 用例失败 → 元素库未被回写。

前置条件：后端 runserver + 测试用户（默认 testuser/Test@123456）。
运行：cd backend && .venv/Scripts/python.exe tests/e2e/self_healing_check.py
可选：E2E_BACKEND_LOG 指定后端日志路径（默认 backend/.tmp_django.log）。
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
FIXTURE_TEMPLATE = Path(__file__).parent / 'fixtures' / 'self_heal_case.py'
BACKEND_LOG = Path(os.environ.get('E2E_BACKEND_LOG', BACKEND_DIR / '.tmp_django.log'))

results = []


def check(name, ok, extra=''):
    results.append((name, ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {extra}")


def manage_py(code: str) -> str:
    out = subprocess.run(
        [str(BACKEND_DIR / '.venv' / 'Scripts' / 'python.exe'),
         str(BACKEND_DIR / 'manage.py'), 'shell', '-c', code],
        cwd=str(BACKEND_DIR), capture_output=True, text=True, timeout=120)
    return (out.stdout or '') + (out.stderr or '')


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
        self._csrf()  # 登录后 token 轮转

    def call(self, method, path, **kw):
        kw.setdefault('headers', {})['X-CSRFToken'] = self.csrf
        r = self.s.request(method, f'{API}{path}', **kw)
        return r

    def run_and_wait(self, case_id, project_id, timeout=90):
        r = self.call('POST', f'/ui/cases/{case_id}/run/', json={'host': 'https://example.com'})
        assert r.status_code == 202, f'执行提交失败: {r.status_code} {r.text[:200]}'
        run_id = r.json()['data']['run_id']
        deadline = time.time() + timeout
        while time.time() < deadline:
            r = self.call('GET', f'/ui/runs/{run_id}/')
            data = r.json()['data']
            if data['status'] in ('success', 'failed', 'timeout'):
                return run_id, data
            time.sleep(2)
        raise TimeoutError(f'run {run_id} 未在 {timeout}s 内到达终态')


def main():
    api = Api()
    api.login()

    # ---- 准备：项目/用例/元素（正确定位基线） ----
    r = api.call('POST', '/ui/projects/', json={'name': 'E2E_SelfHeal_Project',
                                                'environments': ['https://example.com']})
    pid = r.json()['data']['id']
    r = api.call('POST', f'/ui/projects/{pid}/cases/', json={'name': 'E2E_Heal_Case', 'retry_counts': 1})
    case_id = r.json()['data']['id']
    r = api.call('POST', f'/ui/projects/{pid}/elements/', json={
        'name': 'login_button', 'page': 'login',
        'method': 'css selector', 'value': '#login-btn',  # 正确定位（基线）
        'tag_html': '<button id="login">Login</button>',  # 老版快照（自愈比对基准）
    })
    element_id = r.json()['data']['id']
    print(f'准备完成: pid={pid} case_id={case_id} element_id={element_id}')

    # ---- 上传脚本（注入元素 ID） ----
    script_content = FIXTURE_TEMPLATE.read_text(encoding='utf-8').replace('__ELEMENT_ID__', str(element_id))
    r = api.call('POST', f'/ui/cases/{case_id}/script/',
                 files={'file': ('self_heal_case.py', script_content, 'text/x-python')})
    check('S0 上传自愈验收脚本', r.status_code == 200, f'{r.status_code}')

    # ================= 场景 A =================
    # ---- 步骤 1：基线执行（正确定位，无自愈） ----
    run1, data1 = api.run_and_wait(case_id, pid)
    check('A1 基线执行通过（正确定位）', data1['status'] == 'success', f"run={run1} {data1['status']}")

    # ---- 步骤 2：改坏定位（模拟元素库过时定位） ----
    r = api.call('PATCH', f'/ui/elements/{element_id}/',
                 json={'method': 'xpath', 'value': "//button[@id='login']"})
    check('A2 元素定位已改坏', r.status_code == 200, f'{r.status_code}')

    # ---- 步骤 3：再执行触发自愈 ----
    run2, data2 = api.run_and_wait(case_id, pid)
    check('A3 自愈后执行通过', data2['status'] == 'success', f"run={run2} {data2['status']}")

    # ---- 步骤 4：结果验证（回写 + 审计 + 日志） ----
    db = manage_py(
        f"from apps.ui_auto.models import Element, ElementChangeLog; "
        f"e=Element.objects.get(id={element_id}); "
        f"print('ELEM|', e.method, '|', e.value); "
        f"logs=ElementChangeLog.objects.filter(element_id={element_id}).order_by('-created_at'); "
        f"l=logs.first(); "
        f"print('LOG|', l.old_method, '|', l.old_value, '|', l.new_method, '|', l.new_value, '|', "
        f"round(l.confidence,3), '|', l.run_id) if l else print('LOG|NONE')"
    )
    elem_line = next((l for l in db.splitlines() if l.startswith('ELEM|')), '')
    log_line = next((l for l in db.splitlines() if l.startswith('LOG|')), '')
    print(f'  DB: {elem_line}')
    print(f'  DB: {log_line}')
    check('A4 元素库已回写新定位', 'css selector' in elem_line and '#login-btn' in elem_line, elem_line)
    check('A4 审计记录存在且字段完整',
          log_line != 'LOG|NONE' and "//button[@id='login']" in log_line and '#login-btn' in log_line,
          log_line)
    conf = 0.0
    run_id_in_log = None
    if log_line and log_line != 'LOG|NONE':
        parts = [p.strip() for p in log_line[4:].split('|')]
        try:
            conf = float(parts[4])
            run_id_in_log = int(parts[5]) if parts[5] != 'None' else None
        except (IndexError, ValueError):
            pass
    check('A4 审计置信度 >= 0.7', conf >= 0.7, f'confidence={conf}')
    check('A4 审计记录关联 run_id', run_id_in_log == run2, f'run_id={run_id_in_log}（本次={run2}）')

    client_log = REPO_ROOT / 'clients' / f'client_{pid}' / 'logs' / f'run_{run2}.log'
    log_text = client_log.read_bytes().decode('gbk', errors='replace') if client_log.exists() else ''
    check('A4 客户端日志含自愈流程', '相似度' in log_text or '定位失败' in log_text,
          f'{client_log.name}' if client_log.exists() else '日志不存在')
    if BACKEND_LOG.exists():
        backend_text = BACKEND_LOG.read_bytes().decode('gbk', errors='replace')
        check('A4 后端日志含回写成功记录', '自愈回写成功' in backend_text)

    # ---- 步骤 5：稳定性复跑（无需再次自愈） ----
    run3, data3 = api.run_and_wait(case_id, pid)
    log3 = REPO_ROOT / 'clients' / f'client_{pid}' / 'logs' / f'run_{run3}.log'
    log3_text = log3.read_bytes().decode('gbk', errors='replace') if log3.exists() else ''
    check('A5 复跑直接通过', data3['status'] == 'success', f"run={run3} {data3['status']}")
    check('A5 复跑未触发自愈', '定位失败' not in log3_text, '')

    # ================= 场景 B：低置信度不回写 =================
    r = api.call('PATCH', f'/ui/elements/{element_id}/', json={
        'method': 'xpath', 'value': "//button[@id='wrong']",
        'tag_html': '<input id="email" type="text">',  # 页面无相似特征
    })
    check('B0 元素改为低相似度场景', r.status_code == 200)
    logs_before = manage_py(
        f"from apps.ui_auto.models import ElementChangeLog; "
        f"print(ElementChangeLog.objects.filter(element_id={element_id}).count())"
    )
    count_before = int([l for l in logs_before.splitlines() if l.strip().isdigit()][-1])
    run_b, data_b = api.run_and_wait(case_id, pid)
    check('B1 低置信度场景用例失败', data_b['status'] == 'failed', f"run={run_b} {data_b['status']}")
    db_b = manage_py(
        f"from apps.ui_auto.models import Element, ElementChangeLog; "
        f"e=Element.objects.get(id={element_id}); "
        f"print('ELEM|', e.method, '|', e.value); "
        f"print('COUNT|', ElementChangeLog.objects.filter(element_id={element_id}).count())"
    )
    elem_b = next((l for l in db_b.splitlines() if l.startswith('ELEM|')), '')
    count_b = int(next((l[6:].strip() for l in db_b.splitlines() if l.startswith('COUNT|')), '0'))
    check('B2 元素库未被回写（保持改坏值）', "//button[@id='wrong']" in elem_b, elem_b)
    check('B3 无新增审计记录', count_b == count_before, f'{count_before} → {count_b}')

    # ---- 清理 ----
    api.call('DELETE', f'/ui/projects/{pid}/')
    print(f'[CLEANUP] 项目 {pid} 已删除')

    passed = sum(1 for _, ok in results if ok)
    print(f"\n===== {passed}/{len(results)} 验收点通过 =====")
    return 0 if passed == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
