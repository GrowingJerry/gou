"""计划验收报告（US-PLAN-03）：合并结果数据源 + Word/PDF 导出。

口径（拍板 Q-2/R-1）：
- 数据与进度页同源（plan_service 合并结果），导出取全量用例（不分页）；
- Word 用 python-docx（与既有报告导出一致）；PDF 用服务端 Playwright headless
  Chromium 渲染同一份 HTML（镜像已含 Chromium 与中文字体，零新增依赖）；
- 报告 HTML 的用户内容一律转义，PDF 渲染收敛在 _render_pdf（单测 patch 该外部边界）。
"""
import logging
from html import escape
from io import BytesIO

from django.utils import timezone
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from playwright.sync_api import sync_playwright

from apps.ui_auto.models import SuiteRun
from apps.ui_auto.serializers import PlanRunSerializer
from apps.ui_auto.services import plan_service

logger = logging.getLogger(__name__)

DEFAULT_PAGE_SIZE = 20
STAGE_STATUS_LABELS = {
    'pending': '待执行',
    'skipped': '已跳过',
    'running': '执行中',
    'passed': '通过',
    'partial': '部分通过',
    'failed': '未通过',
}
TRIGGER_LABELS = dict(SuiteRun.TRIGGER_CHOICES)


def _trigger_label(source) -> str:
    return TRIGGER_LABELS.get(source, source or '')


def _stage_rows(plan_run, results) -> list:
    """报告阶段概览：进度行 + 最近一轮 SuiteRun id（报告跳转口径）。"""
    rows = plan_service.stage_progress_rows(plan_run, results=results)
    for row in rows:
        row['last_suite_run_id'] = row['suite_run_id']
        row['status_display'] = STAGE_STATUS_LABELS.get(row['status'], row['status'])
    return rows


def _known_issues(plan_run) -> list:
    """known_issues 按阶段/用例排序（导出与报告页稳定顺序）。"""
    entries = [entry for entry in (plan_run.known_issues or []) if isinstance(entry, dict)]
    return sorted(entries, key=lambda entry: (entry.get('stage_no') or 0,
                                              entry.get('case_id') or 0))


def _case_rows(plan_run, results, known_index) -> list:
    """摊平全部阶段的合并用例明细（报告页表格 / 导出明细表）。"""
    rows = []
    for stage_no in sorted(results):
        for case in results[stage_no]['cases'].values():
            rows.append({
                'stage_no': stage_no,
                'case_id': case['case_id'],
                'case_name': case['case_name'],
                'status': case['status'],
                'status_display': case['status_display'],
                # #116：本轮最新 TestReport id → 报告页「查看报告」直达
                'report_id': case.get('report_id'),
                'last_suite_run_id': case['suite_run_id'],
                # #116：首失败截图文件名（老客户端无此键 → 前端不显示图）
                'fail_screenshot': (case.get('error_info') or {}).get('fail_screenshot') or '',
                'trigger_source': case['trigger_source'],
                'trigger_source_display': _trigger_label(case['trigger_source']),
                'known_issue': (stage_no, case['case_id']) in known_index,
                'duration_ms': case['duration_ms'],
                'error_message': case['error_message'],
            })
    return rows


def build_plan_report(plan_run, page=None, page_size=None) -> dict:
    """验收报告数据（A-3 数据源）：摘要 + 阶段概览 + 已知问题 + 用例明细分页。

    page/page_size 均缺省时返回全量用例（导出用）；否则按页切片，
    返回 {results, total, page, page_size}。
    """
    results = plan_service.stage_results(plan_run)
    known_issues = _known_issues(plan_run)
    known_index = {(entry.get('stage_no'), entry.get('case_id')) for entry in known_issues}
    stages = _stage_rows(plan_run, results)
    cases = _case_rows(plan_run, results, known_index)

    plan_payload = None
    if plan_run.plan is not None:
        plan = plan_run.plan
        plan_payload = {
            'id': plan.id,
            'name': plan.name,
            'goal': plan.goal,
            'status': plan.status,
            'status_display': plan.get_status_display(),
            'stage_count': len(stages),
        }

    plan_run_payload = dict(PlanRunSerializer(plan_run).data)
    plan_run_payload['known_issues_total'] = len(known_issues)
    plan_run_payload['aborted_by_name'] = (
        plan_run.aborted_by.username if plan_run.aborted_by_id else '')

    total = len(cases)
    if page is None and page_size is None:
        page, page_size = 1, max(total, 1)
    else:
        page = max(1, int(page or 1))
        page_size = max(1, min(int(page_size or DEFAULT_PAGE_SIZE), 100))
    start = (page - 1) * page_size

    return {
        'plan_run': plan_run_payload,
        'plan': plan_payload,
        'stages': stages,
        'known_issues': known_issues,
        'cases': {
            'results': cases[start:start + page_size],
            'total': total,
            'page': page,
            'page_size': page_size,
        },
        'incomplete': plan_run.status in plan_service.PLAN_RUN_RUNNING_STATUSES,
    }


