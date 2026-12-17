"""共享步骤执行语义（US-RECORD-05 前置链 / debug 回放 / Agent 前置共用一份解释器）。

动作分派、变量渲染、chain 累积、断言、受限提取、对话框口径、标签页、deadline／取消
和错误分类只在这里实现一次；本地服务端前置与 Agent 本机前置都调用本模块，禁止再维护
第二份解释器。

红线：本模块不得 import Django settings／ORM／服务端 ScriptGenerator，随 client_runtime
整体打进客户端 ZIP。平台能力全部由调用方经 ActionContext 注入：

- ``element_provider``：``get_element(element_id)`` / ``self_heal(...)``（服务端 ORM 直读直写
  或 Agent HTTP 通道）；
- ``file_provider``：``prepare_upload(filenames)`` 本轮上传取件目录；
- ``dialog_policy``：声明式对话框期望口径（监听由调用方按本地／Agent 现场安装）；
- ``render_context``：``{param, chain_vars, chain_generate, env}`` 三域变量渲染上下文。

Agent 专属动作（``evaluate``／``script``／``goto``／``wait_until``）不进入本模块：它们只在
agent_runtime 的动作分发里存在，避免把任意脚本执行能力带进服务端本地前置。
"""
import logging
import re
import time
from pathlib import Path

try:
    from client_runtime.public import tools as tools_mod
except ImportError:  # 以 client_runtime 为 sys.path 根（pytest/脚本直跑）
    from public import tools as tools_mod

logger = logging.getLogger(__name__)

# 归一化步骤字段（服务端 ORM→JSON 适配与 Agent 纯 JSON 计划的同一形状）
STEP_FIELDS = ('action', 'seq', 'method', 'value', 'input_value', 'elem_index',
               'element_id', 'tag_html', 'locators', 'extra', 'frame_chain')

# 变量渲染字段（与 agent_runtime 的 _RENDER_ACTION_KEYS 同集合；``input`` 为
# ``input_value`` 的历史别名，语义字段 9 个）。渲染只在共享核完成一次，避免服务端
# 只渲染部分字段、Agent 渲染另一批字段的分叉。
RENDER_KEYS = ('input_value', 'expected', 'text', 'input', 'value', 'target',
               'url', 'target_value', 'attribute', 'operator')
_EXTRA_RENDER_KEYS = ('target_value', 'attribute', 'operator')

# 断言步骤的 extra 白名单（fault／container 等不进入 elem 字典）
ASSERT_EXTRA_KEYS = ('timeout_ms', 'nowait', 'operator', 'attribute')

# 共享核覆盖的动作全集（等于原 debug_interpreter.execute_step 的全部分支）
STEP_ACTIONS = (
    'open', 'click', 'input', 'select_option',
    'assert_text', 'assert_visible', 'assert_hidden', 'assert_attribute',
    'assert_url', 'assert_title', 'assert_count',
    'wait', 'sleep', 'switch_tab', 'contextmenu', 'dialog', 'key_press',
    'dblclick', 'hover', 'upload', 'download', 'scroll', 'drag',
)

# Agent 专属动作：不进入共享核（本地前置不得执行任意脚本）
AGENT_ONLY_ACTIONS = ('evaluate', 'script', 'goto', 'wait_until')

# 声明式提取白名单：其余动作携带 extract_var 不提取（生成期已按同口径报错）
EXTRACTABLE_ACTIONS = ('assert_text', 'assert_visible')

# 浏览器内部协议页（不可导航，同生成端 open 分支口径）
_INTERNAL_PROTOCOL_RE = re.compile(
    r'^(chrome|chrome-extension|about|edge|devtools|brave):', re.IGNORECASE)


class StepError(RuntimeError):
    """步骤语义失败：category 供上层错误映射（navigation/locator/assertion/timeout/...）。"""

    def __init__(self, message, category='locator', code=None):
        super().__init__(message)
        self.category = category
        self.code = code or category


def field(step, name, default=None):
    """步骤字段读取：归一化 dict 优先，同时兼容 ORM 步骤对象（同一纯函数下移）。"""
    if isinstance(step, dict):
        return step.get(name, default)
    return getattr(step, name, default)


def _as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _extra_of(step) -> dict:
    extra = field(step, 'extra')
    return extra if isinstance(extra, dict) else {}


