"""HTML 报告生成器（替代旧 WQRFhtmlRunner）。支持嵌入截图、用例步骤、统计数据。"""
import base64
import logging
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Optional  # noqa: F401

try:  # 包模式（客户端以 public 包导入）
    from .shot_group import group_same_shots
except ImportError:  # 脚本直跑：client_runtime/public 在 sys.path
    from shot_group import group_same_shots

try:  # US-METRICS-03：中文步骤口径（与 service 同源）
    from .step_labels import label_for_step
except ImportError:  # 脚本直跑
    from step_labels import label_for_step

logger = logging.getLogger(__name__)

_ACTIVE_SOURCE_STEP = None


@contextmanager
def source_step(step_id, step_seq):
    global _ACTIVE_SOURCE_STEP
    previous = _ACTIVE_SOURCE_STEP
    _ACTIVE_SOURCE_STEP = {'source_step_id': step_id, 'source_step_seq': step_seq}
    try:
        yield
    finally:
        _ACTIVE_SOURCE_STEP = previous


class HTMLReportGenerator:
    def __init__(self, report_dir: str = './reports', run_id=None, labels=None):
        self.report_dir = Path(report_dir)
        self.report_dir.mkdir(parents=True, exist_ok=True)
        self.steps = []
        self.screenshots = []
        self.run_id = run_id
        self.labels = labels or {}

    def set_labels(self, labels):
        """US-METRICS-03：外部（服务端映射缓存）注入口径表；缺省用内置表。"""
        self.labels = labels or {}

    def add_step(self, action: str, target: str, result: str, screenshot: Optional[str] = None,
                 element_name: str = '', value: str = ''):
        """添加执行步骤（screenshot 为截图文件路径，渲染时 base64 内嵌缩略图）

        element_name（US-METRICS-03）：元素库绑定的中文名，供句式「点击『登录按钮』」；
        内联定位步骤为空，句式回退定位摘要。
        value：句式「值」位（按键名 / 断言期望值）；容错包装行的结果只有「成功（第 N 次
        尝试）」，值必须由执行侧显式带出，否则报告只剩定位摘要。
        """
        step = {
            'action': action,
            'target': target,
            'result': result,
            'screenshot': screenshot,
            'element_name': element_name or '',
            'value': value or '',
            'time': datetime.now().strftime('%H:%M:%S'),
        }
        self.steps.append(step)
        self._append_step_jsonl(step)

    def _append_step_jsonl(self, step: dict):
        """步骤流落盘（US-VERIFY-01 试跑轮询数据面）：reports/run_<run_id>/steps.jsonl。

        平台执行时服务端与执行器共享文件系统，服务端轮询直读（BR-2 最新落库步骤
        ≈正在跑）。无 run_id（本地调试）不写；任何失败不阻断主流程。
        """
        if not self.run_id:
            return
        try:
            import json as _json
            run_dir = self.report_dir / f'run_{self.run_id}'
            run_dir.mkdir(parents=True, exist_ok=True)
            record = {
                'seq': len(self.steps),
                'action': step['action'],
                'target': step['target'],
                'result': step['result'],
                'ok': not str(step['result']).startswith('失败'),
                'screenshot': str(step['screenshot']) if step.get('screenshot') else '',
                'time': step['time'],
            }
            # US-METRICS-03：additive 字段（旧服务端忽略；句式取元素名/展示值）
            if step.get('element_name'):
                record['element_name'] = step['element_name']
            if step.get('value'):
                record['value'] = step['value']
            if _ACTIVE_SOURCE_STEP:
                record.update(_ACTIVE_SOURCE_STEP)
            with open(run_dir / 'steps.jsonl', 'a', encoding='utf-8') as f:
                f.write(_json.dumps(record, ensure_ascii=False) + '\n')
        except Exception as e:  # noqa: BLE001 落盘失败仅降级（轮询无步骤流），不影响执行
            logger.warning(f'步骤流落盘失败（不影响执行）: {e}')

    def _render_step_screenshot(self, step: dict) -> str:
        """渲染步骤截图单元格：base64 内嵌缩略图（单文件可分发）；无图/读失败 → '-'

        #91-C：组内非首行折叠为「同上 ⤴」（不读图）；组头加「步骤 N-M 同画面（K 步）」角标。
        """
        group = step.get('group') or {}
        if group and not group.get('head'):
            return '<span class="same-shot">同上 ⤴</span>'
        badge = ''
        if group.get('head'):
            badge = (
                '<div class="group-badge">步骤 '
                f'{group.get("start", "?")}-{group.get("end", "?")} '
                f'同画面（{group.get("size", 1)} 步）</div>'
            )
        shot = step.get('screenshot')
        if not shot:
            return badge or '-'
        try:
            b64 = base64.b64encode(Path(shot).read_bytes()).decode('ascii')
            return (f'{badge}<img src="data:image/png;base64,{b64}" '
                    f'style="max-width:220px;border-radius:4px;" loading="lazy" />')
        except Exception:
            return badge or '-'

    def _render_step_row(self, step: dict) -> str:
        """渲染单条步骤行：操作列=step_labels 中文句式（US-METRICS-03，未知动作原文）；
        result 以「失败」开头的行加 class="fail" 浅红底标红（对齐前端试跑 .failed 观感）；
        以「失败-已继续」开头的行（US-FAULT-01 失败但已续跑）加 class="fail continued" 橙底。"""
        action_text = label_for_step(step, labels=self.labels)
        result = str(step['result'])
        if result.startswith('失败-已继续'):
            row_class = ' class="fail continued"'
        elif result.startswith('失败'):
            row_class = ' class="fail"'
        else:
            row_class = ''
        return (f'<tr{row_class}><td>{step["time"]}</td><td>{action_text}</td>'
                f'<td>{step["target"]}</td><td>{step["result"]}</td>'
                f'<td>{self._render_step_screenshot(step)}</td></tr>')

    def add_screenshot(self, step_name: str, screenshot_path, inline: bool = False):
        """记录截图到报告（1.10.1）。

        - step_name: 截图对应的步骤/场景名称
        - screenshot_path: 截图文件绝对路径
        - inline: True 时以 base64 内嵌（报告单文件可独立分发）；False 时用相对路径引用。
          文件读取失败时自动降级为路径引用。
        """
        screenshot_path = Path(screenshot_path)
        try:
            rel_path = str(screenshot_path.relative_to(self.report_dir))
        except ValueError:
            rel_path = str(screenshot_path)

        item = {
            'step_name': step_name,
            'path': rel_path,
            'timestamp': datetime.now().strftime('%H:%M:%S'),
            'inline': inline,
        }
        if inline:
            try:
                item['base64'] = base64.b64encode(screenshot_path.read_bytes()).decode('ascii')
            except Exception:
                item['inline'] = False  # 读不到文件：降级为路径引用
        self.screenshots.append(item)

    def _render_screenshots_section(self) -> str:
        """渲染报告底部的「截图记录」区域（含失败截图与手动截图；无截图时返回空字符串）。"""
        if not self.screenshots:
            return ''

        html = '''
<div class="screenshots-section">
  <h2>📸 截图记录（含失败截图）</h2>
  <div class="screenshots-grid">'''
        for s in self.screenshots:
            src = (f'data:image/png;base64,{s["base64"]}'
                   if s.get('inline') and s.get('base64') else s['path'])
            html += f'''
    <div class="screenshot-item">
      <div class="screenshot-label">
        <strong>{s["step_name"]}</strong>
        <span class="screenshot-time">{s["timestamp"]}</span>
      </div>
      <img src="{src}" alt="{s["step_name"]}" loading="lazy" />
    </div>'''
        html += '''
  </div>
</div>'''
        return html

    def generate(self, case_name: str, total: int, passed: int, failed: int) -> str:
        """生成 HTML 报告文件，返回文件路径"""
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f'report_{case_name}_{timestamp}.html'
        filepath = self.report_dir / filename
        # #91-C：渲染时判同（无重复时不追加任何样式/标记，输出与改造前一致）
        grouped = group_same_shots(self.steps)
        group_style = (
            '\n.group-badge{font-size:12px;color:#409eff;margin-bottom:4px;}'
            '\n.same-shot{color:#909399;font-size:13px;}'
        ) if any(step.get('group') for step in grouped) else ''

        html_content = f'''<!DOCTYPE html>
<html>
<head><meta charset="UTF-8"><title>{case_name} 测试报告</title>
<style>
body{{font-family: Arial; padding:20px;}}
.summary{{background:#f5f5f5; padding:15px; border-radius:8px;}}
.pass{{color:green;}} .fail{{color:red;}}
tr.fail td{{background:#fef0f0;}}
tr.continued td{{background:#fdf6ec;}}
table{{width:100%; border-collapse:collapse; margin-top:15px;}}
th,td{{border:1px solid #ddd; padding:8px; text-align:left;}}
.screenshots-section{{margin-top:32px; padding-top:16px; border-top:2px solid #eee;}}
.screenshots-section h2{{color:#f56c6c;}}
.screenshots-grid{{display:flex; flex-wrap:wrap; gap:16px;}}
.screenshot-item{{border:1px solid #ddd; border-radius:8px; padding:8px; max-width:360px; background:#fafafa;}}
.screenshot-label{{display:flex; justify-content:space-between; align-items:center; font-size:13px; margin-bottom:6px; color:#303133;}}
.screenshot-time{{color:#909399; font-size:12px;}}
.screenshot-item img{{max-width:100%; border-radius:4px; display:block;}}{group_style}
</style>
</head>
<body>
<h1>{case_name} 测试报告</h1>
<div class="summary">
  <p><strong>总计:</strong> {total}</p>
  <p><strong>通过:</strong> <span class="pass">{passed}</span></p>
  <p><strong>失败:</strong> <span class="fail">{failed}</span></p>
  <p><strong>生成时间:</strong> {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</p>
</div>
<h2>执行步骤</h2>
<table>
<tr><th>时间</th><th>操作</th><th>目标</th><th>结果</th><th>截图</th></tr>
{''.join([self._render_step_row(s) for s in grouped])}
</table>
{self._render_screenshots_section()}
</body></html>'''

        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(html_content)
        return str(filepath)
