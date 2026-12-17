"""New workspace workflows on a disposable DB. Run after building the Vue bundle."""

import json
import os
import re
import secrets
from datetime import timedelta
from pathlib import Path
from unittest import skipUnless

from apps.core.models import Project
from apps.core.tests.factories import create_supervisor
from apps.test_mgmt.models import ReportArtifact, TodoItem, WorkLog
from django.test import LiveServerTestCase
from django.utils import timezone
from playwright.sync_api import expect, sync_playwright


@skipUnless(
    os.environ.get("QUALITY_BROWSER_TEST") == "1",
    "requires built Vue frontend and local Chromium",
)
class WorkspaceBrowserTest(LiveServerTestCase):
    host = "127.0.0.1"

    def test_plan_dialog_shares_login_controls_in_both_themes(self):
        password = secrets.token_urlsafe(20)
        user = create_supervisor("control-theme-qa", password)
        project = Project.objects.create(name="表单主题验收", owner=user)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel=os.environ.get("QUALITY_BROWSER_CHANNEL") or None)
            for theme, width in (("light", 1440), ("dark", 390)):
                with self.subTest(theme=theme):
                    page = browser.new_page(color_scheme=theme, reduced_motion="reduce",
                                            viewport={"width": width, "height": 900})
                    page.goto(self.live_server_url + "/login")
                    field = page.get_by_label("用户名", exact=True)
                    submit = page.locator(".login-submit")
                    expect(submit).to_be_visible()
                    field_bg, border = field.evaluate(
                        "el => [getComputedStyle(el).backgroundColor, getComputedStyle(el).borderTopColor]"
                    )
                    button_radius = submit.evaluate("el => getComputedStyle(el).borderTopLeftRadius")
                    submit.click()
                    error = page.locator("#username-error")
                    expect(error).to_be_visible()
                    error_color = error.evaluate("el => getComputedStyle(el).color")
                    field.fill(user.username)
                    page.get_by_label("密码", exact=True).fill(password)
                    submit.click()
                    page.wait_for_url("**/portal")
                    page.goto(f"{self.live_server_url}/ui-auto/projects/{project.pk}/plans")
                    page.get_by_role("button", name="新建计划").first.click()
                    dialog = page.get_by_role("dialog", name="新建计划")
                    wrapper = dialog.locator(".el-input__wrapper").first
                    expect(wrapper).to_have_css("background-color", field_bg)
                    expect(wrapper).to_have_css("box-shadow", re.compile(re.escape(border)))
                    expect(dialog.get_by_role("button", name="确定")).to_have_css("border-radius", button_radius)
                    dialog.get_by_placeholder("如：夜间回归计划").focus()
                    expect(wrapper).to_have_css("outline-width", "2px")
                    dialog.get_by_role("button", name="确定").click()
                    expect(dialog.locator(".el-form-item__error")).to_have_css("color", error_color)
                    panel = page.locator(".el-dialog:visible").bounding_box()
                    self.assertGreaterEqual(panel["x"], 0)
                    self.assertLessEqual(panel["x"] + panel["width"], width + 1)
                    dialog.get_by_role("button", name="取消").click()
                    expect(dialog).to_be_hidden()
                    page.close()
            browser.close()

    def test_login_create_dataset_open_report(self):
        password = secrets.token_urlsafe(20)
        user = create_supervisor("browser-qa", password)
        project = Project.objects.create(name="验收项目", owner=user)
        other = Project.objects.create(name="另一验收项目", owner=user)
        report = ReportArtifact.objects.create(
            project=project, name="验收执行记录", status="failed", total=1, failed=1
        )
        todo = TodoItem.objects.create(
            project=project, owner=user, title="核对验收执行记录",
            payload={"report_id": report.pk, "requires_review": True},
        )
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                channel=os.environ.get("QUALITY_BROWSER_CHANNEL") or None
            )
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(self.live_server_url + "/data-factory")
            page.get_by_placeholder("请输入用户名").fill(user.username)
            page.get_by_placeholder("请输入密码").fill(password)
            page.locator("button[type=submit]").click()
            picker = page.get_by_role("combobox", name="切换当前项目")
            expect(picker).to_be_enabled(timeout=15000)
            expect(page.get_by_text("请先选择项目", exact=True)).to_be_visible()
            picker.select_option(str(project.pk))
            page.get_by_role("button", name="新建数据配方").click()
            page.get_by_label("数据集名称").fill("浏览器创建的数据集")
            page.get_by_role("button", name="预览数据").click()
            page.get_by_role("button", name="保存数据集").click()
            expect(page.get_by_text("浏览器创建的数据集", exact=True)).to_be_visible()
            page.reload()
            expect(page.get_by_text("浏览器创建的数据集", exact=True)).to_be_visible()
            page.goto(f"{self.live_server_url}/my-todos?project={project.pk}&record={todo.pk}")
            todo_detail = page.get_by_role("dialog", name="记录详情")
            todo_detail.get_by_role("link", name="查看关联报告", exact=True).click()
            expect(page.get_by_role("dialog", name="验收执行记录")).to_be_visible()
            page.go_back()
            todo_detail.get_by_role("button", name="完成核对", exact=True).click()
            confirmation = page.get_by_role("dialog", name="完成核对")
            confirmation.locator("textarea").fill("已核对实际执行记录")
            confirmation.get_by_role("button", name="确定", exact=True).click()
            expect(todo_detail.get_by_text("已完成", exact=True)).to_be_visible()
            expect(todo_detail.get_by_text("已核对实际执行记录", exact=True)).to_be_visible()
            page.keyboard.press("Escape")
            page.get_by_role("link", name="数据工厂", exact=True).click()
            picker.select_option(str(other.pk))
            expect(page.get_by_text("暂无已保存的数据批次", exact=True)).to_be_visible()
            page.go_back()
            page.get_by_role("button", name="浏览器创建的数据集", exact=True).click()
            expect(page.get_by_label("数据集名称")).to_have_value("浏览器创建的数据集")
            page.go_forward()
            expect(page.get_by_text("暂无已保存的数据批次", exact=True)).to_be_visible()
            expect(page.get_by_label("数据集名称")).not_to_have_value("浏览器创建的数据集")
            page.get_by_role("link", name="自动部署", exact=True).click()
            deployment_nav = page.get_by_role("navigation", name="部署类型")
            legacy = deployment_nav.get_by_role("link", name="前端预发布")
            expect(legacy).to_have_attribute("aria-current", "page")
            expect(page.get_by_role("heading", name="部署计划")).to_be_visible()
            application = deployment_nav.get_by_role("link", name="应用测试环境")
            application.click()
            expect(application).to_have_attribute("aria-current", "page")
            expect(page.get_by_role("heading", name="测试环境", exact=True)).to_be_visible()
            page.go_back()
            expect(legacy).to_have_attribute("aria-current", "page")
            expect(page.get_by_role("heading", name="部署计划")).to_be_visible()
            page.get_by_role("link", name="接口测试", exact=True).click()
            expect(page.get_by_role("tab")).to_have_text(["运行记录", "送测契约与执行", "场景与配置", "原始证据"])
            page.get_by_role("tab", name="场景与配置").click()
            expect(page.get_by_role("button", name="新建请求集合", exact=True)).to_be_visible()
            page.set_viewport_size({"width": 390, "height": 844})
            page.get_by_role("link", name="AI 校验测试用例").click()
            page.get_by_label("用例标题").fill("验收取消订单")
            page.get_by_role("button", name="运行本地规则检查").click()
            expect(page.get_by_role("heading", name="校对问题与修订建议")).to_be_visible()
            expect(page.get_by_text(re.compile(r"已检查 1 条用例 · [1-9]\d* 项提示"))).to_be_visible()
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            browser.close()