def normalize_step(step) -> dict:
    """ORM 步骤／计划条目 → 共享执行核的纯 JSON 步骤（字段白名单固定，顺序稳定）。

    只做结构化归一（extra 必须是 dict、locators/frame_chain 必须是 list），不渲染变量、
    不改写定位值——渲染由 ``ActionContext.render`` 统一完成一次。
    """
    extra = dict(_extra_of(step))
    locators = field(step, 'locators')
    locators = list(locators) if isinstance(locators, (list, tuple)) else []
    frame_chain = field(step, 'frame_chain') or extra.get('frame_chain') or []
    frame_chain = list(frame_chain) if isinstance(frame_chain, (list, tuple)) else []
    return {
        'action': str(field(step, 'action') or ''),
        'seq': _as_int(field(step, 'seq'), 0),
        'method': field(step, 'method'),
        'value': field(step, 'value'),
        'input_value': field(step, 'input_value'),
        'elem_index': _as_int(field(step, 'elem_index'), 0),
        'element_id': field(step, 'element_id'),
        'tag_html': field(step, 'tag_html'),
        'locators': locators,
        'extra': extra,
        'frame_chain': frame_chain,
    }


def is_select_step(step) -> bool:
    """#109：select_option 新动作，或旧 input 步骤的 tag_html 快照含原生 select。"""
    action = field(step, 'action')
    if action == 'select_option':
        return True
    return action == 'input' and '<select' in (field(step, 'tag_html') or '').lower()


def is_sensitive_step(step) -> bool:
    """敏感输入步骤（密码框／录制时已掩码）——回放取 secrets 首键值，且绝不唯一化。"""
    if _extra_of(step).get('sensitive'):
        return True
    if (field(step, 'input_value') or '') == '***':
        return True
    tag = (field(step, 'tag_html') or '').lower()
    if 'type="password"' in tag or "type='password'" in tag:
        return True
    return False


def assert_extra(step, keys=ASSERT_EXTRA_KEYS) -> dict:
    """断言步骤 extra 白名单透传（fault／container 等不进入 elem 字典）。"""
    extra = _extra_of(step)
    return {key: extra[key] for key in keys if key in extra}


def elem_dict(step, include_tag_html: bool = False) -> dict:
    """未命中元素库步骤的内联定位字典（与 ScriptGenerator._elem_dict 同形）。

    elem_index 用步骤真值；extra.container／frame_chain 并入（限定搜索范围／逐层进 frame）；
    include_tag_html（#112）供断言内联 dict 携带 HTML 快照（C 形态自愈需要）。
    """
    extra = _extra_of(step)
    d = {'method': field(step, 'method') or 'css selector',
         'value': field(step, 'value'),
         'elem_index': field(step, 'elem_index') or 0}
    container = extra.get('container')
    if container:
        d['container'] = container
    frame_chain = field(step, 'frame_chain') or extra.get('frame_chain')
    if frame_chain:
        d['frame_chain'] = frame_chain
    locators = field(step, 'locators')
    if locators:
        d['locators'] = locators
    tag_html = field(step, 'tag_html')
    if include_tag_html and tag_html:
        d['tag_html'] = tag_html
    extra_whitelist = assert_extra(step)
    if extra_whitelist:
        d['extra'] = extra_whitelist
    return d


def is_empty_chain_value(value) -> bool:
    """链级变量空值判定：None／空串／纯空白视为空（空值不生成、不覆盖同名变量）。"""
    return bool(tools_mod._is_empty_chain_value(value))


def set_chain_var(chain_vars: dict, name, value) -> bool:
    """写入链级变量：同名后者非空覆盖；None／空串／纯空白不生成、不覆盖。"""
    if not isinstance(chain_vars, dict) or not name:
        return False
    if is_empty_chain_value(value):
        return False
    chain_vars[str(name)] = value
    return True


def render_variables(text, param=None, chain_vars=None, chain_generate=False, env_vars=None):
    """三域变量渲染（param/chain/env + rand），薄封装公共实现。"""
    return tools_mod.render_variables(text, param, chain_vars, chain_generate, env_vars)