def _meta_pairs(report) -> list:
    """报告头元信息（标签, 值）：导出件与页面同源。"""
    plan_run = report['plan_run'] or {}
    plan = report['plan'] or {}
    duration = plan_run.get('duration_seconds')
    return [
        ('计划名称', plan.get('name') or ''),
        ('计划目标', plan.get('goal') or '-'),
        ('运行轮次', f"第 {plan_run.get('run_no')} 轮"),
        ('运行状态', plan_run.get('status_display') or ''),
        ('触发人', plan_run.get('trigger_by_name') or '-'),
        ('开始时间', _fmt_time(plan_run.get('started_at'))),
        ('结束时间', _fmt_time(plan_run.get('finished_at'))),
        ('耗时', f'{duration} 秒' if duration is not None else '-'),
        ('已知问题', f"{plan_run.get('known_issues_total', 0)} 项"),
        ('终止人', plan_run.get('aborted_by_name') or '-'),
        ('失败原因', plan_run.get('error') or '-'),
        ('生成时间', _fmt_time(timezone.now())),
    ]


def _fmt_time(value) -> str:
    if not value:
        return '-'
    if isinstance(value, str):
        return value.replace('T', ' ')[:19]
    return value.strftime('%Y-%m-%d %H:%M:%S')


def export_docx(report) -> bytes:
    """Word 验收报告（标题 + 元信息 + 阶段概览表 + 用例明细表），返回文件字节流。"""
    document = Document()
    title = document.add_heading(
        f"计划验收报告 - {(report['plan'] or {}).get('name') or ''}", 0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if report.get('incomplete'):
        document.add_paragraph('注意：计划尚未结束，本报告不是最终结论。')

    meta = document.add_table(rows=0, cols=2)
    meta.style = 'Table Grid'
    for label, value in _meta_pairs(report):
        cells = meta.add_row().cells
        cells[0].text = label
        cells[1].text = str(value)

    document.add_heading('阶段概览', level=1)
    stage_headers = ['阶段', '名称', '门禁', '状态', '用例数', '通过', '失败', '阻断',
                     '通过率(%)', '重跑轮次', '已知问题']
    stage_table = document.add_table(rows=1, cols=len(stage_headers))
    stage_table.style = 'Table Grid'
    for index, text in enumerate(stage_headers):
        stage_table.rows[0].cells[index].text = text
    for row in report['stages']:
        cells = stage_table.add_row().cells
        values = [
            row['stage_no'], row['name'] or '-', row['gate_rule_display'],
            row['status_display'], row['total'], row['pass_count'], row['fail_count'],
            row['blocked_count'], row['pass_rate'], row['retry_rounds'],
            row['known_issue_count'],
        ]
        for index, value in enumerate(values):
            cells[index].text = str(value)

    document.add_heading('已知问题', level=1)
    if report['known_issues']:
        for entry in report['known_issues']:
            document.add_paragraph(
                f"阶段 {entry.get('stage_no')} / {entry.get('case_name') or entry.get('case_id')}"
                f"（{entry.get('status')}，标记人 {entry.get('marked_by') or '-'}，"
                f"{_fmt_time(entry.get('marked_at'))}）",
                style='List Bullet')
    else:
        document.add_paragraph('无')

    document.add_heading('用例明细', level=1)
    case_headers = ['阶段', '用例', '状态', '执行来源', '已知问题', '耗时(ms)', '失败原因']
    case_table = document.add_table(rows=1, cols=len(case_headers))
    case_table.style = 'Table Grid'
    for index, text in enumerate(case_headers):
        case_table.rows[0].cells[index].text = text
    for row in report['cases']['results']:
        cells = case_table.add_row().cells
        values = [
            row['stage_no'], row['case_name'], row['status_display'],
            row['trigger_source_display'], '是' if row['known_issue'] else '',
            row['duration_ms'] if row['duration_ms'] is not None else '-',
            row['error_message'] or '',
        ]
        for index, value in enumerate(values):
            cells[index].text = str(value)

    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def export_pdf(report) -> bytes:
    """PDF 验收报告：同一份报告 HTML 交给 headless Chromium 渲染。"""
    return _render_pdf(_render_html(report))


def _render_pdf(html: str) -> bytes:
    """HTML → PDF 字节流（A4，保留背景色）；外部边界，单测 patch 本函数。"""
    playwright = None
    browser = None
    try:
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html, wait_until='load')
        return page.pdf(format='A4', print_background=True)
    finally:
        try:
            if browser is not None:
                browser.close()
        except Exception:
            logger.warning('PDF 渲染浏览器关闭异常（忽略）', exc_info=True)
        try:
            if playwright is not None:
                playwright.stop()
        except Exception:
            logger.warning('PDF 渲染 Playwright 关闭异常（忽略）', exc_info=True)


