# -*- coding: utf-8 -*-
"""AI 录制前端入口 E2E（Playwright，2.5.1 + 2.5.2）。

覆盖：登录 → AI 录制按钮（存在/可用）→ 对话框（标题/提示）→ 提交 → 跳转 ?mode=ai
      → AI 状态卡片 → 注入步骤 → UI 停止录制（自动提交 AI 任务）→ 等待生成
      → diff 对话框自动打开（双面板）→ 关闭重开 → 选用例 → 确认回填 → ORM 验证
前置：
  1. 后端服务（8000）+ 前端 dev server（5173）已启动
  2. qcluster 已启动（manage.py qcluster；UI 停止会真实提交 AI 任务）
  3. 本地 Ollama 可用（无则 SKIP）
  4. testuser/Test@123456 + 至少一个项目
注意：创建会话会真实启动服务端 headed 浏览器；清理含停止/删除/落盘脚本清除。
用法：cd backend && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/e2e/ai_record_ui_check.py
"""
import os

os.environ.setdefault('DJANGO_ALLOW_ASYNC_UNSAFE', 'true')

import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')

import django

django.setup()

import requests  # noqa: E402
from django.contrib.auth.models import User  # noqa: E402

from apps.core.models import Project  # noqa: E402
from apps.core.ai_service.providers.ollama import OllamaProvider  # noqa: E402

FRONTEND_BASE = 'http://localhost:5173'
BACKEND_BASE = 'http://127.0.0.1:8000'
USERNAME = 'testuser'
PASSWORD = os.environ.get('E2E_PASSWORD', 'Test@123456')
SESSION_NAME = 'E2E AI 测试会话'


def stop_session_via_api(session_id):
    """停止录制会话（回收服务端 headed 浏览器）。"""
    s = requests.Session()
    r = s.get(f'{BACKEND_BASE}/api/v1/auth/csrf/')
    csrf = r.json()['data']['csrfToken']
    s.post(f'{BACKEND_BASE}/api/v1/auth/login/',
           json={'username': USERNAME, 'password': PASSWORD},
           headers={'X-CSRFToken': csrf})
    r = s.get(f'{BACKEND_BASE}/api/v1/auth/csrf/')
    csrf = r.json()['data']['csrfToken']
    s.post(f'{BACKEND_BASE}/api/v1/ui/record-sessions/{session_id}/stop/',
           headers={'X-CSRFToken': csrf})