def render_step(step, param=None, chain_vars=None, chain_generate=False, env_vars=None):
    """对单步的可渲染字段做一次三域渲染，返回新 dict（不改写入参步骤）。

    覆盖 ``RENDER_KEYS`` 的 9 个语义字段（含 ``input`` 别名），其中 target_value／
    attribute／operator 属于 ``extra``；未含 ``{{`` 的字段原样保留。
    """
    rendered = dict(step) if isinstance(step, dict) else dict(normalize_step(step))
    raw_extra = rendered.get('extra')
    extra = dict(raw_extra) if isinstance(raw_extra, dict) else {}
    touched_extra = False
    for key in RENDER_KEYS:
        in_extra = key in _EXTRA_RENDER_KEYS
        value = extra.get(key) if in_extra else rendered.get(key)
        if not isinstance(value, str) or '{{' not in value:
            continue
        new_value, _, _ = render_variables(
            value, param, chain_vars, chain_generate, env_vars)
        if in_extra:
            extra[key] = new_value
            touched_extra = True
        else:
            rendered[key] = new_value
    if touched_extra:
        rendered['extra'] = extra
    return rendered


def dialog_expectations_of(steps) -> list:
    """从步骤流提取对话框期望队列（RECORD-04：会话创建时一次安装）。"""
    return [
        {
            'type': _extra_of(s).get('type', ''),
            'message': _extra_of(s).get('message', ''),
            'action': _extra_of(s).get('action', 'accept'),
            'prompt_text': _extra_of(s).get('prompt_text', ''),
        }
        for s in steps if field(s, 'action') == 'dialog'
    ]


def paced_wait(ctx, seconds, pump=False):
    """等待步按 0.2s 分片推进：每片检查中止信号与总预算。

    pump=True 走 page.wait_for_timeout（保持 Playwright 事件泵，对话框处理器照常触发）；
    pump=False 走 time.sleep（sleep 步原语义）。超出预算抛 TimeoutError，收到中止信号
    抛 RuntimeError('用户中止前置预备')——由前置链收口为 prep_failed，不再整链空等。
    """
    deadline = getattr(ctx, 'deadline', None)
    stop_event = getattr(ctx, 'stop_event', None)
    try:
        total = max(0.0, float(seconds or 0))
    except (TypeError, ValueError):
        total = 0.0
    end = time.monotonic() + total
    while True:
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError('用户中止前置预备')
        now = time.monotonic()
        if deadline is not None and now >= deadline:
            raise TimeoutError('前置链执行超时')
        if now >= end:
            return
        chunk = min(0.2, end - now)
        if deadline is not None:
            chunk = min(chunk, max(0.01, deadline - now))
        if pump:
            ctx.page.wait_for_timeout(int(chunk * 1000) or 1)
        else:
            time.sleep(chunk)


class DialogPolicy:
    """声明式对话框期望口径（共享核的 dialog 动作只留痕，不自行安装页面监听）。

    本地前置按 entry 安装／注销 page.on('dialog')，Agent 前置在同一 context 注入；
    监听生命周期归调用方，避免共享核与「主录制保持打开」语义冲突。
    """

    def __init__(self, expectations=None, keep_open=False):
        self.expectations = list(expectations or [])
        self.keep_open = bool(keep_open)

    def note_for(self, step) -> str:
        extra = _extra_of(step)
        return (f'对话框 {extra.get("type", "")}'
                f'（按录制选择 {extra.get("action", "accept")} 处理）')


class UploadDirFileProvider:
    """上传取件目录适配：本轮上传把目录写入 tools 模块态（py 脚本通路同口径）。"""

    def __init__(self, upload_dir):
        self.upload_dir = Path(upload_dir) if upload_dir is not None else None

    def prepare_upload(self, filenames=None):
        if self.upload_dir is not None:
            tools_mod._FILES_DIR = self.upload_dir
        return self.upload_dir


