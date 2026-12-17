"""录制步骤 → Python 脚本生成器（1.6.1）。

产出符合平台契约的 run(page, client=None, run_id=None, case_id=None) 脚本：
- 命中元素库的 click/input 步骤生成 healed_click/healed_fill 自愈写法
  （BUG-028：定位失败触发自愈回写+重试）
- assert_text/assert_visible/assert_count 断言步骤统一走 tools 同名断言函数族
  （US-ASSERT-01：命中走 tool_get_object 库引用，未命中走内联定位符、frame_chain 随行）
- 未命中步骤同样生成 find_element(page, {method,value,elem_index}) 内联定位 + TODO 注释
  （D 组收口：动作记录/逐步截图钩子对全部步骤生效，不再落 page.locator 盲区）
- 数据唯一化：名称类输入字段自动加时间戳后缀（方案 A，防二次执行重名失败）；
  敏感/密码输入不唯一化，且脱敏值（***）行带 TODO 提醒手工补真实值
- 数据驱动参数化与动态值变量（US-REUSE-02 手动版）：
  input 步 extra.param_name → 渲染 '{{param.x}}' 字面值占位（执行端逐组内存渲染替换）；
  input_value 含 {{var.x}} → 纯引用渲染 __vars['x'] 裸表达式、混合文本渲染 f-string；
  extra.extract_var → 渲染 __vars['x'] = find_element(...).inner_text() 提取行替代原动作
  （仅限 assert_text/assert_visible 纯读取步，见 EXTRACTABLE_ACTIONS）；
  纯日期输入值（YYYY-MM-DD / YYYY/M/D）→ rel_date(N) 相对会话创建日偏移（可负）；
  生成期校验四族（var 引用无提取步 / param 引用无标记步 / 参数名变量名重名 /
  提取标记落在非白名单动作）→ 返回 errors 不产出
- 步骤级容错（US-FAULT-01）：extra.fault={timeout,retry,continue_on_fail} → 末条可执行
  语句包 run_fault_step(page, lambda: ...)（提取步渲染为 __vars['x'] = run_fault_step(...)
  取值形态；失败继续的提取变量为 None，后续引用步外包 if __vars.get('x') is not None
  守卫——BR-8 依赖跳过优先于失败继续）；无容错配置产物与现状逐字节一致（零回归）

执行环境事实（G1 的依据）：tools.py 的 _load_py_script 把脚本当独立模块加载，
不注入任何函数——用到 find_element/tool_get_object 的脚本必须自行 import；
client_runtime 运行时 sys.path 含 public/，故 `from tools import ...` 可用。
"""
import logging
import re
from datetime import date
from typing import Any, Dict, List

from apps.ui_auto.models import RecordSession, RecordStep
from apps.ui_auto.services.step_normalize import normalize_steps

from client_runtime.public import step_executor as step_semantics

logger = logging.getLogger(__name__)

# 名称类字段的识别关键词（用于数据唯一化）
# 注意：不含「用户名」——登录凭证与"用户名字段"无法靠关键词区分，
# 宁可对合法用户名字段少唯一化，也不误判登录流程（1.6.x 修复）
NAME_FIELD_KEYWORDS = ['name', 'title', 'code', '编号', '名称', '标题']

# ASCII 关键词按词边界匹配（前后不得紧跟字母）：避免 username / autocomplete="username"
# 里的 name 子串再次误伤登录字段；中文关键词无词边界概念，保持子串匹配
_ASCII_NAME_KW_RE = re.compile(
    r'(?<![a-z])(?:' + '|'.join(kw for kw in NAME_FIELD_KEYWORDS if kw.isascii()) + r')(?![a-z])'
)
_CJK_NAME_KEYWORDS = [kw for kw in NAME_FIELD_KEYWORDS if not kw.isascii()]

# 单会话最大生成步骤数（防止脚本过长）
MAX_GENERATED_STEPS = 200

# US-REUSE-02：{{var.x}} / {{param.x}} 引用 token（名称段不含 }）
_VAR_REF_RE = re.compile(r'\{\{var\.([^}]+)\}\}')
_PARAM_REF_RE = re.compile(r'\{\{param\.([^}]+)\}\}')
_REF_TOKEN_RE = re.compile(r'\{\{(?:var|param)\.[^}]+\}\}')
# 纯日期输入值（YYYY-MM-DD / YYYY/M/D，月日可单位数）→ rel_date(N) 转换识别
_PURE_DATE_RE = re.compile(r'^\d{4}[-/]\d{1,2}[-/]\d{1,2}$')

# 「提取为变量」动作白名单：仅纯读取断言步可标记。提取行会替代原动作——
# click/input 等副作用动作被替代会破坏流程（会话 208：click 被吞后其触发的
# 对话框期望悬空，assert_dialogs_consumed 必挂），故生成期直接报错不产出。
# 白名单与执行端同源（共享步骤语义），避免生成/执行两处口径分叉。
EXTRACTABLE_ACTIONS = step_semantics.EXTRACTABLE_ACTIONS

INDENT = '    '


def _oneline(text) -> str:
    """用户可控文本单行化（US-VIEW-02 审核 P1）：换行/unicode 行界符折叠为可见 ⏎。

    生成脚本逐行 append 且 step_map 按物理行号映射——注释/头部插值若带 \n，
    前端 split('\\n') 行数多于后端 len(lines)，其后所有步骤区间整体错位；
    注释行内换行还会逸出注释破坏脚本语法。splitlines 覆盖 \\r\\n/\\n/\\r/\\x0b/\\u2028 等全部行界。
    """
    return ' ⏎ '.join(str(text).splitlines())