def main():
    print('=== AI 录制前端入口 E2E（2.5.1） ===')

    available, reason = OllamaProvider.is_available()
    if not available:
        print(f'⏭️  SKIP：{reason}')
        return 0

    user = User.objects.filter(username=USERNAME).first()
    project = Project.objects.first()
    if not user or not project:
        print('❌ 缺少测试数据')
        return 1

    # 预置目标用例（2.5.2：diff 回填目标；无则用例下拉为空）
    from apps.ui_auto.models import TestCase
    target_case = TestCase.objects.create(
        project=project, name='E2E AI 回填目标用例', created_by=user)
    print(f'✅ 目标用例预置: #{target_case.id}')

    try:
        r = requests.get(f'{FRONTEND_BASE}/login', timeout=5)
        r.raise_for_status()
    except Exception as e:
        target_case.delete()
        print(f'⏭️  SKIP：前端服务不可达（{FRONTEND_BASE}）：{e}')
        return 0

    from playwright.sync_api import sync_playwright

    session_id = None
    ui_stopped = False  # UI 已停止会话（清理时跳过 API 停止）
    rc = 0
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context().new_page()
        try:
            # 登录
            page.goto(f'{FRONTEND_BASE}/login', wait_until='networkidle')
            page.fill('input[type="text"], input[placeholder*="账号"], input[placeholder*="用户"]', USERNAME)
            page.fill('input[type="password"]', PASSWORD)
            page.click('button:has-text("登录"), button:has-text("登 录")')
            page.wait_for_url('**/portal', timeout=15000)
            print('✅ 登录成功')

            # 进入用例列表
            page.goto(f'{FRONTEND_BASE}/ui-auto/projects/{project.id}/cases',
                      wait_until='networkidle')
            page.wait_for_timeout(1500)

            # AI 录制按钮存在且可用
            ai_btn = page.locator('button:has-text("AI 录制")')
            assert ai_btn.count() == 1, 'AI 录制按钮不存在'
            print('✅ AI 录制按钮存在')
            assert not ai_btn.is_disabled(), 'AI 录制按钮被禁用（检查 Provider 配置）'
            print('✅ AI 录制按钮可用')

            # 点击打开对话框
            ai_btn.click()
            page.wait_for_timeout(600)
            body_text = page.locator('body').inner_text()
            assert '开始 AI 录制' in body_text, '对话框标题不对'
            assert '自动调用 AI 生成脚本' in body_text, '对话框提示文案不对'
            print('✅ AI 录制对话框可打开（标题 + 提示正确）')

            # 填表并提交（真实启动录制浏览器）
            page.fill('.el-dialog:visible input[placeholder*="登录流程"]', SESSION_NAME)
            # 环境默认已填第一个项目环境；尝试点选第一个可见选项做 UI 覆盖验证，失败不阻断
            try:
                page.locator('.el-dialog:visible .el-select').click()
                page.wait_for_timeout(400)
                opt = page.locator('.el-select-dropdown__item:visible').first
                if opt.count() > 0:
                    opt.click(timeout=3000)
                    page.wait_for_timeout(300)
                else:
                    page.keyboard.press('Escape')
            except Exception:
                page.keyboard.press('Escape')
            page.locator('.el-dialog:visible button:has-text("开始录制")').click()

            # 验证跳转带 mode=ai（等待 URL 变化：服务端启动 headed 浏览器可能超过 3s）
            try:
                page.wait_for_url('**/record-sessions/**', timeout=20000)
            except Exception:
                # 诊断：表单校验错误 / 后端响应 / 全局消息
                try:
                    errs = page.locator('.el-form-item__error:visible').all_inner_texts()
                    msgs = page.locator('.el-message:visible').all_inner_texts()
                    dlg_visible = page.locator('.el-dialog:visible').count()
                    print(f'   [诊断] 表单错误: {errs} | 全局消息: {msgs} | 可见对话框数: {dlg_visible}')
                    page.screenshot(path='tests/e2e/.tmp_ai_record_fail.png')
                except Exception:
                    pass
            current_url = page.url
            assert 'record-sessions' in current_url, f'未跳转: {current_url}'
            assert 'mode=ai' in current_url, f'URL 未带 mode=ai: {current_url}'
            print(f'✅ 跳转成功: {current_url}')
            session_id = int(current_url.split('record-sessions/')[1].split('?')[0])

            # AI 状态卡片显示
            page.wait_for_timeout(1000)
            assert 'AI 录制模式' in page.locator('body').inner_text(), 'AI 状态卡片未显示'
            print('✅ AI 状态卡片显示正常')

            # ========== 步骤 6（2.5.2）：停止录制 → AI 生成 → diff 预览 → 回填 ==========
            # 注入录制步骤（ORM，模拟用户操作产出；空步骤不会触发 AI 提交。
            # 注意：录制器启动时已自动捕获初始页 open（seq 从现有最大值续接，避免 unique 冲突）
            from django.db.models import Max
            from apps.ui_auto.models import RecordSession, RecordStep
            rec_session = RecordSession.objects.get(id=session_id)
            base_seq = rec_session.steps.aggregate(m=Max('seq'))['m'] or 0
            for i, sd in enumerate([
                {'action': 'click', 'method': 'css selector', 'value': '#more'},
                {'action': 'assert_text', 'method': 'css selector',
                 'value': 'body', 'input_value': 'Example'},
            ], start=1):
                RecordStep.objects.create(session=rec_session, seq=base_seq + i, **sd)
            print(f'✅ 已注入 2 个录制步骤（从 seq={base_seq + 1} 续接）')

            # UI 停止录制（触发自动提交 AI 任务；需 qcluster + Ollama）
            page.locator('button:has-text("停止录制")').click()
            page.wait_for_timeout(500)
            page.locator('.el-message-box button:has-text("确定停止")').click()
            ui_stopped = True
            print('✅ 已停止录制（AI 任务自动提交）')

            # 等待 AI 生成完成（真实 LLM，最多 120s）
            page.wait_for_selector('button:has-text("查看 AI 生成结果")', timeout=120000)
            print('✅ AI 生成完成，「查看 AI 生成结果」按钮出现')

            # diff 对话框已自动打开（success 分支自动 visible=true），直接断言
            page.wait_for_timeout(800)
            body = page.locator('body').inner_text()
            assert 'AI 生成脚本预览' in body, 'diff 对话框未自动打开'
            assert '原始录制步骤' in body, '左侧面板缺失'
            assert 'AI 生成脚本（可编辑）' in body, '右侧面板缺失'
            # textarea 内容不在 inner_text 中，需读 input_value
            steps_text = page.locator('.diff-textarea.readonly textarea').input_value()
            assert '"action"' in steps_text, f'JSON 内容未展示: {steps_text[:100]}'
            script_text = page.locator('.diff-textarea.editable textarea').input_value()
            assert 'def run' in script_text, f'生成脚本为空: {script_text[:100]}'
            print('✅ diff 对话框自动打开（左右面板 + JSON/脚本内容齐全）')

            # 关闭后重新打开（「稍后处理」→「查看 AI 生成结果」）
            page.locator('.el-dialog:visible button:has-text("稍后处理")').click()
            page.wait_for_timeout(600)
            page.locator('button:has-text("查看 AI 生成结果")').first.click()
            page.wait_for_timeout(800)
            assert 'AI 生成脚本预览' in page.locator('body').inner_text(), '重新打开失败'
            print('✅ 对话框关闭后可重新打开')

            # 选择目标用例（visible 作用域防隐藏下拉干扰）
            page.locator('.el-dialog:visible .el-select').click()
            page.wait_for_timeout(500)
            page.locator('.el-select-dropdown__item:visible').first.click(timeout=5000)
            page.wait_for_timeout(300)
            print('✅ 目标用例已选择')

            # 确认回填
            page.locator('.el-dialog:visible button:has-text("确认回填")').click()
            page.wait_for_timeout(2500)
            print('✅ 确认回填执行')

            # ORM 验证用例 script_name 更新
            target_case.refresh_from_db()
            assert (target_case.script_name.startswith('recorded_')
                    or target_case.script_name.startswith('ai_')), \
                f'用例 script_name 未更新: {target_case.script_name}'
            print(f'✅ 用例 script_name 更新为: {target_case.script_name}')

            print('\n🎉 AI 录制前端入口 E2E 通过（含 diff 预览 + 回填）')
        except Exception as e:
            print(f'❌ E2E 失败: {e}')
            rc = 1
        finally:
            browser.close()

    # 清理：停止（回收服务端 headed 浏览器）→ 删会话 → 删用例 + 落盘脚本 → psutil 标签兜底
    from apps.ui_auto.models import RecordSession
    touched_ids = set()
    if session_id:
        touched_ids.add(session_id)
    # 跳转前失败时 session_id 未知：按名称兜底查找，避免只删库不杀浏览器导致进程泄漏
    for s in RecordSession.objects.filter(name=SESSION_NAME, project=project):
        touched_ids.add(s.id)
    for sid in touched_ids:
        if sid == session_id and ui_stopped:
            continue  # UI 已停止
        try:
            stop_session_via_api(sid)
        except Exception as e:
            print(f'⚠️  停止会话 #{sid} 异常（继续清理）: {e}')
    if touched_ids:
        print(f'🧹 会话 {sorted(touched_ids)} 已停止')
    RecordSession.objects.filter(name=SESSION_NAME, project=project).delete()
    # psutil 兜底：按 --uitest-record-session=<id> 标签强杀可能残留的浏览器进程
    #（多 runserver 实例并存时停止请求可能落空（浏览器句柄在另一进程内存中），导致泄漏）
    try:
        import psutil
        for proc in psutil.process_iter(['pid', 'cmdline']):
            try:
                cmdline = ' '.join(proc.info['cmdline'] or []).lower()
                if 'ms-playwright' in cmdline and any(
                        f'--uitest-record-session={sid}' in cmdline for sid in touched_ids):
                    proc.terminate()
                    proc.wait(timeout=5)
                    print(f'🧹 兜底清理残留浏览器进程 PID {proc.pid}')
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.TimeoutExpired):
                continue
    except ImportError:
        pass
    # 落盘脚本（recorded_<sid>_<cid>.py）
    from django.conf import settings as _settings
    cases_dir = Path(_settings.BASE_DIR.parent / 'clients' / f'client_{project.id}' / 'cases')
    for f in cases_dir.glob(f'recorded_*_{target_case.id}.py'):
        try:
            f.unlink()
        except Exception:
            pass
    target_case.delete()
    print('🧹 清理完成')

    return rc


if __name__ == '__main__':
    sys.exit(main())