class ActionContext:
    """共享执行上下文：页面 + 平台适配器 + 预算／取消 + 变量渲染上下文。

    ``page`` 随 switch_tab 更新（调用方读回）；``chain_vars`` 与调用方传入的 dict
    同一对象，渲染与提取都原地累积。debug／auth 回放不传 ``render_context`` → 零渲染，
    行为与迁移前完全一致。
    """

    def __init__(self, page, element_provider=None, file_provider=None, secrets=None,
                 deadline=None, stop_event=None, dialog_policy=None,
                 render_context=None, run_id=None, case_id=None):
        self.page = page
        self.element_provider = element_provider
        self.file_provider = file_provider
        self.secrets = dict(secrets) if isinstance(secrets, dict) else {}
        self.deadline = deadline
        self.stop_event = stop_event
        self.dialog_policy = dialog_policy if dialog_policy is not None else DialogPolicy()
        self.render_context = dict(render_context) if isinstance(render_context, dict) else {}
        self.run_id = run_id
        self.case_id = case_id

    @property
    def default_secret(self) -> str:
        """掩码步替换值（与 apply_secret_placeholders 首键占位同口径）。"""
        return next(iter(self.secrets.values()), '') if self.secrets else ''

    @property
    def chain_vars(self) -> dict:
        chain_vars = self.render_context.get('chain_vars')
        if not isinstance(chain_vars, dict):
            chain_vars = {}
            self.render_context['chain_vars'] = chain_vars
        return chain_vars

    def ensure_alive(self):
        """步骤入口的取消／预算检查（等待步另按分片检查）。"""
        if self.stop_event is not None and self.stop_event.is_set():
            raise RuntimeError('用户中止前置预备')
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise TimeoutError('前置链执行超时')

    def render(self, step):
        """变量渲染唯一入口：无 render_context 时零改动透传（debug／auth 回放）。"""
        if not self.render_context:
            return step
        context = self.render_context
        return render_step(
            step,
            param=context.get('param'),
            chain_vars=self.chain_vars,
            chain_generate=bool(context.get('chain_generate')),
            env_vars=context.get('env'),
        )


def error_category(exc) -> str:
    """异常 → 协议错误分类（WP3／WP4 上行映射用；不含敏感内容）。"""
    if isinstance(exc, StepError):
        return exc.category
    if isinstance(exc, AssertionError):
        return 'assertion'
    if type(exc).__name__ == 'TimeoutError' or isinstance(exc, TimeoutError):
        return 'timeout'
    text = str(exc or '')
    if '用户中止' in text:
        return 'cancelled'
    if '超时' in text:
        return 'timeout'
    if '已停用' in text or '定位' in text or '自愈' in text:
        return 'locator'
    if '浏览器' in text and ('关闭' in text or '断开' in text or '崩溃' in text):
        return 'browser_lost'
    if 'net::' in text or 'ERR_' in text or 'navigat' in text.lower():
        return 'navigation'
    return 'locator'


def _provider(ctx):
    provider = getattr(ctx, 'element_provider', None)
    if provider is None:
        raise StepError('步骤绑定元素但未提供 element_provider', category='locator')
    return provider


def _linked_target(ctx, step) -> dict:
    """元素库回源（element_id 优先，禁用元素由 provider 阻断）。"""
    return tools_mod.tool_get_object(_provider(ctx), field(step, 'element_id'))


def _assert_target(ctx, step) -> dict:
    """断言目标与生成端 _assert_target_arg 同构：绑定合并 extra，未绑带 tag_html。"""
    if field(step, 'element_id') is not None:
        target = _linked_target(ctx, step)
        extra = assert_extra(step)
        return dict(target, extra=extra) if extra else target
    return elem_dict(step, include_tag_html=True)


def _action_target(ctx, step) -> dict:
    """动作目标：绑定走元素库回源（含停用阻断），未绑走内联定位 dict。"""
    if field(step, 'element_id') is not None:
        return _linked_target(ctx, step)
    return elem_dict(step)


def input_value_of(step, ctx) -> str:
    """input 步回放取值：敏感掩码 → secrets 首键值；否则录制原值（不唯一化）。"""
    if is_sensitive_step(step):
        return ctx.default_secret or (field(step, 'input_value') or '')
    return field(step, 'input_value') or ''


def _extract_var_of(step):
    """声明式提取变量名：仅 assert_text／assert_visible 生效，其余动作不提取。"""
    if field(step, 'action') not in EXTRACTABLE_ACTIONS:
        return ''
    return str(_extra_of(step).get('extract_var') or '')


def extract_text(ctx, step) -> str:
    """读取目标元素 inner_text().strip()（提取替代原断言语义）。"""
    target = _action_target(ctx, step)
    text = tools_mod.find_element(ctx.page, target).inner_text()
    return (text or '').strip()