@skipUnless(
    os.environ.get("QUALITY_BROWSER_TEST") == "1",
    "requires built Vue frontend and local Chromium",
)
class WorkLogBrowserTest(LiveServerTestCase):
    host = "127.0.0.1"

    def test_recognize_review_save_calendar_correct_and_void(self):
        password = secrets.token_urlsafe(20)
        user = create_supervisor("worklog-browser-qa", password)
        project = Project.objects.create(name="工作台浏览器验收", owner=user)
        task = TodoItem.objects.create(
            project=project, owner=user, title="合同指标一致性核对", due_at=timezone.now() + timedelta(days=1),
            payload={"stage": "configuration", "requires_review": True},
        )
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel=os.environ.get("QUALITY_BROWSER_CHANNEL") or None)
            page = browser.new_page(viewport={"width": 1440, "height": 960})
            page.goto(self.live_server_url + "/workspace?project=" + str(project.pk))
            page.get_by_placeholder("请输入用户名").fill(user.username)
            page.get_by_placeholder("请输入密码").fill(password)
            page.locator("button[type=submit]").click()
            page.get_by_role("button", name="记录工作", exact=True).click()
            page.get_by_role("textbox", name="工作记录原文*").fill(
                "今天在工作台浏览器验收的配置项测试处理了合同指标一致性核对，花了2.5小时；成果：登记差异。"
            )
            page.get_by_role("button", name="识别并预填").click()
            dialog = page.get_by_role("dialog", name="确认工作记录")
            expect(dialog.get_by_label("所属项目*")).to_have_value(str(project.pk))
            expect(dialog.get_by_label("关联任务*")).to_have_value(str(task.pk))
            expect(dialog.get_by_label("实际工时（小时，可选）")).to_have_value("2.5")
            expect(dialog.get_by_label("成果说明*")).to_have_value("登记差异。")
            self.assertFalse(WorkLog.objects.filter(project=project).exists())
            dialog.get_by_role("button", name="确认保存并同步").click()
            expect(page.get_by_text("工作记录已保存", exact=False)).to_be_visible()
            saved = WorkLog.objects.get(project=project, created_by=user)
            self.assertEqual(saved.task_id, task.pk)
            self.assertFalse(saved.pm_task_id)
            page.get_by_role("button", name="团队日历型").click()
            expect(page.get_by_role("heading", name="日历关联记录")).to_be_visible()
            page.get_by_role("button", name="快速记录型").click()
            page.get_by_role("button", name=re.compile("今天在工作台浏览器验收完成")).click()
            expect(page.get_by_role("textbox", name="工作记录原文")).to_have_value(re.compile("成果：补齐核对记录"))
            page.get_by_role("tab", name="工作日历").click()
            page.get_by_role("button", name="周", exact=True).click()
            expect(page.get_by_role("button", name="下周", exact=True)).to_be_visible()
            page.get_by_role("button", name="月", exact=True).click()
            page.get_by_role("button", name="下月").click()
            expect(page.get_by_role("button", name=re.compile("^记录 · .*合同指标一致性核对"))).not_to_be_visible()
            page.get_by_role("button", name="今天", exact=True).click()
            page.get_by_role("button", name="日", exact=True).click()
            page.get_by_role("button", name=re.compile("^记录 · .*合同指标一致性核对")).click()
            detail = page.get_by_role("dialog", name="工作记录详情")
            detail.get_by_role("button", name="查看统计").click()
            expect(page.get_by_label("起始日期")).to_have_value(timezone.localdate().isoformat())
            expect(page.get_by_label("结束日期")).to_have_value(timezone.localdate().isoformat())
            page.get_by_text("查看图表明细与统计口径").click()
            expect(page.get_by_role("columnheader", name="已填工时（小时）")).to_be_visible()
            expect(page.get_by_label("每日记录明细").get_by_role("cell", name="2.5")).to_be_visible()
            page.get_by_role("tab", name="工作记录").click()
            page.get_by_role("button", name="查看 / 更正").click()
            detail.get_by_role("button", name="查看关联任务").click()
            context = page.get_by_role("dialog", name=task.title)
            expect(context.get_by_role("heading", name="关联工作记录 1")).to_be_visible()
            context.get_by_role("button", name="记录进展").click()
            expect(dialog.get_by_label("关联任务*")).to_have_value(str(task.pk))
            dialog.get_by_role("button", name="取消").click()
            expect(context).not_to_be_visible()
            page.get_by_role("button", name="查看 / 更正").click()
            detail.get_by_role("button", name="查看关联任务").click()
            context.get_by_role("link", name="打开关联待办").click()
            page.get_by_role("link", name="查看任务关联的工作记录").click()
            expect(page.get_by_text("当前仅显示关联任务", exact=False)).to_be_visible()
            with page.expect_download() as download_info:
                page.get_by_role("button", name="导出工作记录").click()
            exported = json.loads(Path(download_info.value.path()).read_text())
            self.assertEqual(exported["work_logs"][0]["outcome"], "登记差异。")
            page.get_by_role("button", name="查看 / 更正").click()
            detail.get_by_role("button", name="更正记录").click()
            correction = page.get_by_role("dialog", name="更正工作记录")
            correction.get_by_label("修改原因*").fill("补充验收证据")
            correction.get_by_label("成果说明*").fill("复核差异并归档证据")
            correction.get_by_role("button", name="保存更正并留痕").click()
            page.get_by_role("button", name="查看 / 更正").click()
            detail = page.get_by_role("dialog", name="工作记录详情")
            expect(detail.get_by_text("复核差异并归档证据")).to_be_visible()
            detail.get_by_role("button", name="作废").click()
            cancellation = page.get_by_role("dialog", name="作废工作记录")
            cancellation.get_by_label("作废原因*").fill("演示数据重复")
            cancellation.get_by_role("button", name="确认作废").click()
            expect(page.get_by_text("工作记录已作废", exact=False)).to_be_visible()
            result = WorkLog.objects.get(project=project, created_by=user)
            self.assertIsNotNone(result.voided_at)
            self.assertEqual(result.corrections[0]["reason"], "补充验收证据")
            page.get_by_role("checkbox", name="显示作废记录").check()
            expect(page.get_by_text("已作废", exact=False).last).to_be_visible()
            page.set_viewport_size({"width": 390, "height": 844})
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 390)
            main = page.locator("#platform-main")
            self.assertTrue(main.evaluate("element => element.scrollWidth <= element.clientWidth"))
            page.get_by_role("tab", name="工作日历").click()
            page.get_by_role("button", name="记一笔").click()
            manual = page.get_by_role("dialog", name="确认工作记录")
            manual.get_by_label("工作内容*").fill("人工新增工作记录")
            manual.get_by_label("成果说明*").fill("仅登记过程，不影响验证状态")
            manual.get_by_role("button", name="确认保存并同步").click()
            expect(page.get_by_text("工作记录已保存，当前筛选范围未包含这条记录。", exact=True)).to_be_visible()
            page.get_by_role("button", name="清除任务条件").click()
            expect(page.get_by_role("button", name=re.compile("^记录 · 人工新增工作记录"))).to_be_visible()
            page.get_by_role("tab", name="数据分析").click()
            expect(page.get_by_role("heading", name="人员工作记录分布")).to_be_visible()
            page.reload()
            expect(page.get_by_role("tab", name="数据分析")).to_have_attribute("aria-selected", "true")
            page.get_by_role("button", name="重置").click()
            expect(page.get_by_role("combobox", name="项目", exact=True)).to_have_value("")
            expect(page.get_by_label("测试阶段")).to_have_value("")
            task.refresh_from_db()
            self.assertEqual(task.status, "pending")
            browser.close()
