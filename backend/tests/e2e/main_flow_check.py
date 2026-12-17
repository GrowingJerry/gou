# -*- coding: utf-8 -*-
"""端到端主流程验收脚本（P4-L1 三道闸之一：核心链路）。

覆盖 7 步：登录 → 门户圆环 → 建项目 → 建用例 → 传脚本 → 真实执行 → 报告查看，
并附带后端/DB/文件系统验证（clients 目录、ApiToken、run_pid、报告落盘、CSP 头）。

前置条件（手工启动）：
  1. 后端：cd backend && python manage.py runserver 127.0.0.1:8000 --noreload
  2. 前端：cd frontend && npm run dev
  3. 测试用户存在（默认 testuser/Test@123456，可用环境变量覆盖）

运行：
  cd backend && .venv/Scripts/python.exe tests/e2e/main_flow_check.py
可选环境变量：
  E2E_USER / E2E_PASSWORD  验收账号（默认 testuser / Test@123456）
  E2E_KEEP=1               验收后保留项目数据（默认清理）
  E2E_BACKEND_LOG          后端日志路径（扫描 ERROR，默认 backend/.tmp_django.log）
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.environ.get('E2E_BASE', 'http://localhost:5173')
API = f'{BASE}/api/v1'
USER = os.environ.get('E2E_USER', 'testuser')
PASSWORD = os.environ.get('E2E_PASSWORD', 'Test@123456')
KEEP = os.environ.get('E2E_KEEP') == '1'

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / 'backend'
FIXTURE_SCRIPT = Path(__file__).parent / 'fixtures' / 'e2e_accept_case.py'
ARTIFACTS = Path(__file__).parent / 'artifacts'
BACKEND_LOG = Path(os.environ.get('E2E_BACKEND_LOG', BACKEND_DIR / '.tmp_django.log'))

PROJECT_NAME = 'E2E_Accept_Project'
CASE_NAME = 'E2E_Login_Test'
ENV_URL = 'file://'  # 占位：环境地址输入 https 示例，脚本内自行打开本地 fixture

results = []
console_errors = []
# 控制台错误白名单：登录前路由守卫探测 /auth/me 的 403、 favicon 404 属预期噪声
CONSOLE_WHITELIST = ('/auth/me', 'favicon')


def _on_console(msg):
    if msg.type != 'error':
        return
    url = ''
    try:
        url = msg.location.get('url', '') if msg.location else ''
    except Exception:
        pass
    if any(w in url for w in CONSOLE_WHITELIST):
        return
    console_errors.append(f'{msg.text} (url={url})')


def check(name, ok, extra=''):
    results.append((name, ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {extra}")


def manage_py(sql_like_code: str) -> str:
    """通过 manage.py shell 做 DB 验证，返回 stdout。"""
    out = subprocess.run(
        [str(BACKEND_DIR / '.venv' / 'Scripts' / 'python.exe'),
         str(BACKEND_DIR / 'manage.py'), 'shell', '-c', sql_like_code],
        cwd=str(BACKEND_DIR), capture_output=True, text=True, timeout=120,
    )
    return (out.stdout or '') + (out.stderr or '')


def main():
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    project_id = None
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 900})
        page.on('console', _on_console)
        page.on('pageerror', lambda e: console_errors.append(str(e)))

        # ===== 步骤 1：登录 =====
        page.goto(f'{BASE}/login', wait_until='networkidle')
        page.fill('input[type="text"]', USER)
        page.fill('input[type="password"]', PASSWORD)
        page.click('button[type="submit"]')
        page.wait_for_timeout(2500)
        check('S1 登录成功跳转门户', page.url.rstrip('/').endswith('/portal'), page.url)
        body = page.inner_text('body')
        for node in ('UI自动化平台', '接口测试平台', '性能测试平台', '测试管理平台'):
            check(f'S1 门户圆环节点[{node}]', node in body)
        page.screenshot(path=str(ARTIFACTS / 's1_portal.png'))

        # ===== 步骤 2：进入 UI 自动化平台 =====
        page.click('text=UI自动化平台')
        page.wait_for_timeout(1500)
        check('S2 进入项目列表页', '/ui-auto/projects' in page.url, page.url)
        check('S2 布局完整（侧边栏菜单）', '报告中心' in page.inner_text('body'))

        # ===== 步骤 3：创建项目 =====
        page.click('button:has-text("新建项目")')
        dialog = page.locator('.el-dialog:visible')
        dialog.locator('input[placeholder="请输入项目名称"]').fill(PROJECT_NAME)
        dialog.locator('textarea').fill('https://example.com,https://test.example.com')
        dialog.locator('button:has-text("确定")').click()
        page.wait_for_timeout(1500)
        check('S3 项目创建成功出现在列表', PROJECT_NAME in page.inner_text('body'))
        resp = page.request.get(f'{API}/ui/projects/', params={'keyword': PROJECT_NAME})
        project_id = resp.json()['data']['results'][0]['id']
        check('S3 项目 API 可查', project_id > 0, f'pid={project_id}')
        client_dir = REPO_ROOT / 'clients' / f'client_{project_id}'
        check('S3 clients/client_<id>/ 目录自动创建', client_dir.is_dir(), str(client_dir))
        token_rows = manage_py(
            f"from apps.core.models import ApiToken;"
            f"print(ApiToken.objects.filter(project_id={project_id}, subsystem='ui', is_active=True).count())"
        )
        check('S3 ApiToken 自动签发', '1' in token_rows.splitlines()[-1] if token_rows else False,
              token_rows.strip().splitlines()[-1] if token_rows.strip() else '')

        # ===== 步骤 4：创建用例 =====
        page.click('button:has-text("查看")')
        page.wait_for_timeout(1200)
        page.click('button:has-text("新建用例")')
        dialog = page.locator('.el-dialog:visible')
        dialog.locator('input[placeholder="请输入用例名称"]').fill(CASE_NAME)
        dialog.locator('button:has-text("确定")').click()
        page.wait_for_timeout(1500)
        check('S4 用例创建成功', CASE_NAME in page.inner_text('body'))

        # ===== 步骤 5：上传脚本 =====
        page.click('button:has-text("上传脚本")')
        dialog = page.locator('.el-dialog:visible')
        dialog.locator('input[type="file"]').set_input_files(str(FIXTURE_SCRIPT))
        page.wait_for_timeout(500)
        dialog.locator('button:has-text("确认上传")').click()
        page.wait_for_timeout(1500)
        check('S5 上传成功列表显示文件名', FIXTURE_SCRIPT.name in page.inner_text('body'))
        script_file = client_dir / 'cases' / FIXTURE_SCRIPT.name
        check('S5 脚本落盘 clients/client_<id>/cases/', script_file.is_file(), str(script_file))

        # ===== 步骤 6：执行用例（真实客户端链路） =====
        page.click('button:has-text("执行"):not(:has-text("批量"))')
        page.wait_for_timeout(800)
        dialog = page.locator('.el-dialog:visible')
        dialog.locator('.el-select').click()
        page.wait_for_timeout(400)
        page.keyboard.type('https://example.com')
        page.wait_for_timeout(400)
        page.keyboard.press('Enter')
        page.wait_for_timeout(300)
        dialog.locator('button:has-text("确认执行")').click()
        page.wait_for_timeout(1500)
        page_text = page.inner_text('body')
        check('S6 提交执行后出现状态标签', ('排队中' in page_text) or ('执行中' in page_text), '')
        page.screenshot(path=str(ARTIFACTS / 's6_running.png'))

        # 轮询 run 状态至终态（最长 120s：真实拉起客户端+Playwright 执行）
        run_id = None
        final_status = None
        deadline = time.time() + 120
        while time.time() < deadline:
            resp = page.request.get(f'{API}/ui/projects/{project_id}/reports/',
                                    params={'page_size': 1})
            rows = resp.json()['data']['results']
            if rows:
                run_id = rows[0]['id']
                final_status = rows[0]['status']
                if final_status in ('success', 'failed', 'timeout'):
                    break
            time.sleep(3)
        check('S6 执行到达终态', final_status in ('success', 'failed', 'timeout'),
              f'run_id={run_id} status={final_status}')
        check('S6 执行成功（非失败/超时）', final_status == 'success', f'status={final_status}')
        db_run = manage_py(
            f"from apps.ui_auto.models import TestReport;"
            f"r=TestReport.objects.get(id={run_id});"
            f"print('RUNROW', r.status, r.run_pid, r.total, r.passed, r.failed, bool(r.html_path))"
        )
        run_row = next((l for l in db_run.splitlines() if l.startswith('RUNROW')), '')
        check('S6 run_pid 已写入', len(run_row.split()) > 2 and run_row.split()[2] != 'None',
              run_row)
        check('S6 统计字段 total/passed/failed=1/1/0',
              run_row.split()[3:6] == ['1', '1', '0'] if run_row else False, run_row)

        # ===== 步骤 7：报告查看 =====
        page.click('text=报告中心')
        page.wait_for_timeout(1500)
        check('S7 报告列表出现记录', str(run_id) in page.inner_text('body'))
        report_row = manage_py(
            f"from apps.ui_auto.models import TestReport;"
            f"print(TestReport.objects.get(id={run_id}).html_path)"
        )
        html_rel = report_row.strip().splitlines()[-1]
        html_abs = REPO_ROOT / 'reports' / html_rel
        check('S7 HTML 报告落盘 REPORT_ROOT', html_abs.is_file(), str(html_abs))
        page.click('button:has-text("查看详情")')
        page.wait_for_timeout(2500)
        detail_text = page.inner_text('body')
        check('S7 详情页元数据', CASE_NAME in detail_text and '通过' in detail_text)
        iframe = page.locator('iframe.report-iframe')
        check('S7 iframe 存在且 sandbox 隔离',
              iframe.count() == 1 and (iframe.get_attribute('sandbox') or '') == 'allow-same-origin')
        html_resp = page.request.get(f'{API}/ui/reports/{run_id}/html/')
        check('S7 HTML 接口带 CSP sandbox 头',
              'sandbox' in (html_resp.headers.get('content-security-policy') or ''))
        frame = None
        for fr in page.frames:
            if f'/reports/{run_id}/html/' in (fr.url or ''):
                frame = fr
                break
        check('S7 iframe 渲染 HTML 报告内容',
              frame is not None and '测试报告' in frame.content())
        page.screenshot(path=str(ARTIFACTS / 's7_report_detail.png'))

        # ===== 杂项：浏览器控制台无红错 =====
        for err in console_errors:
            print(f'  [console.error] {err[:200]}')
        check('浏览器控制台无 ERROR', len(console_errors) == 0,
              f'{len(console_errors)} 条' if console_errors else '')

        browser.close()

    # ===== 后端日志 ERROR 扫描 =====
    if BACKEND_LOG.exists():
        log_text = BACKEND_LOG.read_bytes().decode('gbk', errors='replace')
        error_lines = [l for l in log_text.splitlines() if 'ERROR' in l]
        check('后端日志无 ERROR', len(error_lines) == 0,
              f'{len(error_lines)} 条' if error_lines else '')
    else:
        print(f'[SKIP] 后端日志不存在: {BACKEND_LOG}')

    # ===== DB 四表验证摘要（验收证据） =====
    if project_id:
        dump = manage_py(
            f"from apps.core.models import Project, ApiToken; "
            f"from apps.ui_auto.models import TestCase, TestReport; "
            f"p=Project.objects.get(id={project_id}); "
            f"print('DBDUMP|Project', p.id, p.name); "
            f"print('DBDUMP|TestCase', TestCase.objects.filter(project_id={project_id}).count()); "
            f"print('DBDUMP|TestReport', [(r.status, r.total, r.passed, r.failed, r.run_pid is not None) "
            f"for r in TestReport.objects.filter(project_id={project_id})]); "
            f"print('DBDUMP|ApiToken', ApiToken.objects.filter(project_id={project_id}, is_active=True).count())"
        )
        for line in dump.splitlines():
            if line.startswith('DBDUMP|'):
                print('  ' + line.replace('DBDUMP|', '[DB] '))

    # ===== 清理 =====
    if project_id and not KEEP:
        manage_py(
            f"from apps.core.services import delete_project; delete_project({project_id});"
            f"print('deleted')"
        )
        print(f'[CLEANUP] 项目 {project_id} 已删除（clients 目录级联清理）')

    passed = sum(1 for _, ok in results if ok)
    print(f"\n===== {passed}/{len(results)} 验收点通过 =====")
    return 0 if passed == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