def _apply_file_provider(ctx, filenames):
    provider = getattr(ctx, 'file_provider', None)
    if provider is not None:
        provider.prepare_upload(filenames)


def execute_step(ctx, step) -> dict:
    """执行单个归一化步骤（定位→动作；变量渲染在此完成一次）。

    返回 ``{'ok': True, 'note'?: str, 'extracted'?: {名: 值}}``；switch_tab 会更新
    ``ctx.page``（调用方须读回）。动作自身异常向上抛，由调用方按步骤失败收口。
    """
    ctx.ensure_alive()
    step = ctx.render(step)
    action = field(step, 'action')
    if action in AGENT_ONLY_ACTIONS:
        raise StepError(f'共享执行核不支持 Agent 专属动作: {action!r}', category='protocol')
    if action not in STEP_ACTIONS:
        raise StepError(f'不支持的步骤动作: {action!r}', category='protocol')

    extra = _extra_of(step)
    is_linked = field(step, 'element_id') is not None
    run_id = getattr(ctx, 'run_id', None)
    case_id = getattr(ctx, 'case_id', None)

    if action == 'open':
        # 内部协议页不可导航：no-op 成功（同生成端注释行语义）
        if _INTERNAL_PROTOCOL_RE.match(field(step, 'value') or ''):
            return {'ok': True, 'note': f'跳过内部协议页：{field(step, "value")}'}
        ctx.page.goto(field(step, 'value'))

    elif action == 'click':
        # hover 依赖的菜单项：点击前补 hover 触发器（elemIndex 键名归一）
        hover_chain = extra.get('hover_chain')
        if hover_chain:
            if isinstance(hover_chain, dict):
                trigger = {
                    'method': hover_chain.get('method') or 'css selector',
                    'value': hover_chain.get('value') or '',
                    'elem_index': (hover_chain.get('elem_index',
                                                  hover_chain.get('elemIndex', 0)) or 0),
                }
            else:
                trigger = {'method': 'css selector', 'value': str(hover_chain),
                           'elem_index': 0}
            tools_mod.find_element(ctx.page, trigger).hover()
        if is_linked:
            tools_mod.healed_click(ctx.page, _provider(ctx), field(step, 'element_id'),
                                   run_id=run_id, case_id=case_id)
        else:
            tools_mod.find_element(ctx.page, elem_dict(step)).click()

    elif action in ('input', 'select_option'):
        if is_select_step(step):
            value = field(step, 'input_value') or ''
            option_value = extra.get('option_value') if action == 'select_option' else None
            if is_linked:
                tools_mod.healed_select_option(
                    ctx.page, _provider(ctx), field(step, 'element_id'), value,
                    option_value=option_value, run_id=run_id, case_id=case_id)
            else:
                target = tools_mod.find_element(ctx.page, elem_dict(step))
                tools_mod.select_option_smart(target, value, option_value)
        else:
            value = input_value_of(step, ctx)
            if is_linked:
                tools_mod.healed_fill(ctx.page, _provider(ctx), field(step, 'element_id'),
                                      value, run_id=run_id, case_id=case_id)
            else:
                tools_mod.find_element(ctx.page, elem_dict(step)).fill(value)

    elif action == 'assert_text':
        extract_var = _extract_var_of(step)
        if extract_var:
            value = extract_text(ctx, step)
            set_chain_var(ctx.chain_vars, extract_var, value)
            return {'ok': True, 'extracted': {extract_var: value}}
        tools_mod.assert_text(ctx.page, _assert_target(ctx, step),
                              field(step, 'input_value') or '')

    elif action == 'assert_visible':
        extract_var = _extract_var_of(step)
        if extract_var:
            value = extract_text(ctx, step)
            set_chain_var(ctx.chain_vars, extract_var, value)
            return {'ok': True, 'extracted': {extract_var: value}}
        tools_mod.assert_visible(ctx.page, _assert_target(ctx, step))

    elif action == 'assert_hidden':
        tools_mod.assert_hidden(ctx.page, _assert_target(ctx, step))

    elif action == 'assert_attribute':
        tools_mod.assert_attribute(ctx.page, _assert_target(ctx, step),
                                   field(step, 'input_value') or '')

    elif action in ('assert_url', 'assert_title'):
        wait_extra = assert_extra(step, keys=('timeout_ms', 'nowait'))
        fn = tools_mod.assert_url if action == 'assert_url' else tools_mod.assert_title
        fn(ctx.page, field(step, 'input_value') or '',
           operator=extra.get('operator') or 'contains',
           elem={'extra': wait_extra} if wait_extra else None)

    elif action == 'assert_count':
        # 期望数量取录制 input_value，非法值退 1（同生成端渲染口径）
        try:
            expected = int(field(step, 'input_value'))
        except (TypeError, ValueError):
            expected = 1
        tools_mod.assert_count(ctx.page, _assert_target(ctx, step), expected)

    elif action == 'wait':
        paced_wait(ctx, field(step, 'value') or 1, pump=True)

    elif action == 'sleep':
        paced_wait(ctx, field(step, 'value') or 1)

    elif action == 'switch_tab':
        ctx.page = tools_mod.switch_tab(ctx.page, extra.get('tab_id', ''))

    elif action == 'contextmenu':
        if is_linked:
            tools_mod.healed_contextmenu(ctx.page, _provider(ctx), field(step, 'element_id'),
                                         run_id=run_id, case_id=case_id)
        else:
            tools_mod.find_element(ctx.page, elem_dict(step)).click(button='right')

    elif action == 'dialog':
        # 对话框由会话创建/前置条目安装的期望队列统一处理（本步仅留痕）
        return {'ok': True, 'note': ctx.dialog_policy.note_for(step)}

    elif action == 'key_press':
        key = extra.get('key', 'Enter')
        press_count = int(extra.get('press_count') or 1)
        if is_linked:
            tools_mod.press_key(ctx.page, key,
                                focus=_linked_target(ctx, step),
                                press_count=press_count)
        elif field(step, 'value'):
            focus = {'method': field(step, 'method'), 'value': field(step, 'value'),
                     'elem_index': field(step, 'elem_index') or 0}
            tools_mod.press_key(ctx.page, key, focus=focus, press_count=press_count)
        else:
            tools_mod.press_key(ctx.page, key, focus=None, press_count=press_count)

    elif action == 'dblclick':
        if is_linked:
            tools_mod.healed_dblclick(ctx.page, _provider(ctx), field(step, 'element_id'),
                                      run_id=run_id, case_id=case_id)
        else:
            tools_mod.find_element(ctx.page, elem_dict(step)).dblclick()

    elif action == 'hover':
        if is_linked:
            tools_mod.healed_hover(ctx.page, _provider(ctx), field(step, 'element_id'),
                                   run_id=run_id, case_id=case_id)
        else:
            tools_mod.find_element(ctx.page, elem_dict(step)).hover()

    elif action == 'upload':
        filenames = extra.get('filenames') or []
        if not filenames and field(step, 'input_value'):
            filenames = [n.strip() for n in str(field(step, 'input_value')).split(',')
                         if n.strip()]
        _apply_file_provider(ctx, filenames)
        tools_mod.upload_files(ctx.page, _action_target(ctx, step), filenames)

    elif action == 'download':
        filename = extra.get('filename') or field(step, 'input_value') or ''
        size_ref = int(extra.get('size') or 0)
        tools_mod.download_and_assert(ctx.page, _action_target(ctx, step), filename, size_ref)

    elif action == 'scroll':
        delta_y = _as_int(extra.get('delta_y'), 0)
        tools_mod.scroll_region(ctx.page, _action_target(ctx, step), delta_y)

    elif action == 'drag':
        target = {
            'method': extra.get('target_method') or 'css selector',
            'value': extra.get('target_value') or '',
            'elem_index': extra.get('target_elem_index') or 0,
        }
        # 终点在 iframe 内：target_frame_chain 并入终点 dict，find_element 逐层进入后定位
        if extra.get('target_frame_chain'):
            target['frame_chain'] = extra['target_frame_chain']
        drop_pos = extra.get('drop_position')
        src = _action_target(ctx, step)
        if drop_pos:
            tools_mod.drag_element(ctx.page, src, target, drop_pos)
        else:
            tools_mod.drag_element(ctx.page, src, target)

    return {'ok': True}
