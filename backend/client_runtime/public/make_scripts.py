"""关键字驱动解析器：读取 .xlsx 关键字表，转换为可执行步骤。

支持关键字：open, click, input, wait, assert_text, assert_element, sleep, screenshot
截图能力（A5）：screenshot 关键字立即截图嵌入报告；--screenshot-mode all 时每步自动截图。
变量引用（#40）：步骤 target/value 中 {{var.名}} 占位按注入的前置变量渲染（与生成
.py 脚本的 {{var.名}} 契约同源；无注入/无占位零回归）。
"""
import logging
import re
import time
from pathlib import Path

from openpyxl import load_workbook

try:
    from public.tools import (  # 包模式
        PlatformClient, capture_step_screenshot, fill_or_select, find_element,
        healed_click, healed_fill)
except ImportError:
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from tools import (  # 脚本直跑模式
        PlatformClient, capture_step_screenshot, fill_or_select, find_element,
        healed_click, healed_fill)

logger = logging.getLogger(__name__)

REQUIRED_COLUMNS = ('keyword', 'target', 'value')

# 变量占位符形态：{{var.名}}（#40 前置变量引用，与生成 .py 脚本同契约；
# 与 {{param.名}}/{{SECRET:键}} 互不冲突——关键字引擎仅渲染本域）
_VAR_PLACEHOLDER_RE = re.compile(r'\{\{var\.(?P<name>[^{}]+)\}\}')