def _render_html(report) -> str:
    """报告 HTML：全部用户内容经 html.escape 转义后再拼接。"""
    plan = report['plan'] or {}
    plan_run = report['plan_run'] or {}
    meta_rows = ''.join(
        f'<tr><th>{escape(str(label))}</th><td>{escape(str(value))}</td></tr>'
        for label, value in _meta_pairs(report))

    stage_rows = ''.join(
        '<tr>'
        f'<td>{escape(str(row["stage_no"]))}</td>'
        f'<td>{escape(str(row["name"] or "-"))}</td>'
        f'<td>{escape(str(row["gate_rule_display"]))}</td>'
        f'<td>{escape(str(row["status_display"]))}</td>'
        f'<td>{row["total"]}</td>'
        f'<td>{row["pass_count"]}</td>'
        f'<td>{row["fail_count"]}</td>'
        f'<td>{row["blocked_count"]}</td>'
        f'<td>{row["pass_rate"]}</td>'
        f'<td>{row["retry_rounds"]}</td>'
        f'<td>{row["known_issue_count"]}</td>'
        '</tr>'
        for row in report['stages'])

    known_rows = ''.join(
        '<li>'
        f'阶段 {escape(str(entry.get("stage_no")))} / '
        f'{escape(str(entry.get("case_name") or entry.get("case_id")))}'
        f'（{escape(str(entry.get("status") or ""))}，'
        f'标记人 {escape(str(entry.get("marked_by") or "-"))}，'
        f'{escape(_fmt_time(entry.get("marked_at")))}）'
        '</li>'
        for entry in report['known_issues']) or '<li>无</li>'

    case_rows = ''.join(
        '<tr>'
        f'<td>{escape(str(row["stage_no"]))}</td>'
        f'<td>{escape(str(row["case_name"]))}</td>'
        f'<td>{escape(str(row["status_display"]))}</td>'
        f'<td>{escape(str(row["trigger_source_display"]))}</td>'
        f'<td>{escape("是" if row["known_issue"] else "")}</td>'
        f'<td>{escape(str(row["duration_ms"] if row["duration_ms"] is not None else "-"))}</td>'
        f'<td>{escape(str(row["error_message"] or ""))}</td>'
        '</tr>'
        for row in report['cases']['results'])

    incomplete = ('<p class="warning">注意：计划尚未结束，本报告不是最终结论。</p>'
                  if report.get('incomplete') else '')
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>计划验收报告</title>
<style>
body {{ font-family: "WenQuanYi Zen Hei", "Microsoft YaHei", sans-serif; font-size: 12px; color: #1f2430; }}
h1 {{ font-size: 20px; text-align: center; }}
h2 {{ font-size: 15px; margin: 16px 0 8px; }}
table {{ width: 100%; border-collapse: collapse; margin-bottom: 12px; }}
th, td {{ border: 1px solid #c9ced8; padding: 4px 6px; text-align: left; vertical-align: top; }}
th {{ background: #eef1f6; }}
.warning {{ color: #b26a00; }}
</style></head><body>
<h1>计划验收报告 - {escape(str(plan.get('name') or ''))}</h1>
{incomplete}
<table>{meta_rows}</table>
<h2>阶段概览</h2>
<table><thead><tr><th>阶段</th><th>名称</th><th>门禁</th><th>状态</th><th>用例数</th>
<th>通过</th><th>失败</th><th>阻断</th><th>通过率(%)</th><th>重跑轮次</th><th>已知问题</th></tr></thead>
<tbody>{stage_rows}</tbody></table>
<h2>已知问题</h2>
<ul>{known_rows}</ul>
<h2>用例明细</h2>
<table><thead><tr><th>阶段</th><th>用例</th><th>状态</th><th>执行来源</th><th>已知问题</th>
<th>耗时(ms)</th><th>失败原因</th></tr></thead>
<tbody>{case_rows}</tbody></table>
<p>运行轮次：第 {escape(str(plan_run.get('run_no')))} 轮；运行状态：{escape(str(plan_run.get('status_display') or ''))}</p>
</body></html>"""