class ScriptGenerator:
    """脚本生成器（全部静态方法，无状态）。"""

    @staticmethod
    def generate_for_session(session_id: int, options: Dict[str, Any] = None) -> Dict[str, Any]:
        """生成脚本主入口。

        options:
            unique_input: bool（默认 True）对名称类输入唯一化
            include_header: bool（默认 True）包含头部注释
        返回 {script, step_count, element_linked, unique_fields, warnings, step_map}
        （step_map：US-VIEW-02 步骤→源码行区间，1-based 起止行，供步骤⇄源码对照联动）
        """
        options = options or {}
        unique_input = options.get('unique_input', True)
        include_header = options.get('include_header', True)

        session = RecordSession.objects.get(id=session_id)
        # 预合并（US-PIPELINE-01，与 AI 链路同一公共服务）：聚焦 click 丢弃、
        # 同目标连续 input 留最后——生成期内存合并，DB 步骤原样保留
        steps = normalize_steps(list(session.steps.all().order_by('seq')[:MAX_GENERATED_STEPS]))
        source_seqs = {_step.id: _step.seq for _step in steps}
        # seq 内存重排（BR-4）：警告序号/日志口径与"用户看到的脚本行数"一致（仅内存，不 save）
        for _idx, _step in enumerate(steps, 1):
            _step.seq = _idx

        # US-REUSE-02 生成期校验：var/param 引用与标记一致性（error 不产出脚本；
        # #40 起 {{var.x}} 无本会话提取步降级为 warning——前置用例注入是合法场景）
        # US-FAULT-01 生成期校验：容错配置合法性（dialog/未知动作、导航步失败继续等）
        errors, reuse02_warnings = ScriptGenerator._validate_reuse02(steps)
        errors += ScriptGenerator._validate_fault(steps)
        if errors:
            logger.warning(f'脚本生成校验失败: session={session_id}, errors={errors}')
            return {'errors': errors, 'script': None, 'step_count': len(steps),
                    'element_linked': 0, 'unique_fields': [], 'warnings': reuse02_warnings,
                    'step_map': []}

        lines: List[str] = []
        warnings: List[str] = list(reuse02_warnings)  # 降级告警先行入列（VIEW-02 生成响应透出）
        unique_fields: List[str] = []
        element_linked = 0

        if include_header:
            lines.append('"""')
            lines.append(f'录制生成脚本：{_oneline(session.name)}')
            lines.append(f'来源会话 ID：{session.id}')
            lines.append(f'目标环境：{_oneline(session.host or "(未指定)")}')
            lines.append('"""')

        # import time 无条件输出：sleep 步骤与唯一后缀都依赖它（G2）
        lines.append('import time')

        # 先渲染一遍以判定 tools import 与实际唯一化字段
        # （G1：用到才引，纯 locator 脚本零依赖；无字段唯一化时不产出冗余后缀变量）
        # session_date：rel_date(N) 的偏移基准（US-REUSE-02，会话创建日）
        session_date = session.created_at.date() if session.created_at else None
        rendered = [ScriptGenerator._render_step(step, unique_input, session_date) for step in steps]
        element_linked = sum(1 for _, linked, _, _, _, _ in rendered if linked)
        has_unique = any(is_unique for _, _, is_unique, _, _, _ in rendered)
        # US-REUSE-02 使用面：rel_date 相对日期 / var 引用族（引用或提取）
        has_rel_date = any(uses_rel for _, _, _, _, uses_rel, _ in rendered)
        has_var_family = any(uses_var for _, _, _, _, _, uses_var in rendered)
        has_extract = any((s.extra or {}).get('extract_var') for s in steps)
        # find_element 使用面：命中元素库（healed_* 内部调用）或未命中 click/input/contextmenu/dblclick 的内联字典
        has_inline_findable = any(
            not linked and step.action in ('click', 'input', 'select_option', 'contextmenu', 'dblclick', 'hover')
            for step, (_, linked, _, _, _, _) in zip(steps, rendered)
        )
        # 动作助手使用面（US-RECORD-01/02/03）：switch_tab 切页 / scroll_region 滚动 /
        # drag_element 拖拽 / upload_files 上传 / download_and_assert 下载断言
        has_switch_tab = any(step.action == 'switch_tab' for step in steps)
        has_scroll = any(step.action == 'scroll' for step in steps)
        has_drag = any(step.action == 'drag' for step in steps)
        has_upload = any(step.action == 'upload' for step in steps)
        has_download = any(step.action == 'download' for step in steps)
        # US-RECORD-04：对话框期望队列 / 按键回放
        has_dialog = any(step.action == 'dialog' for step in steps)
        has_key_press = any(step.action == 'key_press' for step in steps)
        # #109：原生 select 选择（新动作 + 旧 input 录制的 select 快照，链接/非链接都走 select 语义）
        has_select_option = any(ScriptGenerator._is_select_step(step) for step in steps)
        # US-ASSERT-01：断言函数族（import 名与函数同名；命中/未命中两形态都走同名助手）
        # 注意：被 extract_var 替代的断言步不产出断言调用，不计入 import 面（G1 用到才引）
        has_assert_text = any(
            step.action == 'assert_text' and not (step.extra or {}).get('extract_var')
            for step in steps
        )
        has_assert_visible = any(
            step.action == 'assert_visible' and not (step.extra or {}).get('extract_var')
            for step in steps
        )
        has_assert_count = any(step.action == 'assert_count' for step in steps)
        # #112：断言词表扩展（hidden/属性/URL/标题）
        has_assert_hidden = any(step.action == 'assert_hidden' for step in steps)
        has_assert_attribute = any(step.action == 'assert_attribute' for step in steps)
        has_assert_page = any(step.action in ('assert_url', 'assert_title') for step in steps)
        # #114：步骤业务段标签 → 数据表「跳过.标签」控制列
        has_skip_labels = any((getattr(step, 'label', '') or '').strip() for step in steps)
        # US-FAULT-01：步骤级容错包装使用面（extra.fault 非空 → import run_fault_step）
        has_fault = any((s.extra or {}).get('fault') for s in steps)
        # 元素库联动新形态（验收补族）：linked contextmenu/dblclick/hover 走 healed_* 自愈写法
        linked_actions = {s.action for s in steps if s.element_id is not None}
        has_healed_ctx = 'contextmenu' in linked_actions
        has_healed_dbl = 'dblclick' in linked_actions
        has_healed_hover = 'hover' in linked_actions  # #110

        if has_unique:
            lines.append('')
            lines.append('__unique_suffix = str(int(time.time()))[-6:]  # 名称类字段唯一化后缀（方案 A）')
        lines.append('')

        if (element_linked or has_inline_findable or has_switch_tab or has_scroll
                or has_drag or has_upload or has_download or has_dialog or has_key_press
                or has_healed_ctx or has_healed_dbl or has_healed_hover
                or has_assert_text or has_assert_visible or has_assert_count
                or has_assert_hidden or has_assert_attribute or has_assert_page
                or has_skip_labels
                or has_extract or has_rel_date or has_fault):
            imports = 'find_element, tool_get_object, healed_click, healed_fill'
            if has_select_option:
                # #109：链接走 healed_select_option，非链接走 select_option_smart
                imports += ', healed_select_option, select_option_smart'
            for flag, name in ((has_switch_tab, 'switch_tab'), (has_scroll, 'scroll_region'),
                               (has_drag, 'drag_element'), (has_upload, 'upload_files'),
                               (has_download, 'download_and_assert'),
                               (has_healed_ctx, 'healed_contextmenu'),
                               (has_healed_dbl, 'healed_dblclick'),
                               (has_healed_hover, 'healed_hover'),
                               (has_dialog, 'install_dialog_expectations'),
                               (has_dialog, 'assert_dialogs_consumed'),
                               (has_key_press, 'press_key'),
                               (has_assert_text, 'assert_text'),
                               (has_assert_visible, 'assert_visible'),
                               (has_assert_count, 'assert_count'),
                               (has_assert_hidden, 'assert_hidden'),
                               (has_assert_attribute, 'assert_attribute'),
                               (has_assert_page, 'assert_url'),
                               (has_assert_page, 'assert_title'),
                               (has_skip_labels, 'report_skip'),
                               (has_rel_date, 'rel_date'),
                               (has_fault, 'run_fault_step')):
                if flag:
                    imports += f', {name}'
            lines.append(f'from tools import {imports}  # 平台元素库兼容层（client_runtime/public；BUG-028 自愈动作）')
        lines.append('from tools import source_step')
        lines.append('')

        # US-REUSE-02：运行时变量表（模块级初始化——执行端每组以新 module dict exec，
        # 组间天然隔离重置；提取行下标赋值无需 global 声明）
        if has_var_family:
            lines.append('__vars = {}  # US-REUSE-02 运行时变量（组内隔离，执行端每组重置）')
            lines.append('')
        if has_skip_labels:
            lines.append('__skipped = set()  # #114 数据表跳过标签（执行端按当前数据行注入）')
            lines.append('')

        lines.append('def run(page, client=None, run_id=None, case_id=None):')

        # US-RECORD-04：对话框期望队列在步骤流之前安装（对话框在触发动作执行期间弹出，
        # 期望必须先于触发步注册；按录制顺序负载，文案漂移仅警告）
        if has_dialog:
            expectations = [
                {
                    'type': (s.extra or {}).get('type', ''),
                    'message': (s.extra or {}).get('message', ''),
                    'action': (s.extra or {}).get('action', 'accept'),
                    'prompt_text': (s.extra or {}).get('prompt_text', ''),
                }
                for s in steps if s.action == 'dialog'
            ]
            lines.append(f'{INDENT}install_dialog_expectations(page, {repr(expectations)})')
            lines.append('')

        # US-FAULT-01 BR-8：可选变量（提取步配失败继续）依赖守卫——提取失败续跑时
        # 该键为 None，后续引用步整步跳过（守卫在容错包装之外，先守卫后执行）；
        # 提取步自身是生产者不参与守卫，渲染后才登记
        # US-VIEW-02：步骤→源码行区间映射（1-based，含 _guard_optional_refs 包装行）；
        # normalize_steps 合并/丢弃的步骤不在其中（前端据此提示"该步骤生成时已合并"）
        optional_vars = []
        step_map: List[Dict[str, Any]] = []
        for step, (step_lines, is_linked, is_unique, field_name, _, _) in zip(steps, rendered):
            if is_unique and field_name:
                unique_fields.append(field_name)
            if not is_linked and step.action in (
                    'click', 'input', 'assert_text', 'assert_visible', 'assert_count',
                    'assert_hidden', 'assert_attribute'):
                warnings.append(f'步骤 {step.seq}（{step.action}）未匹配元素库，使用内联定位符')
            if optional_vars:
                step_lines = ScriptGenerator._guard_optional_refs(step_lines, optional_vars)
            # #114：业务段标签 → 数据表「跳过.标签=true」时整步跳过并留报告行
            if (getattr(step, 'label', '') or '').strip():
                step_lines = ScriptGenerator._wrap_skip_label(step_lines, step.label.strip())
            if any(line.strip() and not line.strip().startswith('#') for line in step_lines):
                step_lines = [f'{INDENT}with source_step({step.id}, {source_seqs[step.id]}):'] + [
                    INDENT + line if line.strip() else line for line in step_lines]
            start_line = len(lines) + 1
            lines.extend(step_lines)
            if step_lines:
                step_map.append({'step_id': step.id, 'seq': step.seq,
                                 'start_line': start_line, 'end_line': len(lines)})
            extra = step.extra or {}
            if extra.get('extract_var') and (extra.get('fault') or {}).get('continue_on_fail'):
                optional_vars.append(extra['extract_var'])

        # US-RECORD-04 边界 2：应有对话框未弹出按步骤失败（期望队列未消费完）
        if has_dialog:
            lines.append(f'{INDENT}assert_dialogs_consumed(page)')
        lines.append(f'{INDENT}return True')
        lines.append('')

        script = '\n'.join(lines)
        logger.info(
            f'脚本已生成: session={session_id}, steps={len(steps)}, '
            f'element_linked={element_linked}, unique_fields={len(unique_fields)}'
        )
        return {
            'script': script,
            'step_count': len(steps),
            'element_linked': element_linked,
            'unique_fields': unique_fields,
            'warnings': warnings,
            'step_map': step_map,
        }

    @staticmethod
    def _is_select_step(step: RecordStep) -> bool:
        """#109：select_option 新动作，或旧 input 步骤的 tag_html 快照含原生 select。

        判定实现已下移共享步骤语义（执行端同一函数），此处保留生成端兼容别名。
        """
        return step_semantics.is_select_step(step)

    @staticmethod
    def _assert_extra(step: RecordStep, keys=('timeout_ms', 'nowait', 'operator', 'attribute')) -> dict:
        """#111/#112：断言步骤的 extra 白名单透传（fault/container 等不进入 elem 字典）。

        白名单实现已下移共享步骤语义（执行端同一函数），此处保留生成端兼容别名。
        """
        return step_semantics.assert_extra(step, keys=keys)

    @staticmethod
    def _elem_dict(step: RecordStep, include_tag_html: bool = False) -> dict:
        """未命中元素库步骤的内联定位字典：真 elem_index + 容器信息（US-SELECTOR-01）。

        elem_index 用步骤真值（选项步骤为容器内序号，不再硬编码 0）；
        step.extra.container 存在时并入（find_element text 分支据此限定搜索范围）；
        step.extra.frame_chain 存在时并入（US-SELECTOR-03：find_element 逐层 frame_locator 进入）。
        include_tag_html（#112）：断言内联 dict 携带 HTML 快照，C 形态自愈需要。
        字典构造已下移共享步骤语义（执行端同一函数），此处保留生成端兼容别名。
        """
        return step_semantics.elem_dict(step, include_tag_html=include_tag_html)

    @staticmethod
    def _assert_target_arg(step: RecordStep) -> str:
        """断言目标实参（#112）：链接走 tool_get_object（含 id/tag_html，C 形态可自愈），
        并把等待/操作符/属性名并入 extra；未链接走带 tag_html 的内联 dict。"""
        if step.element_id is not None:
            base = f'tool_get_object(client, {step.element_id})'
            extra = ScriptGenerator._assert_extra(step)
            return f'dict({base}, extra={extra!r})' if extra else base
        return repr(ScriptGenerator._elem_dict(step, include_tag_html=True))

    @staticmethod
    def _render_step(step: RecordStep, unique_input: bool, session_date=None):
        """渲染单个步骤，返回 (lines, is_element_linked, is_unique_field, field_name,
        uses_rel_date, uses_var)。"""
        action = step.action
        lines: List[str] = []
        is_linked = step.element_id is not None
        is_unique = False
        field_name = None
        uses_rel_date = False
        uses_var = False

        # US-REUSE-02：提取为变量——渲染提取行替代原动作
        # （定位用该步自身 elem_dict / tool_get_object；提取值供后续 {{var.x}} 引用）
        extract_var = (step.extra or {}).get('extract_var')
        if extract_var:
            if is_linked:
                locate = f'tool_get_object(client, {step.element_id})'
            else:
                locate = repr(ScriptGenerator._elem_dict(step))
            fault = (step.extra or {}).get('fault')
            if fault:
                # US-FAULT-01：提取步容错——run_fault_step 返回提取值（重试耗尽且
                # 失败继续时返回 None，后续引用步由主循环的 __vars.get() 守卫跳过，BR-8）
                params = ScriptGenerator._fault_params(step, fault, label=f'提取变量 {extract_var}')
                lines.append(f'{INDENT}__vars[{extract_var!r}] = run_fault_step(page, '
                             f'lambda: find_element(page, {locate}).inner_text().strip(), {params})'
                             f'  # US-REUSE-02 提取为变量')
            else:
                lines.append(f'{INDENT}__vars[{extract_var!r}] = find_element(page, {locate})'
                             f'.inner_text().strip()  # US-REUSE-02 提取为变量')
            return lines, is_linked, is_unique, field_name, uses_rel_date, True

        # #104/#103：生成侧标注（脚本与报告可读）——歧义行 / 几何锚点的已知边界
        extra_marks = step.extra or {}
        if extra_marks.get('row_ambiguous'):
            lines.append(f'{INDENT}# 行身份歧义：同名行无法唯一确定，回放前建议先筛选到唯一行')
        if extra_marks.get('geom_anchor'):
            lines.append(f'{INDENT}# 几何锚点模式：端点/连线无 DOM 级证据，建议追加画布内容断言'
                         f'（连线前后各一次 assert_count，对 g>path）')

        if action == 'open':
            # US-RECORD-01：浏览器内部协议页（chrome://newtab 等）不可导航，生成注释行不生成 goto
            if re.match(r'^(chrome|chrome-extension|about|edge|devtools|brave):', step.value or '', re.IGNORECASE):
                lines.append(f'{INDENT}# 跳过内部协议页导航：{_oneline(step.value)}')
            else:
                lines.append(f'{INDENT}page.goto({repr(step.value)})')

        elif action == 'click':
            # US-RECORD-02 BR-4：hover 依赖的菜单项点击——回放点击前补 hover 触发器展开菜单
            hover_chain = (step.extra or {}).get('hover_chain')
            if hover_chain:
                # 键名归一化：recorder.js generateSelector 产出 elemIndex（驼峰），
                # find_element 只认 elem_index——序号 >0 的触发器不归一会取错元素
                if isinstance(hover_chain, dict):
                    trigger = repr({
                        'method': hover_chain.get('method') or 'css selector',
                        'value': hover_chain.get('value') or '',
                        'elem_index': (hover_chain.get('elem_index', hover_chain.get('elemIndex', 0)) or 0),
                    })
                else:
                    trigger = repr({'method': 'css selector', 'value': str(hover_chain), 'elem_index': 0})
                lines.append(f'{INDENT}find_element(page, {trigger}).hover()  # hover 前置（菜单展开）')
            if is_linked:
                # BUG-028：命中元素库的点击走自愈写法（失败触发自愈回写+重试）
                lines.append(f'{INDENT}healed_click(page, client, {step.element_id}, run_id=run_id, case_id=case_id)')
            else:
                # 未命中也走 find_element（D 组收口：动作记录/逐步截图对全部步骤生效）
                lines.append(f'{INDENT}# TODO 未匹配元素库，使用内联定位符')
                elem_dict = repr(ScriptGenerator._elem_dict(step))
                lines.append(f'{INDENT}find_element(page, {elem_dict}).click()')

        elif action == 'input':
            # #109 存量兼容：旧 input 步的 tag_html 是原生 select（旧录制通路），
            # 生成 select 语义——否则回放 fill() 必抛错（Agent/本地同口径）
            if ScriptGenerator._is_select_step(step):
                value = step.input_value or ''
                param_name = (step.extra or {}).get('param_name')
                if param_name:
                    value_repr = repr('{{param.' + param_name + '}}')
                else:
                    value_repr, uses_var = ScriptGenerator._render_value_refs(value)
                if is_linked:
                    lines.append(
                        f'{INDENT}healed_select_option(page, client, {step.element_id}, '
                        f'{value_repr}, run_id=run_id, case_id=case_id)')
                else:
                    elem_dict = repr(ScriptGenerator._elem_dict(step))
                    lines.append(f'{INDENT}# TODO 未匹配元素库，使用内联定位符')
                    lines.append(
                        f'{INDENT}select_option_smart(find_element(page, {elem_dict}), '
                        f'{value_repr}, None)')
                return lines, is_linked, is_unique, field_name, uses_rel_date, uses_var

            value = step.input_value or ''
            sensitive = ScriptGenerator._is_sensitive(step)
            param_name = (step.extra or {}).get('param_name')
            if param_name:
                # US-REUSE-02：参数标记步——忽略原 input_value，渲染 {{param.x}} 字面值
                # 占位（执行端逐组内存渲染替换；不唯一化、不带脱敏 TODO）
                value_repr = repr('{{param.' + param_name + '}}')
                sensitive_todo = ''
            else:
                # US-REUSE-02：{{var.x}} 引用（纯引用裸表达式 / 混合文本 f-string）
                value_repr, uses_var = ScriptGenerator._render_value_refs(value)
                rel_date_repr = None if uses_var else ScriptGenerator._try_render_rel_date(value, session_date)
                if rel_date_repr is not None:
                    # US-REUSE-02：纯日期输入 → rel_date(N) 相对执行日偏移（不唯一化）
                    value_repr = rel_date_repr
                    uses_rel_date = True
                elif (not uses_var and unique_input and not sensitive
                      and '{{' not in value  # #105：占位符值不得再拼唯一后缀（否则链/参数同值被破坏）
                      and ScriptGenerator._is_name_field(step)):
                    is_unique = True
                    field_name = step.element.name if step.element else step.value
                    # 产出 f'原值_{__unique_suffix}'：把 {__unique_suffix} 放进 repr 字符串内部
                    # （蓝图写法 f'{repr(v)}' + '{...}' 会把花括号留在字符串外，产生语法错误）
                    value_repr = 'f' + repr(value + '_{__unique_suffix}')

                # 脱敏步骤（密码框等）：值已是 ***，回放必失败——显式 TODO 提醒手工补真实值
                # （var 引用 / rel_date 行值非录制原文，不带该提醒）
                sensitive_todo = ('' if (uses_var or uses_rel_date) else
                                  '  # TODO: 录制时已脱敏（掩码为 ***），请手工填入真实密码' if sensitive else '')

            if is_linked:
                # BUG-028：命中元素库的输入走自愈写法（失败触发自愈回写+重试）
                lines.append(f'{INDENT}healed_fill(page, client, {step.element_id}, {value_repr}, run_id=run_id, case_id=case_id){sensitive_todo}')
            else:
                # 未命中也走 find_element（D 组收口：动作记录/逐步截图对全部步骤生效）
                lines.append(f'{INDENT}# TODO 未匹配元素库，使用内联定位符')
                elem_dict = repr(ScriptGenerator._elem_dict(step))
                lines.append(f'{INDENT}find_element(page, {elem_dict}).fill({value_repr}){sensitive_todo}')

        elif action == 'select_option':
            # #109：原生 select 选择（label 进 input_value，option value 进 extra 兜底）
            param_name = (step.extra or {}).get('param_name')
            if param_name:
                label_repr = repr('{{param.' + param_name + '}}')
            else:
                label_repr, uses_var = ScriptGenerator._render_value_refs(
                    step.input_value or '')
            option_value = (step.extra or {}).get('option_value')
            value_repr = repr(option_value) if option_value is not None else 'None'
            if is_linked:
                lines.append(
                    f'{INDENT}healed_select_option(page, client, {step.element_id}, '
                    f'{label_repr}, option_value={value_repr}, run_id=run_id, case_id=case_id)')
            else:
                lines.append(f'{INDENT}# TODO 未匹配元素库，使用内联定位符')
                elem_dict = repr(ScriptGenerator._elem_dict(step))
                lines.append(
                    f'{INDENT}select_option_smart(find_element(page, {elem_dict}), '
                    f'{label_repr}, {value_repr})')

        elif action == 'assert_text':
            # US-ASSERT-01 + #112：期望值支持 {{var.x}}；操作符进 extra（链接/内联两形态同口径）
            expected_repr, uses_var = ScriptGenerator._render_value_refs(step.input_value or '')
            # 安全红线：#113 预填不得把密码明文写进脚本；脱敏步显式提示手工补值
            sensitive_todo = ('  # TODO: 密码框不保存明文，请手工填入真实期望值'
                              if ScriptGenerator._is_sensitive(step) else '')
            if not is_linked:
                lines.append(f'{INDENT}# TODO 未匹配元素库，使用内联定位符')
            lines.append(f'{INDENT}assert_text(page, {ScriptGenerator._assert_target_arg(step)}, '
                         f'{expected_repr}){sensitive_todo}')

        elif action == 'assert_visible':
            if not is_linked:
                lines.append(f'{INDENT}# TODO 未匹配元素库，使用内联定位符')
            lines.append(f'{INDENT}assert_visible(page, {ScriptGenerator._assert_target_arg(step)})')

        elif action == 'assert_hidden':
            # #112 A6：期望不可见/消失（删除后行消失的直接表达）
            if not is_linked:
                lines.append(f'{INDENT}# TODO 未匹配元素库，使用内联定位符')
            lines.append(f'{INDENT}assert_hidden(page, {ScriptGenerator._assert_target_arg(step)})')

        elif action == 'assert_attribute':
            # #112 A3：属性断言（属性名在 extra.attribute；禁用/勾选/只读/值直通车）
            expected_repr, uses_var = ScriptGenerator._render_value_refs(step.input_value or '')
            if not is_linked:
                lines.append(f'{INDENT}# TODO 未匹配元素库，使用内联定位符')
            lines.append(f'{INDENT}assert_attribute(page, {ScriptGenerator._assert_target_arg(step)}, '
                         f'{expected_repr})')

        elif action in ('assert_url', 'assert_title'):
            # #112 A4：页面级断言（无元素；operator 仅非默认时显式带出）
            expected_repr, uses_var = ScriptGenerator._render_value_refs(step.input_value or '')
            operator = (step.extra or {}).get('operator') or ''
            op_arg = f', operator={operator!r}' if operator else ''
            # #112 等待语义：timeout_ms/nowait 随 elem.extra 下发（否则生成脚本丢失配置）
            wait_extra = ScriptGenerator._assert_extra(step, keys=('timeout_ms', 'nowait'))
            elem_arg = f", elem={{'extra': {wait_extra!r}}}" if wait_extra else ''
            fn = 'assert_url' if action == 'assert_url' else 'assert_title'
            lines.append(f'{INDENT}{fn}(page, {expected_repr}{op_arg}{elem_arg})')

        elif action == 'assert_count':
            # 期望数量取 step.input_value，渲染时 int()，非法值退 1；#112 支持 eq/ge/le
            try:
                expected_count = int(step.input_value)
            except (TypeError, ValueError):
                expected_count = 1
            if not is_linked:
                lines.append(f'{INDENT}# TODO 未匹配元素库，使用内联定位符')
            lines.append(f'{INDENT}assert_count(page, {ScriptGenerator._assert_target_arg(step)}, '
                         f'{expected_count})')

        elif action == 'wait':
            lines.append(f'{INDENT}page.wait_for_timeout({int(float(step.value or 1) * 1000)})')

        elif action == 'sleep':
            lines.append(f'{INDENT}time.sleep({float(step.value or 1)})')

        elif action == 'switch_tab':
            # US-RECORD-01：tab 切换（extra.tab_id 目标标识；回放按序号取 context.pages）
            tab_id = (step.extra or {}).get('tab_id', '')
            lines.append(f'{INDENT}page = switch_tab(page, {repr(tab_id)})')

        elif action == 'contextmenu':
            # US-RECORD-02 BR-1：右键触发（菜单项点击是独立 click 步骤）
            if is_linked:
                # 命中元素库：自愈写法（库改定位脚本不动 + 失败自愈）
                lines.append(f'{INDENT}healed_contextmenu(page, client, {step.element_id}, run_id=run_id, case_id=case_id)')
            else:
                elem_dict = repr(ScriptGenerator._elem_dict(step))
                lines.append(f'{INDENT}find_element(page, {elem_dict}).click(button=\'right\')')

        elif action == 'dialog':
            # US-RECORD-04：对话框由 run() 开头的 install_dialog_expectations 队列统一处理，
            # 本步仅注释留痕（选择=录制时用户真实操作）
            extra = step.extra or {}
            lines.append(f'{INDENT}# 对话框 {_oneline(extra.get("type", ""))}（回放按录制选择 {_oneline(extra.get("action", "accept"))} 处理：{_oneline(extra.get("message", ""))[:40]}）')

        elif action == 'key_press':
            # US-RECORD-04 BR-5：按键回放（Enter/Tab；焦点保真修订——value 非空=
            # 录制时焦点在表单控件 → focus 字典（locator.press 焦点+按键一步）；
            # 空=录制时焦点在 body → focus=None（先 blur 复现空按，防回放变真提交，
            # 会话 172 实证）
            key = (step.extra or {}).get('key', 'Enter')
            press_count = int((step.extra or {}).get('press_count') or 1)
            label = f'焦点 {step.method}={step.value}' if step.value else key
            extra_args = f', press_count={press_count}' if press_count > 1 else ''
            if is_linked:
                # US-ELEM-04 审查修复：绑定步骤走元素库真引用（tool_get_object 含停用阻断，
                # 库改定位脚本不动），不再内联步骤旧定位；label 用元素名（报告人话）
                label = step.element.name or label
                lines.append(f'{INDENT}press_key(page, {repr(key)}, {repr(label)}, '
                             f'focus=tool_get_object(client, {step.element_id}){extra_args})')
            elif step.value:
                focus = (f"{{'method': {step.method!r}, 'value': {step.value!r}, "
                         f"'elem_index': {step.elem_index or 0}}}")
                lines.append(f'{INDENT}press_key(page, {repr(key)}, {repr(label)}, focus={focus}{extra_args})')
            else:
                lines.append(f'{INDENT}press_key(page, {repr(key)}, {repr(label)}, focus=None{extra_args})')

        elif action == 'dblclick':
            # US-RECORD-04 BR-6：双击（回放 locator.dblclick()；动作记录同 click 族）
            if is_linked:
                lines.append(f'{INDENT}healed_dblclick(page, client, {step.element_id}, run_id=run_id, case_id=case_id)')
            else:
                elem_dict = repr(ScriptGenerator._elem_dict(step))
                lines.append(f'{INDENT}find_element(page, {elem_dict}).dblclick()')

        elif action == 'hover':
            # #110：独立悬停步骤（tooltip/悬浮菜单；点击前置 hover 仍走 extra.hover_chain）
            if is_linked:
                lines.append(f'{INDENT}healed_hover(page, client, {step.element_id}, run_id=run_id, case_id=case_id)')
            else:
                elem_dict = repr(ScriptGenerator._elem_dict(step))
                lines.append(f'{INDENT}find_element(page, {elem_dict}).hover()')

        elif action == 'upload':
            # US-RECORD-03 BR-1/BR-4：上传（回放 set_input_files 从项目 files/ 目录取件）
            filenames = (step.extra or {}).get('filenames') or []
            if not filenames and step.input_value:
                filenames = [n.strip() for n in step.input_value.split(',') if n.strip()]
            if is_linked:
                lines.append(f'{INDENT}upload_files(page, tool_get_object(client, {step.element_id}), {repr(filenames)})')
            else:
                elem_dict = repr(ScriptGenerator._elem_dict(step))
                lines.append(f'{INDENT}upload_files(page, {elem_dict}, {repr(filenames)})')

        elif action == 'download':
            # US-RECORD-03 BR-3/BR-5：下载并断言（expect_download 包裹 + 文件名硬断言 + 大小参考）
            extra = step.extra or {}
            filename = extra.get('filename') or step.input_value or ''
            size_ref = int(extra.get('size') or 0)
            if is_linked:
                lines.append(f'{INDENT}download_and_assert(page, tool_get_object(client, {step.element_id}), {repr(filename)}, {size_ref})')
            else:
                elem_dict = repr(ScriptGenerator._elem_dict(step))
                lines.append(f'{INDENT}download_and_assert(page, {elem_dict}, {repr(filename)}, {size_ref})')

        elif action == 'scroll':
            # US-RECORD-02 BR-2：滚动区域 + 滚动量（回放 wheel 滚动后等数据加载）
            delta_y = int((step.extra or {}).get('delta_y') or 0)
            if is_linked:
                # 命中元素库：库引用形态（库改定位脚本不动）
                lines.append(f'{INDENT}scroll_region(page, tool_get_object(client, {step.element_id}), {delta_y})')
            else:
                elem_dict = repr(ScriptGenerator._elem_dict(step))
                lines.append(f'{INDENT}scroll_region(page, {elem_dict}, {delta_y})')

        elif action == 'drag':
            # US-RECORD-02 BR-3：拖拽（起点 method/value + 终点 extra.target_*）
            extra = step.extra or {}
            target_dict = {
                'method': extra.get('target_method') or 'css selector',
                'value': extra.get('target_value') or '',
                'elem_index': extra.get('target_elem_index') or 0,
            }
            # 终点在 iframe 内：target_frame_chain 并入终点 dict，find_element 逐层进入后定位
            target_frame_chain = extra.get('target_frame_chain')
            if target_frame_chain:
                target_dict['frame_chain'] = target_frame_chain
            target = repr(target_dict)
            # issue #16：SVG 画布降级录制带百分比落点时，第三参透传 drop_position（坐标回放）
            drop_pos = extra.get('drop_position')
            pos_arg = f', {repr(drop_pos)}' if drop_pos else ''
            if is_linked:
                # 起点命中元素库：库引用；终点暂无双 FK，仍按 extra 内联（REPAIR 域后续）
                lines.append(f'{INDENT}drag_element(page, tool_get_object(client, {step.element_id}), {target}{pos_arg})')
            else:
                elem_dict = repr(ScriptGenerator._elem_dict(step))
                lines.append(f'{INDENT}drag_element(page, {elem_dict}, {target}{pos_arg})')

        else:
            lines.append(f'{INDENT}# 未知 action: {_oneline(action)}（步骤 {step.seq}）')

        # US-FAULT-01：容错包装收口——最后一条可执行语句包进 run_fault_step，
        # 注释行留包装外（无容错配置时零改动，零回归）
        lines = ScriptGenerator._wrap_fault_lines(lines, step)
        return lines, is_linked, is_unique, field_name, uses_rel_date, uses_var

    @staticmethod
    def _fault_label(step: RecordStep) -> str:
        """容错轨迹行标签：动作中文 + method=value（无定位步退化为 value/输入值摘要，≤80 字符）。"""
        action_text = step.get_action_display()
        if step.method:
            return f'{action_text} {step.method}={step.value}'[:80]
        return f'{action_text} {step.value or step.input_value or ""}'.strip()[:80]

    @staticmethod
    def _fault_value(step: RecordStep) -> str:
        """容错轨迹行的报告「值」（US-METRICS-03）：轨迹行结果只有「成功（第 N 次尝试）」，
        按键名 / 断言期望值 / 输入值必须随参数带出，否则中文句式只剩定位摘要。"""
        action = step.action
        if (step.extra or {}).get('extract_var'):
            return ''  # 提取步只取文本，断言期望值不参与句式
        if action == 'key_press':
            return str((step.extra or {}).get('key') or '')
        if action in ('input', 'fill', 'select', 'select_option', 'assert_text', 'assert_count',
                      'assert_attribute', 'assert_url', 'assert_title'):
            return str(step.input_value or '')
        return ''

    @staticmethod
    def _fault_params(step: RecordStep, fault: dict, label: str) -> str:
        """run_fault_step 的关键参数串：action/label 恒带，timeout/retry/continue_on_fail
        仅配置时带出（缺省=现状语义：30s 默认超时、不重试、失败即停）。"""
        parts = [f'action={step.action!r}', f'label={label!r}']
        value = ScriptGenerator._fault_value(step)
        if value:
            parts.append(f'value={value!r}')
        if fault.get('timeout'):
            parts.append(f'timeout={fault["timeout"]!r}')
        if fault.get('retry'):
            parts.append(f'retry={fault["retry"]!r}')
        if fault.get('continue_on_fail'):
            parts.append('continue_on_fail=True')
        return ', '.join(parts)

    @staticmethod
    def _wrap_fault_lines(lines, step: RecordStep):
        """US-FAULT-01 容错包装：extra.fault 存在时，把 lines 中最后一条可执行语句
        （非注释行）包进 run_fault_step——click+hover_chain 双语句只包末条真实点击
        （hover 前置是辅助动作）；纯注释步（dialog/内部协议 open/未知动作）原样返回
        （配置期 PATCH 与生成期校验 _validate_fault 已双闸拦截，此处为双保险）。
        switch_tab 等 `page = ...` 赋值语句 lambda 不能含赋值，改包右值表达式。
        """
        fault = (step.extra or {}).get('fault')
        if not fault:
            return lines
        stmt_idx = next((i for i in range(len(lines) - 1, -1, -1)
                         if not lines[i].strip().startswith('#')), None)
        if stmt_idx is None:
            return lines
        stmt = lines[stmt_idx].strip()
        label = ScriptGenerator._fault_label(step)
        params = ScriptGenerator._fault_params(step, fault, label)
        if stmt.startswith('page = '):
            lines[stmt_idx] = f'{INDENT}page = run_fault_step(page, lambda: {stmt[7:]}, {params})'
        else:
            lines[stmt_idx] = f'{INDENT}run_fault_step(page, lambda: {stmt}, {params})'
        return lines

    @staticmethod
    def _guard_optional_refs(lines, optional_vars):
        """US-FAULT-01 BR-8：引用可选变量（提取步配失败继续、未取到值为 None）的
        可执行行外包 `if __vars.get('x') is not None:` 守卫——依赖步骤跳过优先于
        失败继续；注释行不参与守卫。"""
        guarded = []
        for line in lines:
            if line.strip().startswith('#'):
                guarded.append(line)
                continue
            needed = [v for v in optional_vars
                      if f"__vars[{v!r}]" in line or f'__vars["{v}"]' in line]
            if needed:
                cond = ' and '.join(f"__vars.get({v!r}) is not None" for v in needed)
                guarded.append(f'{INDENT}if {cond}:  # US-FAULT-01 BR-8：变量未取到则跳过')
                guarded.append(INDENT + line)
            else:
                guarded.append(line)
        return guarded

    @staticmethod
    def _wrap_skip_label(lines, label: str):
        """#114：标签制跳过——命中数据表「跳过.<标签>」时整步不执行并记报告行。"""
        if not lines:
            return lines
        body = [(INDENT + line) if line.strip() else line for line in lines]
        return [
            f'{INDENT}if {label!r} in __skipped:',
            f'{INDENT}{INDENT}report_skip({label!r})',
            f'{INDENT}else:',
        ] + body

    @staticmethod
    def _render_value_refs(text):
        """{{var.x}} 引用渲染（US-REUSE-02）：纯引用 → __vars['x'] 裸表达式；
        混合文本 → f-string（var 引用转 __vars 下标表达式；{{param.x}} 占位原样保留——
        执行端逐组文本替换，且 f-string 内 {{ }} 恰是字面花括号转义，两口径同形）；
        无 var 引用 → 普通 repr。返回 (Python 表达式源码, 是否含 var 引用)。
        """
        if not text or '{{var.' not in text:
            return repr(text), False
        m = _VAR_REF_RE.fullmatch(text)
        if m:
            return f'__vars[{m.group(1)!r}]', True
        buf = []
        pos = 0
        for m in _REF_TOKEN_RE.finditer(text):
            buf.append(ScriptGenerator._escape_fstring_lit(text[pos:m.start()]))
            token = m.group(0)
            if token.startswith('{{var.'):
                # 下标键用双引号（外层单引号 f-string 花括号内禁裸 \'——Py3.12 前禁
                # 反斜杠、PEP 701 也不认字符串外的 \'；双引号全版本可解析）
                buf.append('{__vars["' + token[len('{{var.'):-len('}}')] + '"]}')
            else:
                buf.append(token)  # {{param.x}}：原样保留，执行端 _render_params 逐组替换
            pos = m.end()
        buf.append(ScriptGenerator._escape_fstring_lit(text[pos:]))
        return "f'" + ''.join(buf) + "'", True

    @staticmethod
    def _escape_fstring_lit(seg):
        """f-string 字面段转义（外层固定单引号）：反斜杠 → 单引号 → 花括号。"""
        return (seg.replace('\\', '\\\\').replace("'", "\\'")
                .replace('{', '{{').replace('}', '}}'))

    @staticmethod
    def _try_render_rel_date(value, session_date):
        """纯日期输入值 → rel_date(N) 表达式（US-REUSE-02：N=该日期 − 会话创建日的
        天数差，可负）；非纯日期全匹配 / 非法日历日 / 无基准日均不转，返回 None。"""
        if not session_date or not _PURE_DATE_RE.match(value or ''):
            return None
        try:
            year, month, day = (int(p) for p in re.split(r'[-/]', value))
            target = date(year, month, day)
        except ValueError:
            return None
        return f'rel_date({(target - session_date).days})'

    @staticmethod
    def _validate_reuse02(steps):
        """US-REUSE-02 生成期校验（返回 (errors, warnings)；errors 非空不产出脚本）：
        - {{var.x}} 引用无对应 extract_var 步 → **warning**（#40 起前置用例可注入变量，
          主用例消费 {{var.x}} 属合法场景，生成不阻断，仅告警提示）
        - {{param.x}} 引用无对应 param_name 步 → error
        - 参数名与变量名重名 → error
        - extract_var 标记落在非白名单动作（EXTRACTABLE_ACTIONS 之外的副作用动作）→ error
        """
        param_names, var_names, ref_params, ref_vars = set(), set(), set(), set()
        assertion_actions = ('assert_text', 'assert_count', 'assert_attribute',
                             'assert_url', 'assert_title')
        for step in steps:
            extra = step.extra or {}
            if extra.get('param_name'):
                param_names.add(extra['param_name'])
            if extra.get('extract_var'):
                var_names.add(extra['extract_var'])
            for m in _PARAM_REF_RE.finditer(step.input_value or ''):
                # #114：断言期望的 {{param.期望列}} 是数据驱动一等能力，不需要参数标记步
                if step.action not in assertion_actions:
                    ref_params.add(m.group(1))
            for m in _VAR_REF_RE.finditer(step.input_value or ''):
                ref_vars.add(m.group(1))
        errors = []
        warnings = []
        for name in sorted(ref_vars - var_names):
            warnings.append(
                f'变量引用 {{{{var.{name}}}}} 在本会话无提取步，执行时需由前置用例注入；'
                f'若非前置注入请检查拼写')
        for name in sorted(ref_params - param_names):
            errors.append(f'参数引用 {{{{param.{name}}}}} 无对应参数标记步骤')
        for name in sorted(param_names & var_names):
            errors.append(f'参数名与变量名重名: {name}')
        for step in steps:
            if (step.extra or {}).get('extract_var') and step.action not in EXTRACTABLE_ACTIONS:
                errors.append(
                    f'步骤 {step.seq}（{step.get_action_display()}）不能提取为变量：'
                    f'提取行会替代原动作、破坏流程，请取消标记或改标到文本/可见断言步'
                )
        return errors, warnings

    @staticmethod
    def _validate_fault(steps):
        """US-FAULT-01 生成期校验（返回错误列表，空=通过；与 PATCH 校验双闸，防存量脏数据）：
        - dialog / 未知动作步配容错（无可执行语句可包装）
        - open/switch_tab 配失败继续（导航/页态承载步失败必须停，否则后续步骤悬空）
        - 内部协议页 open 配容错（仅渲染注释行，无语句可包）
        - fault 非 dict（脏数据兜底；字段范围正常路径由 RecordStepSerializer.validate_extra 拦）
        """
        errors = []
        known_actions = {'open', 'click', 'input', 'assert_text', 'assert_visible',
                         'assert_count', 'wait', 'sleep', 'switch_tab', 'contextmenu',
                         'key_press', 'dblclick', 'upload', 'download', 'scroll', 'drag',
                         'select_option', 'dialog', 'hover', 'assert_hidden',
                         'assert_attribute', 'assert_url', 'assert_title'}
        for step in steps:
            fault = (step.extra or {}).get('fault')
            if not fault:
                continue
            label = f'步骤 {step.seq}（{step.get_action_display()}）'
            if not isinstance(fault, dict):
                errors.append(f'{label}容错配置格式非法（应为对象）')
                continue
            if step.action == 'dialog' or step.action not in known_actions:
                errors.append(f'{label}无可执行动作，不能配置容错')
                continue
            if fault.get('continue_on_fail') and step.action in ('open', 'switch_tab'):
                errors.append(f'{label}为导航/页态承载步骤，不允许失败继续')
            if (step.action == 'open'
                    and re.match(r'^(chrome|chrome-extension|about|edge|devtools|brave):',
                                 step.value or '', re.IGNORECASE)):
                errors.append(f'{label}为内部协议页（仅注释行），不能配置容错')
        return errors

    @staticmethod
    def _is_sensitive(step: RecordStep) -> bool:
        """敏感输入步骤（密码框/录制时已掩码）——回放需人工补真实值，且绝不唯一化。

        判定实现已下移共享步骤语义（执行端同一函数），此处保留生成端兼容别名。
        """
        return step_semantics.is_sensitive_step(step)

    @staticmethod
    def _is_name_field(step: RecordStep) -> bool:
        """输入步骤是否属于"名称类"字段（元素名/定位值/tag_html 含关键词）。

        ASCII 关键词按词边界匹配（username 中的 name 不算），中文关键词子串匹配。
        """
        if step.action != 'input':
            return False
        if step.element_id and step.element:
            text_to_check = f'{step.element.name} {step.element.value} {step.element.tag_html}'
        else:
            text_to_check = f'{step.value} {step.tag_html}'

        text_lower = text_to_check.lower()
        if _ASCII_NAME_KW_RE.search(text_lower):
            return True
        return any(kw in text_lower for kw in _CJK_NAME_KEYWORDS)