class KeywordDriver:
    def __init__(self, page, platform_client: PlatformClient = None,
                 report_dir=None, run_id=None, screenshot_mode: str = 'failure',
                 vars: dict = None):
        self.page = page
        self.platform_client = platform_client
        # 截图上下文（A5）：report_dir 为空时 screenshot 关键字返回失败提示；
        # tools.py --keyword-file 直跑分支默认传 <客户端根>/reports/（BUG-022），正常链路均有上下文
        self.report_dir = report_dir
        self.run_id = run_id
        self.screenshot_mode = screenshot_mode or 'failure'
        # #40 前置变量注入（编排链 pre_context.json 的 injected_vars 透传）：{{var.名}} 渲染来源
        self.vars = dict(vars or {})

    def _capture(self, name: str):
        """步骤截图（落盘 report_dir/screenshots/），返回路径字符串或 None。"""
        if self.report_dir is None:
            return None
        path = capture_step_screenshot(self.page, self.report_dir,
                                       step_name=name, run_id=self.run_id)
        return str(path) if path else None

    def parse_excel(self, file_path) -> list:
        """解析 .xlsx 文件，返回步骤列表 [{'keyword','target','value'}, ...]"""
        wb = load_workbook(file_path, data_only=True)
        ws = wb.active

        headers = [str(cell.value).strip().lower() if cell.value else '' for cell in ws[1]]
        missing = [c for c in REQUIRED_COLUMNS if c not in headers]
        if missing:
            raise ValueError(f'Excel 缺少必需列: {missing}')

        kw_idx = headers.index('keyword')
        target_idx = headers.index('target')
        value_idx = headers.index('value')
        # 可选列（US-FAULT-01）：timeout（秒）/ retry（次），缺列时不取
        timeout_idx = headers.index('timeout') if 'timeout' in headers else None
        retry_idx = headers.index('retry') if 'retry' in headers else None

        steps = []
        for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            if not row or not row[kw_idx]:
                continue
            steps.append({
                'keyword': str(row[kw_idx]).strip(),
                'target': str(row[target_idx]).strip() if target_idx < len(row) and row[target_idx] is not None else '',
                'value': str(row[value_idx]).strip() if value_idx < len(row) and row[value_idx] is not None else '',
                'timeout': self._optional_number(row, timeout_idx, float),
                'retry': self._optional_number(row, retry_idx, int),
                'row': row_no,  # Excel 行号，失败日志定位用
            })
        return steps

    @staticmethod
    def _optional_number(row, idx, conv):
        """可选列取值：缺列/空单元格/非法值 → None，否则经 float 中转按 conv 转换。"""
        if idx is None or idx >= len(row):
            return None
        raw = row[idx]
        if raw is None or str(raw).strip() == '':
            return None
        try:
            return conv(float(raw))
        except (TypeError, ValueError):
            return None

    def _resolve_locator(self, target: str) -> dict:
        """target 为纯数字时视为元素库 ID（走平台拉取定位），否则按原始定位符直用。"""
        if self.platform_client and target.isdigit():
            elem = self.platform_client.get_element(int(target))
            return {
                'method': elem.get('method') or 'css selector',
                'value': elem.get('value') or '',
                'elem_index': elem.get('elem_index') or 0,
            }
        # 原始定位符：Playwright 自动识别 // 开头为 xpath，其余按 css
        method = 'xpath' if target.startswith(('//', 'xpath')) else 'css selector'
        return {'method': method, 'value': target.replace('xpath=', '', 1), 'elem_index': 0}

    def _resolve_page_url(self, target: str) -> str:
        """open 目标解析：相对路径的本地页面（如 tests/pages/xxx.html）解析为
        客户端根目录下的 file:// URI（随包可移植）；http(s)/file 等绝对 URL 原样返回。
        相对路径文件不存在时原样返回（让 Playwright 的报错保留原始 target）。"""
        if '://' in target:
            return target
        client_root = Path(__file__).resolve().parent.parent  # public/ → client_runtime/
        candidate = (client_root / target).resolve()
        if candidate.is_file():
            return candidate.as_uri()
        return target

    def _render_vars(self, text: str) -> str:
        """#40 前置变量渲染：{{var.名}} → 注入变量值；缺变量抛 RuntimeError 按步骤失败收口。

        无占位的文本原样返回（零回归）；值统一 str() 化（注入 JSON 可为数值/布尔）。
        """
        if '{{var.' not in text:
            return text

        def _sub(m):
            name = m.group('name')
            if name not in self.vars:
                raise RuntimeError(f'变量缺失: {name}（前置链未导出该变量）')
            return str(self.vars[name])

        return _VAR_PLACEHOLDER_RE.sub(_sub, text)

    def execute_step(self, step: dict) -> dict:
        """执行单个步骤，返回 {'success': bool, 'message': str}"""
        kw = step['keyword']
        # #40：target/value 的 {{var.名}} 先按注入变量渲染（缺变量即步骤失败，不启动动作）
        try:
            target = self._render_vars(step['target'])
            value = self._render_vars(step['value'])
        except Exception as e:
            return {'success': False, 'message': f'{kw} 执行失败: {e}'}
        # 步骤级 timeout（US-FAULT-01）：秒→毫秒透传给 Playwright 动作；None 时吃默认
        timeout_kw = {'timeout': step['timeout'] * 1000} if step.get('timeout') is not None else {}
        try:
            if kw == 'open':
                self.page.goto(self._resolve_page_url(target),
                               timeout=timeout_kw.get('timeout', 30000))
                return {'success': True, 'message': f'打开 {target}'}
            elif kw == 'click':
                # BUG-028：元素库 ID 走自愈写法（定位失败触发自愈回写+重试）
                if self.platform_client and target.isdigit():
                    healed_click(self.page, self.platform_client, int(target), run_id=self.run_id)
                    return {'success': True, 'message': f'点击元素库 #{target}'}
                el = find_element(self.page, self._resolve_locator(target))
                el.click(**timeout_kw)
                return {'success': True, 'message': f'点击 {target}'}
            elif kw == 'input':
                # BUG-028：元素库 ID 走自愈写法
                if self.platform_client and target.isdigit():
                    healed_fill(self.page, self.platform_client, int(target), value, run_id=self.run_id)
                    return {'success': True, 'message': f'输入 {value} 到元素库 #{target}'}
                el = find_element(self.page, self._resolve_locator(target))
                # #109：原生 select 兼容（旧表 input 关键字指向 select 时按选择执行）
                fill_or_select(el, value, timeout_kw.get('timeout'))
                return {'success': True, 'message': f'输入 {value} 到 {target}'}
            elif kw == 'wait':
                time.sleep(float(target))
                return {'success': True, 'message': f'等待 {target}s'}
            elif kw == 'sleep':
                time.sleep(float(target))
                return {'success': True, 'message': f'sleep {target}s'}
            elif kw == 'assert_text':
                el = find_element(self.page, self._resolve_locator(target))
                actual = el.inner_text(**timeout_kw)
                if actual.strip() != value.strip():
                    raise AssertionError(f'期望 "{value}", 实际 "{actual}"')
                return {'success': True, 'message': f'文本断言通过: {value}'}
            elif kw == 'assert_element':
                find_element(self.page, self._resolve_locator(target))
                return {'success': True, 'message': f'元素存在: {target}'}
            elif kw == 'screenshot':
                # 立即截图嵌入报告该行（target=截图名，可选，默认行号）
                shot = self._capture(target or f'row{step.get("row", "")}')
                if shot:
                    return {'success': True, 'message': f'截图已保存: {Path(shot).name}',
                            'screenshot': shot}
                return {'success': False, 'message': '截图失败（无截图上下文）'}
            else:
                return {'success': False, 'message': f'未知关键字: {kw}'}
        except Exception as e:
            return {'success': False, 'message': f'{kw} 执行失败: {e}'}

    def run(self, file_path) -> dict:
        """完整执行关键字驱动表，返回汇总结果（失败步骤不中断后续执行）。

        结果行含 screenshot 键（截图路径或 None）：screenshot 关键字即时截图 +
        --screenshot-mode all 时每步执行后自动截图（screenshot 行不重复截）。
        """
        steps = self.parse_excel(file_path)
        passed = failed = 0
        results = []
        for step in steps:
            # 步骤级重试（US-FAULT-01）：retry>0 时最多 retry+1 次尝试；
            # 每步仍只留一条最终记录，重试轨迹拼进 message
            retry = max(0, step.get('retry') or 0)
            segments = []
            for attempt in range(1, retry + 2):
                result = self.execute_step(step)
                if retry > 0:
                    if result['success']:
                        segments.append(result['message'] if attempt == 1
                                        else f"{result['message']}（第 {attempt} 次尝试）")
                    else:
                        segments.append(f"{result['message']}（第 {attempt}/{retry + 1} 次）")
                if result['success']:
                    break
            if retry > 0:
                result['message'] = '；'.join(segments)
            shot = result.pop('screenshot', None)
            # mode=all：每步执行后自动截图（screenshot 关键字行已截的不重复）
            if shot is None and self.screenshot_mode == 'all' and step['keyword'] != 'screenshot':
                shot = self._capture(f"row{step.get('row', '')}_{step['keyword']}")
            # 失败必截（US-FAULT-01 补齐）：失败行在默认 failure 模式也带现场图（对齐 .py 路径口径）
            if shot is None and not result['success']:
                shot = self._capture(f"fail_row{step.get('row', '')}_{step['keyword']}")
            results.append({'step': step, 'screenshot': shot, **result})
            if result['success']:
                passed += 1
            else:
                failed += 1
                logger.error(f"步骤失败（Excel 第 {step.get('row', '?')} 行）: {step} - {result['message']}")
        return {'total': len(steps), 'passed': passed, 'failed': failed, 'results': results}
