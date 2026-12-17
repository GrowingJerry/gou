"""Playwright 客户端工具库（兼容旧 Selenium 风格）。

用法：
  python tools.py --server http://127.0.0.1:8000 --token xxx --case-id 1 --host https://example.com
"""
import argparse
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import requests
from playwright.sync_api import Browser, Page, sync_playwright  # noqa: F401

try:
    from public.self_healing import assert_confidence_threshold, heal_element  # 包模式（pytest / python -m client_runtime.public.tools）
except ImportError:
    sys.path.insert(0, str(Path(__file__).parent))
    from self_healing import assert_confidence_threshold, heal_element  # 脚本直跑模式（python public/tools.py）

try:
    from public.html_runner import source_step
except ImportError:
    from html_runner import source_step

logger = logging.getLogger(__name__)

# 失败截图数量上限（1.10.1；防止用例循环失败占满磁盘）
FAILURE_SCREENSHOT_MAX = 5

# 步骤截图数量上限（--screenshot-mode all 用，防止长用例报告体积爆炸）
STEP_SCREENSHOT_MAX = 50

# 默认报告目录：<client_runtime>/reports（独立直跑截图 / 自愈兜底截图用；生产路径不变）
DEFAULT_REPORT_DIR = Path(__file__).resolve().parent.parent / 'reports'


def capture_step_screenshot(page, report_dir, step_name: str = 'step', run_id=None):
    """步骤级截图（--screenshot-mode all / xlsx screenshot 关键字用）。

    与失败截图同落盘规则（reports/run_<id>/screenshots/），独立上限 50。
    截图前短暂等待页面渲染，并禁用动画，避免动作成功后的过渡画面被过早记录。
    返回截图文件路径 Path；达上限或失败返回 None（不抛异常，不阻断执行）。
    """
    try:
        report_dir = Path(report_dir)
        if run_id:
            screenshot_dir = report_dir / f'run_{run_id}' / 'screenshots'
        else:
            screenshot_dir = report_dir / 'screenshots'
        screenshot_dir.mkdir(parents=True, exist_ok=True)

        if len(list(screenshot_dir.glob('step_*.png'))) >= STEP_SCREENSHOT_MAX:
            logger.warning(f'步骤截图已达上限 {STEP_SCREENSHOT_MAX}，跳过本次截图')
            return None

        # step_name 可能含选择器特殊字符（# = / 等），文件名净化（保留中文）
        safe_name = re.sub(r'[^\w一-鿿-]', '_', step_name)[:40] or 'step'
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]
        filepath = screenshot_dir / f'step_{safe_name}_{timestamp}.png'
        page.wait_for_timeout(200)
        page.screenshot(path=str(filepath), full_page=True, animations='disabled')
        return filepath
    except Exception as e:
        logger.warning(f'步骤截图失败: {e}')
        return None


def capture_failure_screenshot(page, report_dir, step_name: str = 'failure',
                               run_id=None, inline: bool = False):
    """失败时截图，保存到 reports/run_<run_id>/screenshots/（无 run_id 时 screenshots/ 根目录）。

    返回截图文件路径 Path；达到上限或截图失败返回 None（不抛异常，不阻断执行）。
    inline 参数透传给调用方语义（本函数不内嵌，由 HTMLReportGenerator.add_screenshot 决定）。
    """
    try:
        report_dir = Path(report_dir)
        if run_id:
            screenshot_dir = report_dir / f'run_{run_id}' / 'screenshots'
        else:
            screenshot_dir = report_dir / 'screenshots'
        screenshot_dir.mkdir(parents=True, exist_ok=True)

        if len(list(screenshot_dir.glob('*.png'))) >= FAILURE_SCREENSHOT_MAX:
            logger.warning(f'截图数量已达上限 {FAILURE_SCREENSHOT_MAX}，跳过本次截图')
            return None

        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]
        filepath = screenshot_dir / f'{step_name}_{timestamp}.png'
        page.screenshot(path=str(filepath), full_page=True)
        logger.info(f'失败截图已保存: {filepath}')
        return filepath
    except Exception as e:
        logger.warning(f'失败截图失败: {e}')
        return None


def _capture_and_register_failure(page, html_gen, report_dir, run_id, step_name, error,
                                  inline: bool = True) -> str:
    """统一失败截图入口（1.10.2）：截图 + 注册到报告，label 含错误类型。

    返回截图**文件名**（#116：随 error_info.fail_screenshot 回传，聚合页据此内联）；
    未截图/异常时返回空串。inline 默认 True（base64 内嵌）：报告经客户端回传后在平台
    服务端渲染，客户端本地相对路径不可达——内嵌是平台在线查看场景的唯一可靠方案。
    全程不抛异常（截图失败不影响主流程）。
    """
    if page is None or html_gen is None:
        return ''
    try:
        shot_path = capture_failure_screenshot(
            page, report_dir, step_name=step_name, run_id=run_id)
        if shot_path:
            html_gen.add_screenshot(f'失败：{type(error).__name__}', shot_path, inline=inline)
            logger.info(f'失败截图已注册到报告: {shot_path}')
            return Path(shot_path).name
    except Exception as e:
        logger.warning(f'失败截图注册异常（不影响主流程）: {e}')
    return ''


# ========== 配置解析 ==========

def parse_args():
    """解析命令行参数，优先级：CLI > client_config.json"""
    parser = argparse.ArgumentParser(description='Playwright 客户端执行器')
    parser.add_argument('--server', help='平台服务端地址，如 http://127.0.0.1:8000')
    parser.add_argument('--token', help='API Token（X-Client-Token）')
    parser.add_argument('--case-id', type=int, help='用例 ID')
    parser.add_argument('--run-id', type=int, help='运行记录 ID（结果回传目标）')
    parser.add_argument('--script', help='用例脚本路径（.py 或 .xlsx，按扩展名分派执行）')
    parser.add_argument('--host', help='被测环境地址')
    parser.add_argument('--retry', type=int, default=1, help='失败重试次数')
    parser.add_argument('--local', action='store_true', help='本地调试模式（不连平台）')
    parser.add_argument('--keyword-file', help='关键字驱动表 .xlsx 路径（提供则执行关键字驱动用例）')
    parser.add_argument('--screenshot-mode', choices=['failure', 'all', 'off'],
                        help='截图模式：failure=仅失败截图（默认）/ all=每步截图 / off=关闭')
    parser.add_argument('--ignore-https-errors', action='store_true',
                        help='HTTPS 证书放行（US-ENV-01：自签证书环境，随任务下发不落盘）')
    parser.add_argument('--auth-profile-id', type=int, default=None,
                        help='登录态档案 ID（US-AUTH-02：执行器经 B8 拉取注入；缺省=不注入按现状执行）')
    parser.add_argument('--viewport', default=None,
                        help='回放视口，形如 1280x720（US-ENV-02：录制时配置随任务下发；非法格式忽略，回退默认 1920x1080）')
    parser.add_argument('--pre-context-file', default=None,
                        help='前置上下文文件绝对路径（#40/#41：服务端拉起前写 run_<run_id>/pre_context.json；'
                             '缺省=无注入零回归，给了路径却读不到则报错退出非零）')
    return parser.parse_args()


def load_config():
    """从 client_config.json 加载配置"""
    config_path = Path(__file__).parent.parent / 'client_config.json'
    if config_path.exists():
        with open(config_path, encoding='utf-8') as f:
            return json.load(f)
    return {}


def _parse_viewport(value):
    """解析视口配置为 {'width': w, 'height': h}（US-ENV-02）。

    接受 CLI 字符串形态 '1280x720' 或 dict 形态 {'width': ..., 'height': ...}；
    非法/非正数 → 警告并返回 None（回退 create_page 默认 1920x1080，不阻断执行）。
    """
    if not value:
        return None
    try:
        if isinstance(value, dict):
            w, h = int(value['width']), int(value['height'])
        else:
            w, h = (int(part) for part in str(value).lower().split('x', 1))
        if w <= 0 or h <= 0:
            raise ValueError('宽高须为正整数')
        return {'width': w, 'height': h}
    except (KeyError, TypeError, ValueError):
        logger.warning(f'viewport 配置非法（{value}），回退默认 1920x1080')
        return None


def get_config():
    """合并 CLI 和 JSON 配置，CLI 优先"""
    args = parse_args()
    config = load_config()
    return {
        'server': args.server or config.get('server'),
        'token': args.token or config.get('token'),
        'case_id': args.case_id or config.get('case_id'),
        'run_id': args.run_id or config.get('run_id'),
        'script': args.script or config.get('script'),
        'host': args.host or config.get('host'),
        'retry': args.retry or config.get('retry', 1),
        'local': args.local,
        'screenshot_mode': args.screenshot_mode or config.get('screenshot_mode', 'failure'),
        'ignore_https_errors': bool(args.ignore_https_errors or config.get('ignore_https_errors', False)),  # US-ENV-01
        'auth_profile_id': args.auth_profile_id or config.get('auth_profile_id'),  # US-AUTH-02 登录态注入
        'viewport': _parse_viewport(args.viewport or config.get('viewport')),  # US-ENV-02 回放视口
        'pre_context_file': args.pre_context_file or config.get('pre_context_file'),  # #40/#41 前置上下文文件通道
    }


# ========== 编排上下文注入（#40 前置变量 / #41 登录态会话；pre_context.json 文件通道） ==========

def _load_pre_context(path):
    """#40/#41 前置上下文加载：服务端拉起子进程前写 run_<run_id>/pre_context.json，
    cmd 经 --pre-context-file 传入绝对路径（替代旧 UI_* 环境变量通道）。

    参数未提供 → {}（无注入内容的普通 run 不带该参数，零回归旧路）；
    文件缺失/JSON 解析失败/非对象 → logger 报错 + sys.exit(2)（fail-closed：
    带参却读不到说明服务端写入链路断裂，静默降级会丢注入继续跑出假绿）。
    """
    if not path:
        return {}
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, TypeError, ValueError) as e:
        logger.error(f'前置上下文文件读取/解析失败（{path}）: {e}')
        sys.exit(2)
    if not isinstance(data, dict):
        logger.error(f'前置上下文文件非 JSON 对象（{path}），无法注入')
        sys.exit(2)
    return data


def _inject_extracted_vars(module, injected_vars):
    """#40 前置变量灌入：脚本模块加载后、run() 前 update 进模块级 __vars。

    模块级 `__vars = {}` 初始化在模块 exec 时已跑完，update 覆盖在其后——
    同名注入值覆盖脚本初值（脚本提取步运行时再覆盖同名键，语义同前置合并序）。
    """
    if not injected_vars:
        return
    current = getattr(module, '__vars', None)
    if not isinstance(current, dict):
        module.__dict__['__vars'] = {}
        current = module.__dict__['__vars']
    current.update(injected_vars)


SKIP_COLUMN_PREFIX = '跳过.'


def report_skip(label: str):
    """#114：数据表控制列命中 → 记「按数据表跳过」步骤行（不视为失败）。"""
    if _ACTIVE_REPORTER is not None and not _FAULT_ACTIVE:
        _ACTIVE_REPORTER.add_step('skip', str(label or ''), '按数据表跳过')
    return True


def _inject_skip_labels(module, group):
    """#114：按当前数据行「跳过.<标签>=true」计算跳过集合，注入脚本模块 __skipped。

    列名即步骤业务段标签（标签制，见 #114 评论 #1）；空组注入空集合，保证脚本内
    `if '标签' in __skipped` 恒可求值。
    """
    labels = set()
    for key, value in (group or {}).items():
        key_text = str(key)
        if not key_text.startswith(SKIP_COLUMN_PREFIX):
            continue
        flag = str(value).strip().lower()
        if flag in ('true', '1', 'yes', 'y', '是'):
            name = key_text[len(SKIP_COLUMN_PREFIX):].strip()
            if name:
                labels.add(name)
    module.__dict__['__skipped'] = labels
    return labels


def _collect_extracted_vars(module_vars, secret_keys) -> dict:
    """#40 提取变量采集：读脚本模块 __vars dict，剔 secrets 键名与不可 JSON 序列化值。

    secrets 键名集合不得进入变量通道（与 get_case_secrets 同红线——提取步若把
    敏感值渲染结果写进同名变量，键过滤保证凭证不出执行器）。
    """
    if not isinstance(module_vars, dict):
        return {}
    secret_keys = set(secret_keys or ())
    out = {}
    for key, value in module_vars.items():
        if key in secret_keys:
            continue
        try:
            json.dumps(value)
        except (TypeError, ValueError):
            continue  # 不可 JSON 序列化值不上行（page/locator 等运行时对象）
        out[key] = value
    return out


# ========== 平台 API 调用（替代旧版 waibu_get_object） ==========

class PlatformClient:
    def __init__(self, server: str, token: str):
        self.server = server.rstrip('/')
        self.headers = {'X-Client-Token': token}

    def get_element(self, element_id: int) -> dict:
        """从平台拉取元素定位信息（替代旧 waibu_get_object）。

        US-ELEM-04：元素已停用（disabled）时显式报错阻断——不静默拿旧定位空跑；
        旧服务端无 disabled 字段时 get 缺省 False，行为不变（向后兼容）。
        """
        url = f'{self.server}/api/v1/ui/client/elements/{element_id}/'
        resp = requests.get(url, headers=self.headers, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        element = data.get('data', {})
        if element.get('disabled'):
            raise RuntimeError(f"元素『{element.get('name') or element_id}』已停用，请改绑")
        return element

    def get_step_labels(self) -> dict:
        """拉取步骤中文口径（US-METRICS-03）：{version, labels} 小表。"""
        url = f'{self.server}/api/v1/ui/client/step-labels/'
        resp = requests.get(url, headers=self.headers, timeout=10)
        resp.raise_for_status()
        return resp.json().get('data', {})

    def report_result(self, run_id: int, result: dict):
        """回传执行结果。"""
        url = f'{self.server}/api/v1/ui/client/runs/{run_id}/result/'
        resp = requests.post(url, json=result, headers=self.headers, timeout=10)
        resp.raise_for_status()

    def self_heal(self, element_id: int, method: str, value: str,
                  confidence: float = 0.0, run_id: int = None, tag_html: str = ''):
        """调用后端自愈回写接口。

        tag_html（#42）：自愈命中节点的 outerHTML 快照随行上报，后端同步刷新
        Element.tag_html（自愈相似度比对基准），防基准停留远古版本致置信度代际衰减。
        """
        url = f'{self.server}/api/v1/ui/client/elements/{element_id}/self-heal/'
        payload = {'method': method, 'value': value, 'confidence': confidence}
        if run_id:
            payload['run_id'] = run_id
        if tag_html:
            payload['tag_html'] = tag_html
        resp = requests.post(url, json=payload, headers=self.headers, timeout=10)
        resp.raise_for_status()
        return resp.json()

    def report_heal_candidates(self, run_id: int, element_id: int,
                               old_method: str, old_value: str,
                               candidates: list, screenshot_path: str = ''):
        """上报自愈失败候选留痕（US-REPAIR-03：报告详情页相似候选 + 一键改库依据）。

        无 run_id 时跳过（无法关联运行记录，留痕无意义）；返回后端响应 JSON。
        """
        if not run_id:
            logger.info('无 run_id，跳过自愈候选上报')
            return None
        url = f'{self.server}/api/v1/ui/client/heal-candidates/'
        payload = {
            'run_id': run_id,
            'element_id': element_id,
            'old_method': old_method,
            'old_value': old_value,
            'candidates': candidates,
            'screenshot_path': screenshot_path or '',
        }
        resp = requests.post(url, json=payload, headers=self.headers, timeout=10)
        resp.raise_for_status()
        return resp.json()

    def get_case_secrets(self, case_id: int) -> dict:
        """拉取用例敏感值（US-SECRET-01 BR-3：唯一允许 secrets 值出平台的通道）。"""
        url = f'{self.server}/api/v1/ui/client/cases/{case_id}/secrets/'
        resp = requests.get(url, headers=self.headers, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        return data.get('data', {}).get('secrets', {})

    def get_case_data_sheet(self, case_id: int) -> list:
        """拉取用例数据表（US-REUSE-02 数据驱动参数化：{{param.名}} 逐组渲染来源）。

        无数据表/404（旧版服务端无端点）→ []，调用方按空表走单跑路径。
        """
        url = f'{self.server}/api/v1/ui/client/cases/{case_id}/data-sheet/'
        resp = requests.get(url, headers=self.headers, timeout=10)
        if resp.status_code == 404:
            return []
        resp.raise_for_status()
        data = resp.json()
        return (data.get('data') or {}).get('data_sheet') or []

    def get_auth_storage_state(self, profile_id: int) -> dict:
        """拉取登录态 storage_state（US-AUTH-02 B8：红线内唯一例外出口，仅执行器可达）。"""
        url = f'{self.server}/api/v1/ui/client/auth-profiles/{profile_id}/storage-state/'
        resp = requests.get(url, headers=self.headers, timeout=10)
        resp.raise_for_status()
        return resp.json().get('data', {}).get('storage_state') or {}


# ========== 多 tab 支持（US-RECORD-01） ==========

# 当前活动页（switch_tab 更新；截图/失败捕获用——execute_platform_case 的 page 闭包
# 在用户脚本 switch_tab 重新赋值后仍指向旧页，须动态跟踪）
_CURRENT_PAGE = None


def switch_tab(page, tab_id: str, timeout_ms: int = 5000):
    """按 tab 序号切活动页（tab_1=会话第一个 page；BR-2/BR-8）。

    弹窗创建晚于 click 返回（headless 下实测有毫秒级滞后）——轮询等待目标 tab
    出现（evaluate 泵送，Playwright sync 事件只在 sync 调用中处理，B2 根因同族）；
    等待后仍无 → **按需新建**（录制时手动 Ctrl+T 开的 tab 在回放脚本里没有创建动作，
    新建空白 tab 后由后续 open 步骤导航到录制时的 URL，BR-4 回放闭环）。
    标识非法 → RuntimeError；目标 tab 被关/无内容 → 后续定位按既有失败链路报错（BR-3）。
    返回目标 Page 供脚本重新赋值（page = switch_tab(...)）。
    """
    global _CURRENT_PAGE
    try:
        idx = int(str(tab_id).split('_')[1]) - 1
    except (IndexError, ValueError):
        raise RuntimeError(f'非法 tab 标识: {tab_id!r}（期望形如 tab_2）')
    deadline = time.time() + timeout_ms / 1000
    while True:
        pages = page.context.pages
        if 0 <= idx < len(pages):
            target = pages[idx]
            target.bring_to_front()
            _CURRENT_PAGE = target
            logger.info(f'已切换 tab: {tab_id}')
            return target
        if time.time() >= deadline:
            # 手动开 tab 场景：动作未产生该页 → 新建补齐（序号连续，逐页补到位）
            logger.info(f'目标 tab {tab_id} 不存在，按手动开 tab 场景新建（当前 {len(pages)} 个）')
            page.context.new_page()
            continue
        # 弹窗创建滞后：Playwright sync 的浏览器事件只在 sync 调用中被泵送（B2 根因同族），
        # 纯 time.sleep 会把弹窗事件饿死——用廉价 evaluate 泵送 + 短睡眠
        try:
            page.evaluate('void 0')
        except Exception:
            pass
        time.sleep(0.1)


# ========== Playwright 工具函数 ==========

def _inject_storage_state(context, storage_state: dict):
    """登录态注入（US-AUTH-02 BR-1）：cookies→add_cookies；origins→按域
    add_init_script 写 localStorage（Playwright storage_state 标准注入形态）。
    仅注入不落盘不打印（BR-7 红线）。"""
    if not storage_state:
        return
    cookies = storage_state.get('cookies') or []
    if cookies:
        context.add_cookies(cookies)
    for origin_entry in (storage_state.get('origins') or []):
        origin = origin_entry.get('origin') or ''
        items = origin_entry.get('localStorage') or []
        if not origin or not items:
            continue
        # 每次导航时若 origin 命中则写入 localStorage（多 origin 逐条注册，
        # 域守卫在脚本内判定——add_init_script 是 context 级全页注册）
        pairs = json.dumps({it.get('name'): it.get('value') for it in items if it.get('name')},
                           ensure_ascii=False)
        context.add_init_script(
            "(() => {"
            f"  if (location.origin === {json.dumps(origin, ensure_ascii=False)}) {{"
            f"    const items = {pairs};"
            "    Object.entries(items).forEach(([k, v]) => {"
            "      try { localStorage.setItem(k, v); } catch (e) {}"
            "    });"
            "  }"
            "})();")


def _looks_like_login_page(page) -> bool:
    """登录页特征判定（US-AUTH-02 BR-4 默认启发式；issue #29 扩展+审核 P9 去死参）：
    URL 路径命中登录路由关键词（login/signin/sso/passport/auth），或 DOM 出现密码框。

    不再要求相对初始 URL 发生跳转——录制起始即 /login、SPA 原地渲染登录页
    两场景 URL 均不变，旧前置条件造成失效漏判盲区。特征命中只是「候选」，
    防误报（有效登录态直达登录页后被正常跳走）由调用点 _wait_login_redirect
    的稳定命中窗口负责（边界 4/D12）。URL 关键词只看路径段，避免域名含
    auth/sso 的站点（如 auth.x.com 首页）全程误命中。
    """
    try:
        current = (page.url or '')
    except Exception:
        return False
    if not current or current == 'about:blank':
        return False
    # 路径段精确匹配（审核 P3：子串会误伤 /author/admin、/sso-success 这类业务路径）；
    # 段去扩展名后等值比对（login.html → login 仍命中），域名永不参与
    segments = [seg.rsplit('.', 1)[0] for seg in urlsplit(current).path.lower().split('/') if seg]
    if any(seg in ('login', 'signin', 'sso', 'passport', 'auth') for seg in segments):
        return True
    try:
        return page.locator('input[type="password"]').count() > 0
    except Exception:
        return False


def _wait_login_redirect(page, initial_url: str, timeout_ms: int = 6000, interval_ms: int = 500,
                         stable_hits: int = 2) -> bool:
    """登录态失效的等待判定（US-AUTH-02）：SPA 路由守卫的客户端重定向常晚于
    goto(networkidle) 返回，单次瞬时检查会漏判（实测：注入失效登录态开录，
    检查时 URL 仍停留初始地址，稍后才跳 /login，auth_status 未翻转）。

    轮询直至「稳定命中」登录特征 → True：连续 stable_hits 次采样命中，
    或稳定窗口结束（超时）时仍命中；URL 离开初始地址且未命中特征（如 /portal）
    → 提前 False（重定向去了正常页面，登录态有效）；从未命中 → False
    （无法判定，D12 零扰动偏向正常）。

    防误报（issue #29）：有效登录态直达登录页、由站点自行跳走（或 SPA 短暂
    闪现登录表单）的场景只瞬时命中——连续命中要求把瞬时命中与稳定失效区分；
    尚未导航的瞬窗（URL 为空/about:blank）不计采样也不触发提前 False，豁免。
    """
    deadline = time.monotonic() + timeout_ms / 1000
    hits = 0
    while True:
        try:
            current = (page.url or '')
        except Exception:
            current = ''
        navigated = bool(current) and current != 'about:blank'
        if navigated and _looks_like_login_page(page):
            hits += 1
            if hits >= stable_hits:
                return True
        else:
            hits = 0
            if navigated and current.rstrip('/') != initial_url.rstrip('/'):
                return False
        if time.monotonic() >= deadline:
            # 稳定窗口结束仍命中（特征持续存在但采样次数未凑满）→ 判失效
            return hits > 0
        try:
            page.wait_for_timeout(interval_ms)
        except Exception:
            return False


# webdriver 指纹单行覆盖（US-RECORD-04 BR-7）：录制（recorder.js 首行）/执行（create_page）
# /debug（debug_service worker）三通道同口径——只覆盖 navigator.webdriver，不扩展深层对抗
WEBDRIVER_STEALTH_SCRIPT = "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"


def create_page(browser: Browser, ignore_https_errors: bool = False,
                storage_state: dict = None, viewport: dict = None) -> Page:
    """创建新页面（含默认视口设置）。

    ignore_https_errors：US-ENV-01 HTTPS 证书放行（自签证书环境；默认关=公网行为不变）。
    US-RECORD-04 BR-7：webdriver 指纹单行覆盖（无条件注入，仅 navigator.webdriver 属性）。
    拖拽会话落定标记（issue #16 延伸）：full_page 截图会掐死未派发的 dragend、
    陈旧拖拽会话抑制后续 dragstart——dragstart/dragend 标记供 drag_element 等待落定；
    __pwDragCount 计数供 drag_element 校验 dragstart 是否真正发起（防静默假成功）。
    storage_state（US-AUTH-02 BR-1）：登录态注入（cookies+localStorage；可选，None=现状）。
    viewport（US-ENV-02）：回放视口（录制时配置随任务下发；None=默认 1920x1080 现状不变）。
    """
    context = browser.new_context(viewport=viewport or {'width': 1920, 'height': 1080},
                                  ignore_https_errors=ignore_https_errors)
    context.add_init_script(
        WEBDRIVER_STEALTH_SCRIPT
        + "window.__pwDragSettled = true;"
        "window.__pwDragCount = 0;"
        "document.addEventListener('dragstart', function(){ window.__pwDragSettled = false; window.__pwDragCount++; }, true);"
        "document.addEventListener('dragend', function(){ window.__pwDragSettled = true; }, true);")
    if storage_state:
        _inject_storage_state(context, storage_state)
    return context.new_page()


def tool_get_object(client: PlatformClient, element_id: int) -> dict:
    """兼容旧版 tool_get_object 签名：从平台拉取元素信息。"""
    if not client:
        raise RuntimeError('PlatformClient 未初始化，请检查 --server 和 --token')
    return client.get_element(element_id)


# 平台定位方式 → Playwright locator 的映射

# 动作级步骤记录（A5）：仅 .py 脚本分支启用（xlsx 关键字引擎自带步骤记录，避免重复）
_ACTIVE_REPORTER = None
# 动作级截图钩子（--screenshot-mode all 时由 execute_platform_case 注入）
_ACTIVE_SHOTTER = None
# 当前 run_id（平台执行时设置，供截图助手定位 run 目录）
_ACTIVE_RUN_ID = None

# ========== 敏感值渲染与打码（US-SECRET-01） ==========

# 占位符形态（与服务端 apps/ui_auto/services/secrets.py 同契约）
_SECRET_PLACEHOLDER_RE = re.compile(r'\{\{SECRET:(?P<key>[^{}]+)\}\}')
# 当前执行已渲染的真实敏感值集合（纯内存态；报告/日志打码用，永不落盘）
_SECRET_VALUES = set()


def _render_secrets(script_text: str, secrets: dict) -> str:
    """脚本文本内存态渲染：{{SECRET:键名}} → 真实值（BR-3 执行器侧渲染）。

    渲染仅在内存，脚本文件/磁盘始终为占位符形态。渲染后仍残留占位符 →
    敏感值缺失（AC-3）：不静默空值执行，抛 RuntimeError 按用例失败收口。
    渲染成功的真实值登记进 _SECRET_VALUES（报告/日志打码锚点）。
    """
    global _SECRET_VALUES
    _SECRET_VALUES = {v for v in (secrets or {}).values() if v}
    rendered = script_text
    for key, value in (secrets or {}).items():
        rendered = rendered.replace('{{SECRET:%s}}' % key, value or '')
    missing = sorted(set(_SECRET_PLACEHOLDER_RE.findall(rendered)))
    if missing:
        raise RuntimeError(f'敏感值缺失：{missing}（用例未配置对应 secrets，请在保存时填写真实值）')
    return rendered


def _mask_sensitive(text) -> str:
    """报告/日志打码：真实敏感值出现处替换为 ***（BR-6 不明文进报告/日志）。"""
    out = str(text)
    for value in _SECRET_VALUES:
        if value:
            out = out.replace(value, '***')
    return out


# ========== 数据驱动参数化（US-REUSE-02） ==========

# 参数占位符形态：{{param.名}}（数据表参数列，执行前内存渲染；与 {{var.名}}/{{SECRET:键}} 互不冲突）
_PARAM_PLACEHOLDER_RE = re.compile(r'\{\{param\.(?P<name>[^{}]+)\}\}')


# ========== 变量渲染原语族（#105 链变量/unique_id，#114 env/rand/复合日期） ==========

def rand_suffix(length: int = 4) -> str:
    """随机后缀原语（#114）：小写十六进制串，默认 4 位（{{rand.suffix}} 用）。"""
    import uuid
    return uuid.uuid4().hex[:max(1, int(length or 4))]


def unique_id(prefix: str = 'user') -> str:
    """唯一值原语（#105）：<前缀>_<YYYYmmddHHMMSS>_<rand4>，执行时刻生成。"""
    safe = re.sub(r'[^0-9A-Za-z_\-\u4e00-\u9fff]', '_', str(prefix or 'id')) or 'id'
    return f'{safe}_{datetime.now().strftime("%Y%m%d%H%M%S")}_{rand_suffix(4)}'


def rel_date(days: int = 0, fmt: str = '%Y-%m-%d', months: int = 0, years: int = 0,
             month_first: bool = False) -> str:
    """相对日期（US-REUSE-02 + #114）：执行日 ± 月/年偏移（可叠加 days），按 fmt 格式化。

    位置参数保持旧签名兼容（rel_date(3) / rel_date(-1, '%Y/%m/%d')）；月偏移自动钳制
    月末（1/31 + 1 月 → 2/28 或 2/29），month_first=True 时先取偏移后月份的首日再加 days
    （「下月1号」= rel_date(months=1, month_first=True)）。
    """
    from calendar import monthrange
    base = datetime.today()
    total_months = (base.year * 12 + base.month - 1
                    + int(months or 0) + int(years or 0) * 12)
    year, month_index = divmod(total_months, 12)
    month = month_index + 1
    day = 1 if month_first else min(base.day, monthrange(year, month)[1])
    return (datetime(year, month, day) + timedelta(days=int(days or 0))).strftime(fmt)


def _render_params(script_text: str, group: dict):
    """脚本参数占位符内存渲染（US-REUSE-02）：{{param.名}} → 数据表当前组列值。

    渲染仅在内存，脚本文件/磁盘始终为占位符形态（与 _render_secrets 同红线）。
    返回 (rendered, missing)：组缺列的占位符保留原样并列入 missing（调用方按
    「参数缺失」失败收口，不启动该组）；值统一 str() 化（数据表 JSON 可为数值）。
    """
    rendered, missing, _ = render_variables(script_text, group)
    return rendered, missing


_CHAIN_PLACEHOLDER_RE = re.compile(r'\{\{chain\.(?P<name>[^{}]+)\}\}')
_ENV_PLACEHOLDER_RE = re.compile(r'\{\{env\.(?P<name>[^{}]+)\}\}')
_RAND_PLACEHOLDER_RE = re.compile(r'\{\{rand\.(?P<name>[^{}]+)\}\}')


def _is_empty_chain_value(value) -> bool:
    """链级变量空值判定（2026-10-24 拍板）：None/空串/纯空白视为空。

    空值不生成 key、不覆盖前序同名值（防前置中途变量误抹）。
    """
    return value is None or (isinstance(value, str) and not value.strip())


def render_variables(text, group=None, chain_vars=None, chain_generate=False, env_vars=None):
    """三域变量渲染单入口（#105/#114）：param / chain / env + rand 原语。

    - {{param.x}}：当前数据行列值；缺列保留占位并进 missing（组级失败收口）；
    - {{chain.x}}：链级变量；已存在直接复用；chain_generate=True（前置用例）时首引用
      生成 unique_id 写入 chain_vars；否则记入 missing_chain（调用方显式报「链变量缺失」）；
    - {{env.x}}：任务下发 env_vars 优先、进程环境兜底；缺失直接 RuntimeError（不静默空串）；
    - {{rand.suffix}}：每次出现生成新的随机后缀。
    返回 (rendered, missing_params, missing_chain)；chain_vars 由调用方持有并原地更新。
    """
    group = group if isinstance(group, dict) else {}
    chain_vars = chain_vars if isinstance(chain_vars, dict) else {}
    env_vars = env_vars if isinstance(env_vars, dict) else {}
    rendered = str(text or '')
    missing = sorted(set(_PARAM_PLACEHOLDER_RE.findall(rendered)) - set(group.keys()))
    for name, value in group.items():
        rendered = rendered.replace('{{param.%s}}' % name, str(value))

    missing_chain = []
    for name in sorted(set(_CHAIN_PLACEHOLDER_RE.findall(rendered))):
        if name not in chain_vars:
            if chain_generate:
                chain_vars[name] = unique_id(prefix=name)
            else:
                missing_chain.append(name)
                continue
        rendered = rendered.replace('{{chain.%s}}' % name, str(chain_vars[name]))

    for name in sorted(set(_ENV_PLACEHOLDER_RE.findall(rendered))):
        if name in env_vars:
            value = env_vars[name]
        elif name in os.environ:
            value = os.environ[name]
        else:
            raise RuntimeError(f'环境变量缺失: {name}（请在任务下发 env_vars 或进程环境中提供）')
        rendered = rendered.replace('{{env.%s}}' % name, str(value))

    if '{{rand.' in rendered:
        rendered = _RAND_PLACEHOLDER_RE.sub(lambda m: rand_suffix(4), rendered)
    return rendered, missing, missing_chain


def _set_active_reporter(reporter):
    global _ACTIVE_REPORTER
    _ACTIVE_REPORTER = reporter


def _set_active_shotter(shotter):
    global _ACTIVE_SHOTTER
    _ACTIVE_SHOTTER = shotter


def _set_active_run_id(run_id):
    global _ACTIVE_RUN_ID
    _ACTIVE_RUN_ID = run_id


def capture_and_register_screenshot(page, name: str = '手动截图'):
    """用户脚本公开截图助手：截图并注册进当前报告（A5 补充）。

    - 平台执行中：落盘到本次 run 的 screenshots/ + 内嵌进报告「截图记录」区
    - 独立直跑（无活动报告器）：落盘到 client_runtime/reports/screenshots/ 并返回路径
    返回截图路径 Path 或 None；任何失败不阻断主流程。
    """
    try:
        reporter = _ACTIVE_REPORTER
        if reporter is not None:
            report_dir = reporter.report_dir
            run_id = _ACTIVE_RUN_ID
        else:
            report_dir = DEFAULT_REPORT_DIR
            run_id = None
        shot = capture_step_screenshot(page, report_dir, step_name=name, run_id=run_id)
        if not shot:
            return None
        if reporter is not None:
            reporter.add_screenshot(name, shot, inline=True)
            logger.info(f'手动截图已注册进报告: {shot}')
        else:
            logger.info(f'手动截图已保存（未注册进报告，非平台执行上下文）: {shot}')
        return shot
    except Exception as e:
        logger.warning(f'手动截图失败（不影响主流程）: {e}')
        return None


# ========== 加载遮罩识别清单（US-RECORD-02 BR-5） ==========

# EP v-loading/骨架屏 + AntD 同族形态的遮罩选择器（点击前置等待目标）
LOADING_MASK_SELECTOR = (
    '.el-loading-mask, .el-skeleton.is-animating, .ant-spin-spinning, .ant-skeleton-loading'
)


def wait_loading_masks(page, timeout_ms: int = 10000):
    """点击前置：等 EP/AntD loading 遮罩消失（US-RECORD-02 并入项②）。

    无遮罩（locator 不命中）时 wait_for(state='hidden') 立即返回，零开销；
    遮罩超时未消失按点击超时失败处理（边界 6，不无限等待）。
    """
    try:
        page.locator(LOADING_MASK_SELECTOR).first.wait_for(state='hidden', timeout=timeout_ms)
    except Exception as e:
        raise RuntimeError(f'loading 遮罩等待超时（>{timeout_ms}ms 未消失）: {e}')


def fill_or_select(locator, value, timeout_ms=None):
    """#109 存量兼容：input/fill 遇到原生 select 时自动转选择（label→value 双轨）。

    旧用例把原生 select 录成 input（值可能是 option value）；直接 fill() 必抛错。
    """
    try:
        tag = str(locator.evaluate('(el) => el.tagName') or '').strip().upper()
    except Exception:
        tag = ''
    if tag == 'SELECT':
        select_option_smart(locator, value, None)
        return
    kwargs = {'timeout': timeout_ms} if timeout_ms else {}
    locator.fill(value, **kwargs)


# #109：label 探测窗口——label 未命中时尽快回落 value，避免吃满 Playwright 默认 30s
SELECT_LABEL_PROBE_TIMEOUT_MS = 2000


def select_option_smart(locator, label, option_value=None):
    """#109：原生 select 选择——label 优先、value 兜底；label 重名时用 value 消歧。

    label 唯一（或没有 value 可消解）→ 按 label 选（2s 探测窗口）；label 重名且带
    value → 按 value 选；label 未命中 → 按 value（或存量 input 的原值）选。
    存量 input 步骤（无 option_value）同样走本函数：label 失配后以 value=原值兜底。
    """
    label = '' if label is None else str(label)
    if label:
        duplicate = False
        try:
            duplicate = bool(locator.evaluate(
                "(el, text) => Array.from(el.options || [])"
                ".filter((o) => ((o.label || o.text || '').trim() === text)).length > 1",
                label))
        except Exception:
            duplicate = False
        if not (duplicate and option_value not in (None, '')):
            try:
                locator.select_option(label=label, timeout=SELECT_LABEL_PROBE_TIMEOUT_MS)
                return
            except Exception:
                pass
    if option_value is not None and str(option_value) != '':
        locator.select_option(value=str(option_value))
        return
    if label:
        # 存量 input 录的 select：input_value 是 option value，label 失配后按 value 兜底
        locator.select_option(value=label)
        return
    raise ValueError('select_option 缺少选项标签或值')


class _LoggingLocator:
    """find_element 的动作级步骤记录代理（A5 报告步骤表填充）。

    拦截常用动作方法（click/fill 等），调用时把 动作/定位/结果 记录到当前活动
    报告生成器（成功与异常都记，异常记后重抛）；其余属性原样透传。
    shotter 非 None 时（--screenshot-mode all）动作成功后截图挂到步骤行。
    直接用 page.locator() 的用户脚本不经过本代理（属已知边界）。
    US-RECORD-02：click/contextmenu 执行前统一等 loading 遮罩消失（BR-5 单点）。
    US-REPAIR-01：内层为 _FallbackLocator 且备用链命中时，成功行追加「fallback 生效」标注。
    """
    _LOGGED_ACTIONS = ('click', 'fill', 'hover', 'dblclick', 'press',
                       'check', 'uncheck', 'select_option', 'contextmenu')

    def __init__(self, locator, label: str, reporter, shotter=None, element_name: str = ''):
        self._locator = locator
        self._label = label
        self._reporter = reporter
        self._shotter = shotter
        self._element_name = element_name or ''

    def _is_submit_control(self):
        """表单提交控件判定（issue #20 扩展）：button/input type=submit 且在 form 内。
        判定失败（元素不在等）按非提交处理——点击自身的报错链不受影响。"""
        try:
            return bool(self._locator.evaluate(
                "el => (el.tagName === 'BUTTON' || el.tagName === 'INPUT') "
                "&& (el.type || 'submit') === 'submit' && !!el.closest('form')"))
        except Exception:
            return False

    def _submit_click(self, *args, **kwargs):
        """提交类点击落定（issue #20 扩展，试跑 #228 实证）：click 返回 ≠ 提交完成
        （SPA 异步校验后才发请求），紧随的 goto 会掐死登录 POST。与 press_key Enter
        同口径：点击前开始监听、只认真实提交（POST/document，排除 CSRF 等 GET 预请求
        抢跑），等到响应 + 微任务缓冲再放行；3s 无提交（校验拦截等）超时放行。"""
        pg = self._locator.page
        clicked = False
        try:
            with pg.expect_response(
                    lambda r: r.request.method == 'POST' or r.request.resource_type == 'document',
                    timeout=3000):
                self._locator.click(*args, **kwargs)
                clicked = True
        except Exception:
            if not clicked:
                raise  # 点击自身失败（元素不在/不可点等）：穿透走失败报告
        try:
            pg.evaluate('void 0')
        except Exception:
            pass
        pg.wait_for_timeout(150)  # token 存储/router.push 在 .then 微任务里
        return None

    def __getattr__(self, name):
        if name in self._LOGGED_ACTIONS:
            def wrapped(*args, **kwargs):
                if name in ('click', 'contextmenu'):
                    wait_loading_masks(self._locator.page)  # BR-5：点击前遮罩前置
                picked_value = ''
                if name == 'select_option':
                    # #109：select_option 用 label=/value= 关键字调用，args 常为空；
                    # 报告句式需要「选择『值』」——从 kwargs 取实际选中项
                    raw = args[0] if args else kwargs.get('label', kwargs.get('value', ''))
                    picked_value = '' if raw is None else str(raw)
                try:
                    if (name == 'click' and kwargs.get('button') != 'right'
                            and self._is_submit_control()):
                        result = self._submit_click(*args, **kwargs)
                    else:
                        result = getattr(self._locator, name)(*args, **kwargs)
                except Exception as e:
                    if not _FAULT_ACTIVE:  # US-FAULT-01：容错包装内由 run_fault_step 统一记行
                        fail_kwargs = {'element_name': self._element_name}
                        if picked_value:
                            fail_kwargs['value'] = picked_value
                        self._reporter.add_step(name, self._label, _mask_sensitive(f'失败: {e}'),
                                                **fail_kwargs)
                    raise
                detail = f'「{args[0]}」' if (name in ('fill', 'press') and args) else ''
                if picked_value:
                    detail = f'「{picked_value}」'
                # US-REPAIR-01：内层备用定位链命中时成功行追加标注（未命中/无内层不追加）
                # US-REPAIR-04：标注带候选 value（服务端按 method=value 精确键聚合统计）；
                # value 超 80 字符截断追加 …（服务端跳过带 … 的截断键，防截断串错配）
                fallback = (self._locator.last_fallback
                            if isinstance(self._locator, _FallbackLocator) else None)
                if fallback:
                    fb_value = str(fallback.get('value') or '')
                    if len(fb_value) > 80:
                        fb_value = fb_value[:80] + '…'
                    detail += f'（fallback 生效：候选#{fallback["index"]} {fallback["method"]}={fb_value}）'
                if not _FAULT_ACTIVE:  # US-FAULT-01：容错包装内由 run_fault_step 统一记行
                    shot = self._shotter(self._label) if self._shotter else None
                    ok_kwargs = {'screenshot': shot, 'element_name': self._element_name}
                    if picked_value:
                        ok_kwargs['value'] = picked_value
                    self._reporter.add_step(name, self._label, _mask_sensitive(f'成功{detail}'),
                                            **ok_kwargs)
                return result
            return wrapped
        return getattr(self._locator, name)


class _FallbackLocator:
    """find_element 的备用定位链代理（US-REPAIR-01）：主定位动作失败按序兜底候选定位。

    候选形态 [{'method', 'value', 'elem_index'?}]，不自带 frame_chain——构造时并入
    父 elem 的 frame_chain 后过 _locate_raw（与主定位同 frame 上下文）。动作白名单同
    _LoggingLocator._LOGGED_ACTIONS；候选动作统一 timeout=5000（ms）。候选先经
    first.wait_for(attached, 1s) 探活（异步渲染留挂载窗口，超时转下一候选），
    再按 count 消解：==1 → 用 first 重试；>1 且候选带 elem_index 且 count>elem_index →
    nth(elem_index) 消解重试；零命中/歧义跳过该候选（安全底线，不错误操作）。
    候选命中记 self.last_fallback={'index': 序号(1基), 'method': ..., 'value': ...}（每次动作开头
    重置），供外层 _LoggingLocator 成功行追加标注（US-REPAIR-04 起标注带 value，服务端
    按 method=value 键聚合历史成功率）；全部失败抛主定位原异常（自愈链
    healed_* 照常接管，双层纵深）。非白名单属性透传主 locator；.page 暴露供外层
    遮罩等待/提交判定。
    """
    _FALLBACK_ACTIONS = _LoggingLocator._LOGGED_ACTIONS
    _CANDIDATE_TIMEOUT = 5000  # 候选动作超时（ms）
    _PROBE_TIMEOUT = 1000  # 候选探活超时（ms）：异步渲染挂载窗口

    def __init__(self, page, primary_locator, candidates, frame_chain=None):
        self.page = page
        self._primary = primary_locator
        self._candidates = list(candidates or [])
        self._frame_chain = list(frame_chain or [])
        self.last_fallback = None

    def _resolve_candidate(self, cand):
        """候选 dict → 消解后的可用 locator；探活超时/零命中/歧义返回 None（跳过该候选）。

        探活用 first.wait_for(state='attached', 1s) 而非瞬时 count()：异步渲染下
        候选元素可能有毫秒级挂载延迟，瞬时快照会误丢有效候选；超时/异常转下一候选。
        挂载后再取 count 做歧义守卫（多命中无 elem_index 不动，安全底线不变）。
        """
        probe, _, _ = _locate_raw(self.page, {**cand, 'frame_chain': self._frame_chain})
        try:
            probe.first.wait_for(state='attached', timeout=self._PROBE_TIMEOUT)
        except Exception:
            return None
        count = probe.count()
        if count == 1:
            return probe.first
        index = cand.get('elem_index')
        if count > 1 and index is not None and count > int(index):
            return probe.nth(int(index))
        return None

    def __getattr__(self, name):
        if name in self._FALLBACK_ACTIONS:
            def wrapped(*args, **kwargs):
                self.last_fallback = None  # 每次动作开头重置命中记录
                try:
                    return getattr(self._primary, name)(*args, **kwargs)
                except Exception as primary_err:
                    for seq, cand in enumerate(self._candidates, 1):
                        try:
                            loc = self._resolve_candidate(cand)
                            if loc is None:
                                continue
                            cand_kwargs = {**kwargs, 'timeout': self._CANDIDATE_TIMEOUT}
                            result = getattr(loc, name)(*args, **cand_kwargs)
                        except Exception:
                            continue
                        self.last_fallback = {'index': seq, 'method': cand.get('method'),
                                              'value': cand.get('value')}
                        return result
                    raise primary_err
            return wrapped
        return getattr(self._primary, name)


# SVG 族标签清单（issue #31）：XPath 带谓语形式的命名空间转换只对该族生效——
# HTML 标签谓语形式（//div[@class='a']）保持「复杂式不动」的既有口径
_SVG_TAGS = frozenset({
    'svg', 'g', 'path', 'rect', 'circle', 'ellipse', 'line', 'polyline', 'polygon',
    'text', 'tspan', 'use', 'defs', 'symbol', 'marker', 'image', 'foreignobject',
    'clippath', 'mask', 'pattern',
})


def _locate_raw(page: Page, elem: dict):
    """定位符字典 → (未取 nth 的原始 Locator, 规范化 method, 改写后 value)。

    US-VERIFY-02（BR-4/BR-5）：体检求"应用 elem_index 前的原始命中数"用本函数；
    find_element 在其上取 nth + 动作记录包装。两路径同一映射，体检过=回放能定位到。
    返回的 value 是方法映射中实际使用的（可能经 xpath 命名空间预处理改写）——
    供报告 label 与原行为逐字节一致。
    """
    method = (elem.get('method') or '').strip().lower()
    value = elem.get('value') or ''

    # frame 链进入（US-SELECTOR-03 BR-4）：自顶向下逐层 frame_locator；
    # FrameLocator 与 Page 的 locator/get_by_role/get_by_text API 同构，后续映射零差异
    base = page
    for frame_sel in (elem.get('frame_chain') or []):
        base = base.frame_locator(frame_sel)

    if method == 'xpath':
        # SVG 命名空间兼容（issue #16 致命层 1）：裸标签名 xpath（//rect[1]）匹配不到
        # SVG 子树元素（SVG 元素在 svg 命名空间下，XPath 1.0 裸标签只匹配无命名空间节点），
        # 转 local-name() 等价形式；仅纯标签形式转换，带谓语/轴的复杂表达式原样不动
        bare = re.fullmatch(r'//([a-zA-Z][a-zA-Z0-9]*)(\[\d+\])?', value)
        if bare:
            value = f'//*[local-name()="{bare.group(1)}"]{bare.group(2) or ""}'
        else:
            # 文档级序号括号形式（issue #21：getXPath 序号兜底产出 (//tag)[N]）同步转换
            bare_paren = re.fullmatch(r'\(//([a-zA-Z][a-zA-Z0-9]*)\)(\[\d+\])', value)
            if bare_paren:
                value = f'(//*[local-name()="{bare_paren.group(1)}"]){bare_paren.group(2)}'
            else:
                # issue #31：SVG 族标签的带谓语形式同步转换（//svg[contains(.,'x')] 等此前
                # 静默漏转，回放恒 0 命中）。只转 SVG 族标签——HTML 标签谓语形式保持原样
                # （既有「复杂式不动」口径）；谓语含 ] 的嵌套复杂表达式不转换（原样兜底）
                pred_paren = re.fullmatch(
                    r'\(//([a-zA-Z][a-zA-Z0-9]*)\[([^\]]+)\]\)(\[\d+\])', value)
                if pred_paren and pred_paren.group(1) in _SVG_TAGS:
                    value = (f'(//*[local-name()="{pred_paren.group(1)}"]'
                             f'[{pred_paren.group(2)}]){pred_paren.group(3)}')
                else:
                    pred = re.fullmatch(r'//([a-zA-Z][a-zA-Z0-9]*)\[([^\]]+)\]', value)
                    if pred and pred.group(1) in _SVG_TAGS:
                        value = f'//*[local-name()="{pred.group(1)}"][{pred.group(2)}]'
        locator = base.locator(f'xpath={value}')
    elif method == 'css selector':
        locator = base.locator(value)
    elif method == 'id':
        locator = base.locator(f'#{value}')
    elif method == 'tag name':
        locator = base.locator(value)
    elif method == 'class name':
        locator = base.locator(f'.{value}')
    elif method == 'link text':
        locator = base.get_by_text(value, exact=True)
    elif method == 'partial link text':
        locator = base.get_by_text(value, exact=False)
    elif method == 'text':
        # 文本定位（US-SELECTOR-01）：有 container 时限定在最小稳定父容器内搜索，elem_index 为容器内序号
        container = (elem.get('container') or '').strip()
        scope = base.locator(container) if container else base
        locator = scope.get_by_text(value, exact=True)
    elif method == 'placeholder':
        locator = base.get_by_placeholder(value, exact=True)
    elif method == 'label':
        locator = base.get_by_label(value, exact=True)
    elif method == 'name':
        locator = base.locator(f'[name={json.dumps(value, ensure_ascii=False)}]')
    elif method == 'role':
        # role 定位（US-SELECTOR-02）：复合值 '角色:名称'，按首个冒号切分（名称可含冒号）；
        # exact=True：录制时取的是完整可访问名，防 '保存' 误命中 '保存草稿'
        role_name, _, acc_name = value.partition(':')
        locator = base.get_by_role(role_name.strip(), name=acc_name.strip(), exact=True)
    else:
        raise ValueError(f'不支持的定位方式: {method!r}')
    return locator, method, value


def find_element(page: Page, elem: dict):
    """把平台元素库的定位符字典映射为 Playwright Locator（补上兼容层断点）。

    elem 结构：{'method': 'xpath', 'value': '//button', 'elem_index': 0}
    旧 Selenium 版 tool_get_object 返回可直接操作的元素；新链路为：
    tool_get_object 拿定位符 → find_element 定位 → 返回 Locator 供 click/fill 等操作。
    US-SELECTOR-03：elem 带 frame_chain 时逐层 frame_locator 进入后再定位（空链行为不变）。
    US-REPAIR-01：elem 带 locators 候选定位时（与主定位 method+value 去重后非空）包
    _FallbackLocator 备用链兜底；reporter 激活时外层再套 _LoggingLocator（成功行可带
    「fallback 生效」标注）；无候选时行为与此前逐字节一致。
    US-REPAIR-04：候选按 weight（历史成功率权重，缺省 1.0）降序稳定排序后进备用链。
    """
    index = int(elem.get('elem_index') or 0)
    locator, label_method, label_value = _locate_raw(page, elem)

    # 恒取 nth：index=0 即第一个（此前 index=0 不做 nth，多命中时 click 触发 strict mode violation）
    loc = locator.nth(index)

    # US-REPAIR-01 备用定位链：过滤缺 method/value 及与主定位重复的候选
    candidates = [c for c in (elem.get('locators') or [])
                  if c.get('method') and c.get('value')
                  and (c.get('method'), c.get('value')) != (label_method, label_value)]
    # US-REPAIR-04：按历史成功率权重降序（sorted 稳定，并列保持原序；旧响应无 weight
    # 字段 → 全 1.0，顺序不变零回归）
    candidates = sorted(candidates, key=lambda c: c.get('weight', 1.0), reverse=True)
    if candidates:
        loc = _FallbackLocator(page, loc, candidates, frame_chain=elem.get('frame_chain'))
    if _ACTIVE_REPORTER is not None:
        return _LoggingLocator(loc, label=f'{label_method}={label_value}',
                               reporter=_ACTIVE_REPORTER, shotter=_ACTIVE_SHOTTER,
                               element_name=str(elem.get('name') or ''))
    return loc


# ========== 自愈集成 ==========

def run_keyword_case(page, xlsx_path, platform_client=None, *, reporter=None,
                     report_dir=None, run_id=None, screenshot_mode='failure',
                     injected_vars=None) -> dict:
    """执行关键字驱动用例（.xlsx），返回汇总结果。

    截图上下文（A5）：reporter 仅为兼容签名保留；实际用 report_dir/run_id/
    screenshot_mode（failure=仅失败截图 / all=每步截图 / off=关）。
    injected_vars（#40）：编排链注入的前置变量，步骤 target/value 的 {{var.名}} 占位按值渲染。"""
    try:
        from public.make_scripts import KeywordDriver  # 包模式
    except ImportError:
        from make_scripts import KeywordDriver  # 脚本直跑模式
    driver = KeywordDriver(page, platform_client, report_dir=report_dir, run_id=run_id,
                           screenshot_mode=screenshot_mode, vars=injected_vars)
    summary = driver.run(xlsx_path)
    # #116：首张失败行截图文件名（失败行必截；无截图失败行跳过继续找，仍无则空串）
    fail_screenshot = ''
    for row in summary.get('results') or []:
        if row.get('success', True):
            continue
        shot = row.get('screenshot')
        if shot:
            fail_screenshot = Path(shot).name
            break
    summary['fail_screenshot'] = fail_screenshot
    return summary


def _writeback_conflict(payload) -> str:
    """自愈回写结果 → 冲突文案（空串=回写成功或结果形状不支持判定）。

    本地 client 直接返回 ``{'updated': bool, 'conflict': str}``；HTTP 通道返回
    api_response 信封（同形字段在 ``data`` 里）。只认明确的 ``updated is False``，
    其余形状（旧服务端 message/data 为空、Mock）一律不当冲突。
    """
    if not isinstance(payload, dict):
        return ''
    body = payload.get('data') if isinstance(payload.get('data'), dict) else payload
    if body.get('updated') is not False:
        return ''
    return str(body.get('conflict') or body.get('message') or '自愈回写未生效')


def execute_case_with_healing(page, case_id, platform_client, element_id,
                              original_method, original_value, run_id=None,
                              html_generator=None, report_dir=None,
                              action='click', input_text=None, elem_index=0,
                              frame_chain=None, locators=None, option_value=None,
                              element_name=''):
    """执行元素操作，捕获定位异常并触发自愈。

    流程：原定位操作 → 失败则自愈 → 按新定位重试（同一动作）→ 重试成功才回写平台。
    run_id 透传到审计日志（ElementChangeLog.run_id），关联本次执行。
    html_generator + report_dir（1.10.1 可选追加）：自愈也失败时自动截图并注册到报告。
    自愈失败且候选非空时上报留痕（US-REPAIR-03：报告详情页相似候选 + 一键改库；
    异常静默不阻断，client 为 None 或无 run_id 时跳过）。
    action：'click'（默认）| 'fill'（fill 用 input_text；BUG-028 泛化，供生成脚本/关键字引擎复用）
    | 'select_option'（#109：input_text=选项 label，option_value=option value 兜底）。
    elem_index：同定位多命中取第 N 个（BUG-029 起透传，此前被忽略）。
    element_name：元素名（US-ELEM-04 审查修复：find_element 的报告人话描述来源，
    此前 _build 重建字典漏传，报告步骤元素名恒为空、目标退化为技术定位值）。
    frame_chain：frame 内元素的 frame 链（US-SELECTOR-03；自愈回写仍只写内层 method/value）。
    locators：备用定位候选（US-REPAIR-01 双层纵深：主定位→候选 fallback→自愈；
    find_element 内 _FallbackLocator 耗尽候选后抛主异常，才进本函数自愈链）。
    定位器统一经 find_element 构建（BUG-029）：_ACTIVE_REPORTER 激活时动作级记录
    与逐步截图自动生效；未激活时行为等同裸 locator，无副作用。
    返回 {'success': bool, ...}；动作成功但自愈回写被拒（如唯一约束冲突）时额外带
    ``writeback = {'updated': False, 'conflict': 安全文案}``——回写冲突不静默、也不重放动作。
    """
    def _build(method, value, frame_chain_override=None):
        return find_element(page, {
            'method': method or 'css selector',
            'value': value or '',
            'elem_index': elem_index,
            'name': element_name or '',
            'frame_chain': (frame_chain if frame_chain_override is None
                            else frame_chain_override) or [],
            'locators': locators or [],
        })

    def _do(loc):
        if action == 'fill':
            # #109 存量兼容：旧用例把原生 select 录成 input（fill 必抛错）
            fill_or_select(loc, input_text or '')
        elif action in ('select_option', 'select'):
            # #109 红线：healed 通路必须与 Agent/_perform_action 同口径，
            # 否则重试落 else 分支 click() 对 select 是静默语义错误（打开下拉但没选）
            select_option_smart(loc, input_text, option_value)
        elif action == 'contextmenu':
            loc.click(button='right')
        elif action == 'dblclick':
            loc.dblclick()
        elif action == 'hover':
            # #110：独立悬停步骤（tooltip/悬浮菜单；点击前置 hover 仍走 hover_chain）
            loc.hover()
        else:
            loc.click()

    try:
        _do(_build(original_method, original_value))
        return {'success': True}
    except Exception as e:
        logger.warning(f'元素 {element_id} 定位失败: {e}')

    # 触发自愈
    # US-REPAIR-04：tag_html 与 locator_stats 取自同一次 get_element 返回（不新增请求）；
    # locator_stats 提取 {method|value: weight} 透传 heal_element 按权重重排候选，
    # 取不到/异常 → None（heal_element 内缺省 1.0，零回归）
    elem_data = platform_client.get_element(element_id)
    heal_weights = None
    try:
        heal_weights = {
            key: (stat or {}).get('weight', 1.0)
            for key, stat in (elem_data.get('locator_stats') or {}).items()
        } or None
    except Exception:  # noqa: BLE001 统计结构异常不阻断自愈（按无权重走旧路径）
        heal_weights = None
    result = heal_element(
        page=page,
        element_id=element_id,
        platform_client=platform_client,
        original_method=original_method,
        original_value=original_value,
        original_tag_html=elem_data.get('tag_html', ''),
        weights=heal_weights,
    )

    if not result.get('healed'):
        # 1.10.1：自愈也失败 → 自动截图注册到报告（可选能力，不阻断既有返回）
        shot_path = None
        if html_generator is not None and report_dir is not None and page is not None:
            try:
                shot_path = capture_failure_screenshot(
                    page, report_dir, step_name=f'element_{element_id}', run_id=run_id)
                if shot_path:
                    html_generator.add_screenshot(
                        f'元素 {element_id} 操作失败', shot_path, inline=True)
            except Exception as shot_err:
                logger.warning(f'注册失败截图失败: {shot_err}')
        # US-REPAIR-03：有候选才上报留痕（报告页人工改库依据）；无 client/无 run_id 跳过；
        # 上报异常静默不阻断主流程
        if platform_client is not None and run_id and result.get('candidates'):
            # 生成脚本 healed_* 通路不带 html_generator/report_dir——按 run_id 推导默认
            # run 截图目录兜底补截（BR-2：失败现场截图必随留痕在案）
            if not shot_path and page is not None:
                try:
                    default_report_dir = DEFAULT_REPORT_DIR
                    shot_path = capture_failure_screenshot(
                        page, default_report_dir, step_name=f'element_{element_id}', run_id=run_id)
                except Exception as shot_err:
                    logger.warning(f'留痕兜底截图失败（不影响上报）: {shot_err}')
            try:
                platform_client.report_heal_candidates(
                    run_id=run_id,
                    element_id=element_id,
                    old_method=original_method,
                    old_value=original_value,
                    candidates=result['candidates'],
                    screenshot_path=str(shot_path) if shot_path else '',
                )
            except Exception as report_err:
                logger.warning(f'自愈候选上报失败（不影响主流程）: {report_err}')
        return {'success': False, 'error': result.get('message', '自愈失败')}

    # 先按新定位重试，成功后才回写：重试失败时保留原定位，避免把未经验证的
    # 候选（如未打开抽屉里的隐藏关闭按钮）写死进库、污染后续所有用例
    new_locator = _build(result['new_method'], result['new_value'],
                         result.get('frame_chain', frame_chain))
    try:
        _do(new_locator)
    except Exception as e:
        logger.warning(f'元素 {element_id} 自愈后重试失败: {e}')
        return {'success': False, 'error': f'自愈后重试失败: {e}'}

    # 重试成功：回写新定位（带 run_id 落审计；#42 命中节点 outerHTML 随行刷新基准快照）
    # 动作已执行成功，回写失败只记日志——否则用例重试会重复非幂等动作
    writeback = {}
    writeback_error = ''
    try:
        writeback = platform_client.self_heal(
            element_id=element_id,
            method=result['new_method'],
            value=result['new_value'],
            confidence=result['confidence'],
            run_id=run_id,
            tag_html=result.get('candidate_html') or '',
        ) or {}
    except Exception as e:
        logger.warning(f'元素 {element_id} 自愈回写失败（动作已成功，不按失败处理）: {e}')
        writeback_error = '自愈回写未完成（动作已成功，不回放）'
    healed = {
        'success': True,
        'healed': True,
        'new_method': result['new_method'],
        'new_value': result['new_value'],
    }
    # D4：唯一约束冲突等服务端明确拒绝的回写不得静默——动作已成功不回放，但结果
    # 必须带出冲突标记，供报告/日志呈现
    conflict = _writeback_conflict(writeback) or writeback_error
    if conflict:
        logger.warning(f'元素 {element_id} 自愈回写未生效（动作已成功，不回放）: {conflict}')
        healed['writeback'] = {'updated': False, 'conflict': conflict}
    return healed


def healed_click(page, platform_client, element_id, run_id=None, case_id=None):
    """元素库 click 的自愈写法（BUG-028：生成脚本/关键字引擎消费面）。

    按元素库定位点击；定位失败触发自愈（高置信度回写 + 重试）。
    失败且自愈未果 → raise RuntimeError（用例按失败收口，不静默继续）。
    """
    elem = platform_client.get_element(element_id)
    result = execute_case_with_healing(
        page, case_id, platform_client, element_id,
        elem.get('method') or 'css selector', elem.get('value') or '',
        run_id=run_id, action='click', elem_index=elem.get('elem_index') or 0,
        frame_chain=elem.get('frame_chain') or [], locators=elem.get('locators') or [],
        element_name=elem.get('name') or '')
    if not result.get('success'):
        raise RuntimeError(f'元素 {element_id} click 失败且自愈未成功: {result.get("error", "未知错误")}')
    return result


def healed_fill(page, platform_client, element_id, text, run_id=None, case_id=None):
    """元素库 fill 的自愈写法（同 healed_click，动作换为填充文本）。"""
    elem = platform_client.get_element(element_id)
    result = execute_case_with_healing(
        page, case_id, platform_client, element_id,
        elem.get('method') or 'css selector', elem.get('value') or '',
        run_id=run_id, action='fill', input_text=text, elem_index=elem.get('elem_index') or 0,
        frame_chain=elem.get('frame_chain') or [], locators=elem.get('locators') or [],
        element_name=elem.get('name') or '')
    if not result.get('success'):
        raise RuntimeError(f'元素 {element_id} fill 失败且自愈未成功: {result.get("error", "未知错误")}')
    return result


def healed_select_option(page, platform_client, element_id, label, option_value=None,
                         run_id=None, case_id=None):
    """#109：元素库 select 的自愈写法（同 healed_click，动作为原生下拉选择）。

    label 优先、option_value 兜底；选择失败触发自愈回写后按同一动作重试。
    """
    elem = platform_client.get_element(element_id)
    result = execute_case_with_healing(
        page, case_id, platform_client, element_id,
        elem.get('method') or 'css selector', elem.get('value') or '',
        run_id=run_id, action='select_option', input_text=label,
        option_value=option_value, elem_index=elem.get('elem_index') or 0,
        frame_chain=elem.get('frame_chain') or [], locators=elem.get('locators') or [],
        element_name=elem.get('name') or '')
    if not result.get('success'):
        raise RuntimeError(
            f'元素 {element_id} select_option 失败且自愈未成功: '
            f'{result.get("error", "未知错误")}')
    return result


def healed_contextmenu(page, platform_client, element_id, run_id=None, case_id=None):
    """元素库右键的自愈写法（US-RECORD-02 补族：同 healed_click，动作换为右键）。"""
    elem = platform_client.get_element(element_id)
    result = execute_case_with_healing(
        page, case_id, platform_client, element_id,
        elem.get('method') or 'css selector', elem.get('value') or '',
        run_id=run_id, action='contextmenu', elem_index=elem.get('elem_index') or 0,
        frame_chain=elem.get('frame_chain') or [], locators=elem.get('locators') or [],
        element_name=elem.get('name') or '')
    if not result.get('success'):
        raise RuntimeError(f'元素 {element_id} 右键失败且自愈未成功: {result.get("error", "未知错误")}')
    return result


def healed_dblclick(page, platform_client, element_id, run_id=None, case_id=None):
    """元素库双击的自愈写法（US-RECORD-04 补族：同 healed_click，动作换为双击）。"""
    elem = platform_client.get_element(element_id)
    result = execute_case_with_healing(
        page, case_id, platform_client, element_id,
        elem.get('method') or 'css selector', elem.get('value') or '',
        run_id=run_id, action='dblclick', elem_index=elem.get('elem_index') or 0,
        frame_chain=elem.get('frame_chain') or [], locators=elem.get('locators') or [],
        element_name=elem.get('name') or '')
    if not result.get('success'):
        raise RuntimeError(f'元素 {element_id} 双击失败且自愈未成功: {result.get("error", "未知错误")}')
    return result


def healed_hover(page, platform_client, element_id, run_id=None, case_id=None):
    """#110：元素库悬停的自愈写法（同 healed_click，动作换为 hover）。"""
    elem = platform_client.get_element(element_id)
    result = execute_case_with_healing(
        page, case_id, platform_client, element_id,
        elem.get('method') or 'css selector', elem.get('value') or '',
        run_id=run_id, action='hover', elem_index=elem.get('elem_index') or 0,
        frame_chain=elem.get('frame_chain') or [], locators=elem.get('locators') or [],
        element_name=elem.get('name') or '')
    if not result.get('success'):
        raise RuntimeError(f'元素 {element_id} 悬停失败且自愈未成功: {result.get("error", "未知错误")}')
    return result


# ========== 富交互动作（US-RECORD-02：滚动/拖拽回放助手） ==========

def scroll_region(page, elem: dict, delta_y: int):
    """滚动回放（US-RECORD-02 BR-2）：滚动区域 hover 后 mouse.wheel 滚指定量。

    hover 到区域上再滚（鼠标位置决定滚动落点，对齐真实操作）；滚后等 800ms
    触发数据加载（虚拟滚动场景，后续操作另有 locator 自动等待兜底）。
    返回 True；定位失败按既有链路报错。
    """
    loc = find_element(page, elem)
    label = f'{elem.get("method")}={elem.get("value")}'
    loc.hover()
    page.mouse.wheel(0, int(delta_y))
    page.wait_for_timeout(800)  # 等滚动加载（BR-2）
    if _ACTIVE_REPORTER is not None and not _FAULT_ACTIVE:  # US-FAULT-01：容错包装内收口
        shot = _ACTIVE_SHOTTER(label) if _ACTIVE_SHOTTER else None
        _ACTIVE_REPORTER.add_step('scroll', label, f'成功「{int(delta_y)}」', screenshot=shot)
    return True


# ========== 文件上传/下载（US-RECORD-03） ==========

# 平台侧上传取件目录（BR-2 项目级约定：clients/client_<pid>/files/，与 cases/ 同级）；
# execute_platform_case 从 script 路径推导置位；--local 无推导时为 None（报清晰错误）
_FILES_DIR = None


def _derive_files_dir(script_path: str):
    """从脚本路径向上找 client_* 目录，推导其 files/ 子目录（不存在也返回约定路径）。"""
    if not script_path:
        return None
    try:
        for anc in Path(script_path).resolve().parents:
            if anc.name.startswith('client_'):
                return anc / 'files'
    except OSError:
        pass
    return None


def upload_files(page, elem: dict, filenames: list):
    """上传回放（US-RECORD-03 BR-2/BR-4）：从项目 files/ 目录取同名文件 set_input_files。

    任一文件缺失即按步骤失败（报缺失文件名与查找目录，边界 1）；多文件一次传入。
    """
    if isinstance(filenames, str):
        filenames = [filenames]
    base = _FILES_DIR
    if not base:
        raise RuntimeError('上传文件目录未推导（非平台执行上下文？约定目录: clients/client_<pid>/files/）')
    paths = []
    missing = []
    for name in filenames:
        p = base / name
        if p.exists():
            paths.append(str(p))
        else:
            missing.append(name)
    if missing:
        raise RuntimeError(f'上传文件缺失: {missing}（查找目录: {base}）')
    loc = find_element(page, elem)
    loc.set_input_files(paths if len(paths) > 1 else paths[0])
    if _ACTIVE_REPORTER is not None and not _FAULT_ACTIVE:  # US-FAULT-01：容错包装内收口
        label = f'{elem.get("method")}={elem.get("value")}'
        shot = _ACTIVE_SHOTTER(label) if _ACTIVE_SHOTTER else None
        _ACTIVE_REPORTER.add_step('upload', label, f'成功「{", ".join(filenames)}」', screenshot=shot)
    return True


def download_and_assert(page, elem: dict, filename: str, size_ref: int = 0):
    """下载回放+断言（US-RECORD-03 BR-3/BR-5）：expect_download 包裹触发点击。

    文件名硬断言（不一致抛 AssertionError 按步骤失败）；文件大小与录制参考值
    不同仅警告不失败（动态导出文件大小常变）；expect_download 超时按失败（边界 5）。
    """
    loc = find_element(page, elem)
    with page.expect_download() as dl_info:
        loc.click()
    download = dl_info.value
    actual = download.suggested_filename or ''
    assert actual == filename, f'下载文件名不符: 期望 {filename}，实际 {actual}'
    # 大小参考警告（BR-3 拍板：大小仅参考，不一致不判失败）
    try:
        dl_path = download.path()
        if dl_path and size_ref:
            actual_size = os.path.getsize(str(dl_path))
            if actual_size != size_ref:
                logger.warning(f'下载文件大小与录制参考值不同（仅警告不失败）: 录制 {size_ref}，实际 {actual_size}')
    except Exception as e:
        logger.warning(f'下载大小校验跳过（不影响断言）: {e}')
    if _ACTIVE_REPORTER is not None and not _FAULT_ACTIVE:  # US-FAULT-01：容错包装内收口
        label = f'{elem.get("method")}={elem.get("value")}'
        shot = _ACTIVE_SHOTTER(label) if _ACTIVE_SHOTTER else None
        _ACTIVE_REPORTER.add_step('download', label, f'成功「{actual}」', screenshot=shot)
    return True


# ========== 断言函数族（US-ASSERT-01：文本/可见/数量） ==========

def _assert_fail(page, label, summary: str, element_name: str = '', action: str = 'assert',
                 value: str = ''):
    """断言失败收口（D13-b 失败必截）：先截图挂步骤行，再抛含期望/实际摘要的
    AssertionError。断言不符与定位异常两路径共用；独立直跑（无活动报告器）仅抛错不记录。

    ``action``/``value``（US-METRICS-03）：断言族按具体类型落行（assert_text/…），
    期望值随行带出——否则报告句式只能显示「断言『元素』」，断言描述全丢。
    """
    if _ACTIVE_REPORTER is not None and not _FAULT_ACTIVE:  # US-FAULT-01：容错包装内收口
        shot = capture_step_screenshot(page, _ACTIVE_REPORTER.report_dir,
                                       step_name=label, run_id=_ACTIVE_RUN_ID)
        _ACTIVE_REPORTER.add_step(action, label, _mask_sensitive(summary), screenshot=shot,
                                  element_name=element_name, value=value)
    raise AssertionError(_mask_sensitive(summary))


def _assert_ok(label, summary: str, element_name: str = '', action: str = 'assert',
               value: str = ''):
    """断言成功记录（D13-a）：逐步截图仅 _ACTIVE_SHOTTER 激活时挂。"""
    if _ACTIVE_REPORTER is not None and not _FAULT_ACTIVE:  # US-FAULT-01：容错包装内收口
        shot = _ACTIVE_SHOTTER(label) if _ACTIVE_SHOTTER else None
        _ACTIVE_REPORTER.add_step(action, label, _mask_sensitive(summary), screenshot=shot,
                                  element_name=element_name, value=value)


# ========== #112 断言词表扩展：操作符 / 属性 / 页面级 / 否定断言 / 断言自愈 ==========

# 断言自愈留痕需要平台客户端（execute_platform_case 内设置，结束后清空）
_ACTIVE_CLIENT = None


def _set_active_client(client):
    global _ACTIVE_CLIENT
    _ACTIVE_CLIENT = client


_TEXT_OPERATORS = ('contains', 'eq', 'not_contains', 'regex')
_COUNT_OPERATORS = ('eq', 'ge', 'le')
_OPERATOR_LABELS = {'contains': '包含', 'eq': '等于', 'not_contains': '不包含',
                    'ge': '≥', 'le': '≤', 'regex': '匹配正则'}


def _assert_operator(elem, default='contains'):
    extra = elem.get('extra') if isinstance(elem, dict) and isinstance(elem.get('extra'), dict) else {}
    return str(extra.get('operator') or default).strip().lower()


def _assert_operator_label(operator):
    return _OPERATOR_LABELS.get(operator, operator)


def _match_text(actual, expected, operator='contains'):
    """#112 文本匹配：contains 默认（零回归）/ eq / not_contains / regex。"""
    actual = str(actual or '')
    expected = str(expected)
    if operator == 'eq':
        return actual.strip() == expected.strip()
    if operator == 'not_contains':
        return expected not in actual
    if operator == 'regex':
        try:
            return re.search(expected, actual) is not None
        except re.error as exc:
            raise RuntimeError(f'断言正则非法: {expected}（{exc}）')
    return expected in actual


def _match_count(actual, expected, operator='eq'):
    """#112 数量匹配：eq 默认（零回归）/ ge / le。"""
    if operator == 'ge':
        return actual >= expected
    if operator == 'le':
        return actual <= expected
    return actual == expected


def _report_assert_heal(element_id, method, value, result, success):
    """#112 C 形态留痕：断言自愈成败均走 US-REPAIR-03 通道（需 client + run_id + 元素 id）。"""
    client = _ACTIVE_CLIENT
    if client is None or not _ACTIVE_RUN_ID or not element_id:
        return
    try:
        if success:
            candidates = [{'method': result.get('new_method'),
                           'value': result.get('new_value'),
                           'similarity': result.get('confidence', 0.0)}]
        else:
            candidates = result.get('candidates') or []
        if not candidates:
            return
        client.report_heal_candidates(
            run_id=_ACTIVE_RUN_ID, element_id=element_id,
            old_method=method, old_value=value,
            candidates=candidates, screenshot_path='')
    except Exception as exc:  # noqa: BLE001 留痕失败不阻断断言
        logger.warning(f'断言自愈留痕上报失败（不影响断言）: {exc}')


def _assert_heal(page, elem):
    """#112 C 形态：断言定位异常 → 0.85 阈值自愈候选 → 只重试一次、不回写元素库。

    返回 (locator, method, value, note)；缺 tag_html/未命中返回 None（调用方按原异常失败）。
    """
    tag_html = str(elem.get('tag_html') or '')
    if not tag_html:
        return None
    element_id = elem.get('id') or elem.get('element_id')
    method = str(elem.get('method') or '')
    value = str(elem.get('value') or '')
    try:
        result = heal_element(page, element_id or 0, _ACTIVE_CLIENT, method, value,
                              tag_html, threshold=assert_confidence_threshold())
    except Exception as exc:  # noqa: BLE001 自愈异常按未命中处理，保留原断言失败语义
        logger.warning(f'断言自愈候选计算失败: {exc}')
        return None
    if not result.get('healed'):
        _report_assert_heal(element_id, method, value, result, success=False)
        return None
    new_elem = dict(elem)
    new_elem['method'] = result['new_method']
    new_elem['value'] = result['new_value']
    new_elem['frame_chain'] = result.get('frame_chain') or elem.get('frame_chain') or []
    try:
        locator, new_method, new_value = _locate_raw(page, new_elem)
    except Exception as exc:  # noqa: BLE001 新定位不可用视为未命中
        logger.warning(f'断言自愈新定位不可用: {exc}')
        return None
    _report_assert_heal(element_id, method, value, result, success=True)
    return locator, new_method, new_value, '（断言经自愈命中，未改库）'


def _resolve_assert_target(page, elem, allow_zero=False, need_nth=True):
    """#112：定位断言目标；0 命中/定位异常时走 C 形态自愈一次。

    返回 (locator, target, label, heal_note)。allow_zero=True（数量断言）时 0 命中
    属合法状态，不触发自愈；need_nth=False 时不做 nth（数量断言按原始 locator 计数）。
    """
    locator = target = None
    label = f'{elem.get("method")}={elem.get("value")}'
    error = None
    try:
        locator, method, value = _locate_raw(page, elem)
        target = locator.nth(int(elem.get('elem_index') or 0)) if need_nth else None
        label = f'{method}={value}'
        if allow_zero:
            return locator, target, label, ''
        try:
            count = int(target.count())
        except (TypeError, ValueError):
            # 运行环境不支持计数（mock/旧驱动）→ 跳过漂移预检，保持原语义
            return locator, target, label, ''
        if count > 0:
            return locator, target, label, ''
    except Exception as exc:  # noqa: BLE001 定位异常 → 尝试自愈
        error = exc
    healed = _assert_heal(page, elem)
    if healed is None:
        if error is not None:
            raise error
        return locator, target, label, ''  # 0 命中按原语义走等待/失败
    locator, method, value, note = healed
    return (locator, locator.nth(int(elem.get('elem_index') or 0)) if need_nth else None,
            f'{method}={value}', note)


def _read_control_value(target):
    """#113 控件取值分派（assert_text 用）：返回 (actual, selected_label, kind)。"""
    try:
        tag_name = str(target.evaluate('(el) => el.tagName') or '').strip().upper()
    except Exception:
        tag_name = ''
    selected_label = ''
    if tag_name in ('INPUT', 'TEXTAREA'):
        return target.input_value(), '', '输入框值'
    if tag_name == 'SELECT':
        selected_label = str(target.evaluate(
            "(el) => { const o = el.options && el.options[el.selectedIndex];"
            " return o ? (o.label || o.text || '') : ''; }") or '')
        return target.input_value(), selected_label, '下拉选中值'
    return target.inner_text(), '', ''


def assert_text(page, elem: dict, expected: str) -> bool:
    """文本断言（US-ASSERT-01 + #112）：包含（默认）/等于/不包含/正则，支持控件值。

    定位走 _locate_raw 同款映射（frame_chain/SVG 命名空间继承），取 nth(elem_index)；
    实际片段 strip 后截 80 字符进摘要。定位漂移时按 C 形态自愈重试一次（不回写）。
    断言不符与定位异常均失败必截 + 抛 AssertionError。
    """
    label = f'{elem.get("method")}={elem.get("value")}'
    element_name = str(elem.get('name') or '')
    operator = _assert_operator(elem, 'contains')
    if operator not in _TEXT_OPERATORS:
        _assert_fail(page, label, f'失败: 不支持的操作符 {operator}'
                     f'（可选 {"/".join(_TEXT_OPERATORS)}）',
                     element_name=element_name, action='assert_text', value=str(expected))
    try:
        _locator, target, label, heal_note = _resolve_assert_target(page, elem)
        actual, selected_label, kind = _read_control_value(target)
    except Exception as e:
        _assert_fail(page, label, f'失败: 定位异常: {e}', element_name=element_name,
                     action='assert_text', value=str(expected))
    snippet = (actual or '').strip()[:80]
    if kind == '下拉选中值' and selected_label.strip():
        label_snippet = selected_label.strip()[:80]
        if label_snippet != snippet:
            snippet = f'{snippet}（{label_snippet}）'
    # #113 SELECT 双轨：期望可填选中 label 或 option value（label 优先匹配再回落 value）
    candidates = [actual or '']
    if kind == '下拉选中值' and selected_label:
        candidates.insert(0, selected_label)
    matched = (any(_match_text(candidate, expected, operator) for candidate in candidates)
               if kind == '下拉选中值' else _match_text(actual, expected, operator))
    prefix = kind if kind else ''
    op_label = _assert_operator_label(operator)
    if not matched:
        _assert_fail(page, label,
                     f'失败: 期望{prefix}{op_label}「{expected}」，实际「{snippet}」{heal_note}',
                     element_name=element_name, action='assert_text', value=str(expected))
    _assert_ok(label, f'成功: 期望{prefix}{op_label}「{expected}」，实际「{snippet}」{heal_note}',
               element_name=element_name, action='assert_text', value=str(expected))
    return True


ASSERT_WAIT_TIMEOUT_MS = 5000
ASSERT_POLL_INTERVAL_MS = 250
# 摘要展示等待时长的最小阈值：首探即中也会产生微秒级正数，低于 50ms 视为「未等待」
ASSERT_WAIT_NOTE_MIN_S = 0.05


def _wait_note(waited: float) -> str:
    return f'（等待 {waited:.1f}s）' if waited >= ASSERT_WAIT_NOTE_MIN_S else ''


def _waited_suffix(waited: float) -> str:
    return f'（已等待 {waited:.1f}s）' if waited >= ASSERT_WAIT_NOTE_MIN_S else ''


def _assert_wait_config(elem: dict):
    """#111：断言等待配置 → (timeout_ms, nowait)。

    默认 5000ms；``extra.timeout_ms`` 可调；``extra.nowait`` 或 timeout_ms<=0 回退立即语义。
    """
    extra = elem.get('extra') if isinstance(elem.get('extra'), dict) else {}
    try:
        timeout_ms = int(extra.get('timeout_ms', ASSERT_WAIT_TIMEOUT_MS))
    except (TypeError, ValueError):
        timeout_ms = ASSERT_WAIT_TIMEOUT_MS
    nowait = bool(extra.get('nowait')) or timeout_ms <= 0
    return max(0, timeout_ms), nowait


def _poll_assert(page, probe, timeout_ms: int, nowait: bool):
    """#111：轮询断言条件至命中或超时，返回 (matched, waited_seconds)。

    nowait/0ms 只探测一次（与旧「立即返回」语义一致）；轮询间隔 250ms，
    使用 page.wait_for_timeout 让出执行权（同步 Playwright 下等价 sleep）。
    """
    started = time.monotonic()
    if nowait:
        return bool(probe()), 0.0
    deadline = started + timeout_ms / 1000
    while True:
        if probe():
            return True, time.monotonic() - started
        remaining_ms = int((deadline - time.monotonic()) * 1000)
        if remaining_ms <= 0:
            return False, time.monotonic() - started
        page.wait_for_timeout(min(ASSERT_POLL_INTERVAL_MS, remaining_ms))


def assert_visible(page, elem: dict) -> bool:
    """可见断言（US-ASSERT-01，US-GUIDE #111 + #112）：
    轮询 is_visible 至超时（默认 5s）；定位漂移按 C 形态自愈重试一次（不回写）。

    ``extra.timeout_ms`` 可调，``extra.nowait=true`` / ``timeout_ms=0`` 回退立即语义。
    """
    label = f'{elem.get("method")}={elem.get("value")}'
    element_name = str(elem.get('name') or '')
    timeout_ms, nowait = _assert_wait_config(elem)
    try:
        _locator, target, label, heal_note = _resolve_assert_target(page, elem)
        visible, waited = _poll_assert(page, target.is_visible, timeout_ms, nowait)
    except Exception as e:
        _assert_fail(page, label, f'失败: 定位异常: {e}', element_name=element_name,
                     action='assert_visible')
    if not visible:
        suffix = _waited_suffix(waited)
        _assert_fail(page, label, f'失败: 期望可见，实际不可见或不存在{suffix}',
                     element_name=element_name, action='assert_visible')
    wait_note = _wait_note(waited)
    _assert_ok(label, f'成功: 期望可见，实际可见{wait_note}{heal_note}',
               element_name=element_name, action='assert_visible')
    return True


def assert_hidden(page, elem: dict) -> bool:
    """否定可见断言（#112 A6）：轮询至元素不可见/消失（等待语义与 #111 同基座）。

    「删除后该行应消失」的直接表达；``extra.timeout_ms``/``nowait`` 同 visible。
    """
    label = f'{elem.get("method")}={elem.get("value")}'
    element_name = str(elem.get('name') or '')
    timeout_ms, nowait = _assert_wait_config(elem)
    try:
        # 0 命中即「元素不存在 = 不可见」，属合法状态：不得触发自愈，
        # 否则会被重定向到同表同构的替身元素，把「删除后行消失」判成失败
        _locator, target, label, heal_note = _resolve_assert_target(page, elem, allow_zero=True)
        hidden, waited = _poll_assert(
            page, lambda: not target.is_visible(), timeout_ms, nowait)
    except Exception as e:
        _assert_fail(page, label, f'失败: 定位异常: {e}', element_name=element_name,
                     action='assert_hidden')
    if not hidden:
        suffix = _waited_suffix(waited)
        _assert_fail(page, label, f'失败: 期望不可见，实际仍可见{suffix}',
                     element_name=element_name, action='assert_hidden')
    wait_note = _wait_note(waited)
    _assert_ok(label, f'成功: 期望不可见，实际已不可见{wait_note}{heal_note}',
               element_name=element_name, action='assert_hidden')
    return True


def assert_count(page, elem: dict, expected: int) -> bool:
    """数量断言（US-ASSERT-01，US-GUIDE #111 + #112 操作符）：轮询命中数至期望（默认 5s）。

    ``extra.operator``：eq（默认，零回归）/ ge / le；``extra.timeout_ms``/``nowait`` 同 visible。
    覆盖「等待消失」（eq 0）与「至少 N 个」（ge N，画布连线场景）。
    """
    label = f'{elem.get("method")}={elem.get("value")}'
    element_name = str(elem.get('name') or '')
    timeout_ms, nowait = _assert_wait_config(elem)
    operator = _assert_operator(elem, 'eq')
    if operator not in _COUNT_OPERATORS:
        _assert_fail(page, label, f'失败: 不支持的数量操作符 {operator}'
                     f'（可选 {"/".join(_COUNT_OPERATORS)}）',
                     element_name=element_name, action='assert_count', value=str(expected))
    try:
        expected = int(expected)
    except (TypeError, ValueError):
        _assert_fail(page, label, f'失败: 数量期望值非法「{expected}」',
                     element_name=element_name, action='assert_count', value=str(expected))
    try:
        locator, _target, label, heal_note = _resolve_assert_target(
            page, elem, allow_zero=True, need_nth=False)
        matched, waited = _poll_assert(
            page, lambda: _match_count(locator.count(), expected, operator),
            timeout_ms, nowait)
        actual = expected if matched else locator.count()
    except Exception as e:
        _assert_fail(page, label, f'失败: 定位异常: {e}', element_name=element_name,
                     action='assert_count', value=str(expected))
    op_label = _assert_operator_label(operator)
    expect_text = f'{expected}' if operator == 'eq' else f'{op_label} {expected}'
    if not matched:
        suffix = _waited_suffix(waited)
        _assert_fail(page, label, f'失败: 期望命中 {expect_text} 个，实际 {actual} 个{suffix}',
                     element_name=element_name, action='assert_count', value=str(expected))
    wait_note = _wait_note(waited)
    _assert_ok(label, f'成功: 期望命中 {expect_text} 个，实际 {actual} 个'
               f'{wait_note}{heal_note}',
               element_name=element_name, action='assert_count', value=str(expected))
    return True


# 常用布尔/值属性直通车（#112）：用 DOM 属性取值，避免 get_attribute 对 bool 属性返回空串
_BOOLEAN_ATTRS = {'disabled': 'disabled', 'checked': 'checked', 'readonly': 'readOnly',
                  'required': 'required', 'selected': 'selected'}


def _normalize_bool_text(value):
    text = str(value).strip().lower()
    if text in ('1', 'true', 'yes', '是', 'checked', 'disabled', 'selected'):
        return 'true'
    if text in ('0', 'false', 'no', '否', 'unchecked', 'enabled'):
        return 'false'
    return text


def _read_attribute(target, attribute: str):
    """#112 属性取值：布尔态走 DOM 属性；value 走输入值；其余走 get_attribute。"""
    name = str(attribute or '').strip()
    key = name.lower()
    if key in _BOOLEAN_ATTRS:
        prop = _BOOLEAN_ATTRS[key]
        return 'true' if target.evaluate(f'(el) => !!el.{prop}') else 'false'
    if key == 'value':
        try:
            return target.input_value()
        except Exception:
            return target.get_attribute('value') or ''
    return target.get_attribute(name) or ''


def assert_attribute(page, elem: dict, expected) -> bool:
    """属性断言（#112 A3）：元素属性名 + 期望值，支持 disabled/checked/readonly/value 直通车。

    属性名取 ``extra.attribute``；``extra.operator`` 支持 eq（默认）/ contains。
    定位漂移按 C 形态自愈重试一次（不回写元素库）。
    """
    label = f'{elem.get("method")}={elem.get("value")}'
    element_name = str(elem.get('name') or '')
    extra = elem.get('extra') if isinstance(elem.get('extra'), dict) else {}
    attribute = str(extra.get('attribute') or elem.get('attribute') or '').strip()
    if not attribute:
        _assert_fail(page, label, '失败: 属性断言缺少属性名（extra.attribute）',
                     element_name=element_name, action='assert_attribute', value=str(expected))
    operator = _assert_operator(elem, 'eq')
    if operator not in ('eq', 'contains'):
        _assert_fail(page, label, f'失败: 不支持的属性操作符 {operator}（可选 eq/contains）',
                     element_name=element_name, action='assert_attribute', value=str(expected))
    timeout_ms, nowait = _assert_wait_config(elem)
    is_boolean = attribute.strip().lower() in _BOOLEAN_ATTRS
    expect = _normalize_bool_text(expected) if is_boolean else str(expected)

    def _probe():
        return _match_text(_read_attribute(target, attribute), expect, operator)

    try:
        _locator, target, label, heal_note = _resolve_assert_target(page, elem)
        matched, waited = _poll_assert(page, _probe, timeout_ms, nowait)
        actual = _read_attribute(target, attribute)
    except Exception as e:
        _assert_fail(page, label, f'失败: 定位异常: {e}', element_name=element_name,
                     action='assert_attribute', value=str(expected))
    op_label = _assert_operator_label(operator)
    if not matched:
        suffix = _waited_suffix(waited)
        _assert_fail(page, label,
                     f'失败: 期望属性 {attribute} {op_label}「{expect}」，实际「{actual}」{suffix}',
                     element_name=element_name, action='assert_attribute', value=str(expected))
    wait_note = _wait_note(waited)
    _assert_ok(label,
               f'成功: 期望属性 {attribute} {op_label}「{expect}」，实际「{actual}」'
               f'{wait_note}{heal_note}',
               element_name=element_name, action='assert_attribute', value=str(expected))
    return True


def assert_url(page, expected, operator: str = 'contains', elem: dict = None) -> bool:
    """页面 URL 断言（#112 A4）：无元素定位，支持 contains（默认）/ eq / regex。

    登录跳转落点校验（GUIDE-01）用；等待语义与断言族同基座（``extra.timeout_ms``）。
    """
    elem = elem if isinstance(elem, dict) else {}
    operator = str(operator or _assert_operator(elem, 'contains')).strip().lower()
    if operator not in ('contains', 'eq', 'regex'):
        _assert_fail(page, 'url', f'失败: 不支持的操作符 {operator}（URL 断言可选 contains/eq/regex）',
                     action='assert_url', value=str(expected))
    timeout_ms, nowait = _assert_wait_config(elem)
    try:
        matched, waited = _poll_assert(
            page, lambda: _match_text(page.url, expected, operator), timeout_ms, nowait)
        actual = str(page.url)
    except Exception as e:
        _assert_fail(page, 'url', f'失败: URL 读取异常: {e}',
                     action='assert_url', value=str(expected))
    op_label = _assert_operator_label(operator)
    if not matched:
        suffix = _waited_suffix(waited)
        _assert_fail(page, 'url', f'失败: 期望 URL {op_label}「{expected}」，实际「{actual}」{suffix}',
                     action='assert_url', value=str(expected))
    _assert_ok('url', f'成功: 期望 URL {op_label}「{expected}」，实际「{actual}」'
               f'{_wait_note(waited)}', action='assert_url', value=str(expected))
    return True


def assert_title(page, expected, operator: str = 'contains', elem: dict = None) -> bool:
    """页面标题断言（#112 A4）：无元素定位，支持 contains（默认）/ eq / regex。"""
    elem = elem if isinstance(elem, dict) else {}
    operator = str(operator or _assert_operator(elem, 'contains')).strip().lower()
    if operator not in ('contains', 'eq', 'regex'):
        _assert_fail(page, 'title', f'失败: 不支持的操作符 {operator}（标题断言可选 contains/eq/regex）',
                     action='assert_title', value=str(expected))
    timeout_ms, nowait = _assert_wait_config(elem)
    try:
        matched, waited = _poll_assert(
            page, lambda: _match_text(page.title(), expected, operator), timeout_ms, nowait)
        actual = str(page.title())
    except Exception as e:
        _assert_fail(page, 'title', f'失败: 标题读取异常: {e}',
                     action='assert_title', value=str(expected))
    op_label = _assert_operator_label(operator)
    if not matched:
        suffix = _waited_suffix(waited)
        _assert_fail(page, 'title', f'失败: 期望标题 {op_label}「{expected}」，实际「{actual}」{suffix}',
                     action='assert_title', value=str(expected))
    _assert_ok('title', f'成功: 期望标题 {op_label}「{expected}」，实际「{actual}」'
               f'{_wait_note(waited)}', action='assert_title', value=str(expected))
    return True


# ========== 事件面补全回放（US-RECORD-04：原生对话框/按键） ==========

def install_dialog_expectations(page, expectations: list):
    """安装原生对话框期望队列（US-RECORD-04 BR-4）：按录制顺序与负载处理弹出的 dialog。

    每个期望={type, message, action, prompt_text}；文案漂移仅警告不硬失败（边界 3）；
    队列外未预期对话框按 dismiss 处理并记警告。队列挂 page 属性供 assert 消费核验。
    """
    page._dialog_expect_queue = list(expectations)

    def _handler(dialog):
        queue = getattr(page, '_dialog_expect_queue', [])
        if not queue:
            logger.warning(f'未预期的对话框（按 dismiss 处理）: {dialog.type}「{dialog.message}」')
            try:
                dialog.dismiss()
            except Exception:
                pass
            return
        exp = queue.pop(0)
        if dialog.message != (exp.get('message') or ''):
            logger.warning(f'对话框文案漂移（按录制选择处理，仅警告）: 录制「{exp.get("message")}」实际「{dialog.message}」')
        try:
            if exp.get('action') == 'dismiss':
                dialog.dismiss()
            else:
                dialog.accept(exp.get('prompt_text') or None)
            if _ACTIVE_REPORTER is not None:
                _ACTIVE_REPORTER.add_step(
                    'dialog', f'{dialog.type}',
                    f'成功「{exp.get("action", "accept")}」{("：" + exp["prompt_text"]) if exp.get("prompt_text") else ""}')
        except Exception as e:
            raise RuntimeError(f'对话框处理失败（应有 {exp.get("type")} 未弹出或已变化）: {e}')

    page.on('dialog', _handler)


def assert_dialogs_consumed(page):
    """核验对话框期望全部消费（US-RECORD-04 边界 2：应有对话框未弹出按步骤失败）。"""
    queue = getattr(page, '_dialog_expect_queue', [])
    if queue:
        raise RuntimeError(f'应有对话框未弹出: {[(q.get("type"), q.get("message")) for q in queue]}')
    return True


# 缺省焦点哨兵（旧脚本兼容：不带 focus 参的 press_key 维持"键盘当前焦点直按"）
_NATURAL_FOCUS = object()


def press_key(page, key: str, label: str = '', focus=_NATURAL_FOCUS, press_count: int = 1):
    """按键回放（US-RECORD-04 BR-5 + 焦点保真修订）：按录制时焦点状态复现。

    focus=_NATURAL_FOCUS（旧脚本缺省）：page.keyboard.press（作用于当前焦点）。
    focus=dict（录制时焦点在表单控件）：find_element(focus).press(key)——焦点+按键
    一步到位，比自然焦点更稳（截图/遮罩可能挪走焦点）。
    focus=None（录制时焦点在 body/非表单控件，key_press 步骤 value 为空）：
    先 blur 再按——复现"焦点不在表单上按键不提交"的录制原貌；否则 fill 残留焦点
    会让回放把"空按"变成真提交（会话 172：录时 Enter 空按未提交、真实点击登录；
    回放 Enter 焦点在密码框变真提交、页面先跳走，点击步悬空必挂）。

    Enter 提交/Tab 焦点切换；后续步骤的 locator 自动等待覆盖按键后的导航/重渲染（R-2）。
    Enter 落定（issue #20 修订）：SPA 表单常为异步校验（validate() 后才发请求），
    networkidle 可能在请求发出前的空窗期提前返回、紧随的 goto 掐死登录（实测 flaky：
    校验快时侥幸、慢时必挂）。改为按键前开始监听、等提交产生的真实响应
    （xhr/fetch/document 覆盖 SPA 与原生表单导航）；3s 无提交（普通 Enter）超时放行；
    响应到达后再泵微任务 + 150ms 缓冲（token 存储/router.push 在 .then 微任务里）。
    """
    if focus is _NATURAL_FOCUS:
        _do_press = lambda: page.keyboard.press(key)
    elif focus is None:
        def _do_press():
            try:
                page.evaluate('document.activeElement && document.activeElement.blur()')
            except Exception:
                pass
            page.keyboard.press(key)
    else:
        def _do_press():
            # 焦点+按键一步（用原始 locator，不走 _LoggingLocator——报告只留 press_key
            # 自己的步骤行，不重复出 press 行）
            loc = _locate_raw(page, focus)[0].nth(int(focus.get('elem_index') or 0))
            loc.press(key)

    if key == 'Enter':
        try:
            # 只认真实提交：POST（SPA 登录/表单 XHR）或 document（原生表单整页导航）——
            # 不能放宽到任意 xhr/fetch：SPA 提交前的 GET 预请求（如 /auth/csrf/）会
            # 抢先命中，goto 照样掐死紧随其后的真实 POST（试跑 #210 实证）
            with page.expect_response(
                    lambda r: r.request.method == 'POST' or r.request.resource_type == 'document',
                    timeout=3000):
                _do_press()
        except Exception:
            pass  # 无提交请求的普通 Enter（仅换行/前端校验拦截/blur 空按），超时放行
        try:
            page.evaluate('void 0')
        except Exception:
            pass
        page.wait_for_timeout(150)
    else:
        # #108：连按次数（录制侧 1s 窗口合并），Enter 的提交等待语义不重复执行
        for _ in range(max(1, int(press_count or 1))):
            _do_press()
    if _ACTIVE_REPORTER is not None and not _FAULT_ACTIVE:  # US-FAULT-01：容错包装内收口
        times = max(1, int(press_count or 1))
        detail = f'「{key}」' + (f' ×{times}' if times > 1 else '')
        _ACTIVE_REPORTER.add_step('key_press', label or key, f'成功{detail}')
    return True


# issue #103：非 HTML5（mousedown 系）拖拽分步序列参数——单步位移 8 段、每段 40ms、
# 落点停留 200ms；自绘画布/连线组件按 mousemove 增量绘制，一步跳变会被判成单击
_DRAG_STEPS = 8
_DRAG_STEP_DELAY_MS = 40
_DRAG_SETTLE_MS = 200


def _drag_sequence(page, src, abs_x, abs_y):
    """issue #103：raw mouse 分步拖拽（源中心 hover → down → 8 段线性 move → 落点双发 → up）。

    仅用于非 HTML5 源（SVG/Canvas/自绘连线）：这类组件按 mousemove 增量绘制，
    drag_to 的一步跳变不产生中间轨迹，回放看起来像单击。失败重试 1 次
    （中途异常先抬键，避免把鼠标留在按下状态污染后续步骤）。
    """
    box = src.bounding_box()
    if not box:
        raise RuntimeError('拖拽源元素不可见（无 bounding box）')
    sx = box['x'] + box['width'] / 2
    sy = box['y'] + box['height'] / 2
    # 视口校验（#103 复测）：目标在长页下方时先滚目标会把源滚出视口，raw mouse
    # 对负坐标不产生任何事件、又无 dragstart 计数可校验——必须显式失败，不能静默绿
    vp = getattr(page, 'viewport_size', None)
    if isinstance(vp, dict) and vp.get('width') and vp.get('height'):
        vw, vh = float(vp['width']), float(vp['height'])
        if not (0 <= sx <= vw and 0 <= sy <= vh):
            raise RuntimeError(
                f'拖拽源不在视口内（x={sx:.0f}, y={sy:.0f}；视口 {vw:.0f}×{vh:.0f}），'
                '长页面请先手动滚动到源与落点同屏再拖拽')
        if not (0 <= abs_x <= vw and 0 <= abs_y <= vh):
            raise RuntimeError(
                f'拖拽落点超出视口（{abs_x:.0f},{abs_y:.0f}；视口 {vw:.0f}×{vh:.0f}）')

    def _once():
        page.mouse.move(sx, sy)  # hover 源：触发组件 hover 态/光标切换
        page.mouse.down()
        try:
            for i in range(1, _DRAG_STEPS + 1):
                page.mouse.move(sx + (abs_x - sx) * i / _DRAG_STEPS,
                                sy + (abs_y - sy) * i / _DRAG_STEPS)
                page.wait_for_timeout(_DRAG_STEP_DELAY_MS)
            page.mouse.move(abs_x, abs_y)  # 落点双发：部分组件只在重复 move 时提交
            page.wait_for_timeout(_DRAG_SETTLE_MS)
            page.mouse.move(abs_x, abs_y)
        finally:
            page.mouse.up()

    try:
        _once()
    except Exception:
        try:
            page.mouse.up()
        except Exception:
            pass
        logger.warning('拖拽分步序列首次失败，重试 1 次', exc_info=True)
        _once()


def drag_element(page, elem: dict, target_elem: dict, drop_position: dict = None):
    """拖拽回放（US-RECORD-02 BR-3 + issue #16/#103）：起点元素 → 终点（元素或坐标落点）。

    无 drop_position：元素到元素 drag_to；终点不可定位走既有报错链路（边界 3）。
    有 drop_position（{'x_percent', 'y_percent'} 相对目标容器百分比坐标）：
    HTML5 源（closest draggable=true）仍走 drag_to（raw mouse 在 headless 不触发
    dragstart），失败才回退分步序列；非 HTML5 源（SVG/Canvas 自绘）直接走分步序列，
    否则一步跳变不产生连线轨迹。已知边界：端点正确性无 DOM 级验证。
    """
    src = find_element(page, elem)
    tgt = find_element(page, target_elem)

    # 拖拽前置滚动（issue #16 报告202根因）：目标在视口外时，drag_to 会在按住鼠标的
    # 拖拽途中 scroll-into-view；headless Chromium 下该途中滚动会静默掐断 HTML5 拖拽
    # 发起（无 dragstart / 无 drop，drag_to 却不报错——步骤假成功）。先各自滚入视口再拖。
    src.scroll_into_view_if_needed()
    tgt.scroll_into_view_if_needed()
    # HTML5 拖拽（源元素 draggable=true）发起校验基线：计数由 create_page init script 注入；
    # 页面无计数注入（非 create_page 创建）时为 None，跳过校验（保持旧行为）
    is_html5 = bool(src.evaluate('el => !!el.closest(\'[draggable="true"]\')'))
    count0 = None
    if is_html5:
        _c = page.evaluate("typeof window.__pwDragCount === 'number' ? window.__pwDragCount : -1")
        count0 = _c if _c != -1 else None

    if drop_position and drop_position.get('x_percent') is not None:
        tgt_box = tgt.bounding_box()
        if not tgt_box:
            raise RuntimeError(f'拖拽目标容器不可见（无 bounding box）: {target_elem}')
        abs_x = tgt_box['width'] * float(drop_position['x_percent']) / 100
        abs_y = tgt_box['height'] * float(drop_position['y_percent']) / 100
        page_x = tgt_box['x'] + abs_x
        page_y = tgt_box['y'] + abs_y
        raw_sequence = False
        if is_html5:
            # HTML5 DnD 需走 drag_to 的拖拽协议（raw mouse 事件在 headless 不触发 dragstart，
            # 实测）；target_position=目标元素内像素偏移（百分比换算自录制落点，分辨率无关）
            try:
                src.drag_to(tgt, target_position={'x': abs_x, 'y': abs_y})
            except Exception:
                logger.warning('HTML5 drag_to 失败，回退分步序列', exc_info=True)
                _drag_sequence(page, src, page_x, page_y)
                raw_sequence = True
        else:
            # issue #103：非 HTML5 源（SVG/Canvas/自绘连线）按 mousemove 增量绘制
            _drag_sequence(page, src, page_x, page_y)
            raw_sequence = True
    else:
        src.drag_to(tgt)
        raw_sequence = False

    # 拖拽会话落定（issue #16 延伸）：HTML5 drop 后 dragend 未及时派发时，
    # full_page 截图会掐死 dragend，陈旧拖拽会话抑制后续 dragstart（报告 202 根因）。
    # 等 __pwDragSettled 落定再截图（非 HTML5 拖拽无 dragend，2s 超时兜底继续）
    try:
        page.wait_for_function('window.__pwDragSettled !== false', timeout=2000)
    except Exception:
        logger.debug('拖拽落定等待超时（非 HTML5 拖拽或无 dragend，继续）')

    # HTML5 拖拽发起校验：计数未增 = dragstart 从未触发 = 静默假成功（报告 202 缺蓝点
    # 的另一半根因）——必须大声报错，否则报告全绿但落点根本没生效。
    # raw 分步序列（#103）不产生 dragstart，不走该校验。
    if count0 is not None and not raw_sequence and page.evaluate('window.__pwDragCount') == count0:
        raise RuntimeError(
            '拖拽未触发 dragstart（浏览器未发起 HTML5 拖拽，目标可能滚动遮挡或源元素不可拖拽）: '
            f'{elem.get("method")}={elem.get("value")} → '
            f'{target_elem.get("method")}={target_elem.get("value")}')

    if _ACTIVE_REPORTER is not None and not _FAULT_ACTIVE:  # US-FAULT-01：容错包装内收口
        label = f'{elem.get("method")}={elem.get("value")}'
        detail = f'{target_elem.get("method")}={target_elem.get("value")}'
        if drop_position and drop_position.get('x_percent') is not None:
            detail += f' @({drop_position["x_percent"]}%,{drop_position["y_percent"]}%)'
        if raw_sequence:
            # issue #103：自绘/几何锚点拖拽端点无 DOM 级证据，提示追加画布内容断言
            detail += '（分步拖拽；建议追加画布内容断言：连线前后各一次 assert_count）'
        shot = _ACTIVE_SHOTTER(label) if _ACTIVE_SHOTTER else None
        _ACTIVE_REPORTER.add_step('drag', label, f'成功 → {detail}', screenshot=shot)
    return True


# ========== 步骤级容错（US-FAULT-01：超时 / 重试 N 次 / 失败继续） ==========

# 容错包装内层动作记录抑制：run_fault_step 执行 fn 期间置位，_LoggingLocator 与
# 断言/按键/滚动等函数族的 add_step 点跳过自记——每步每尝试恰好一行（由 run_fault_step
# 统一记）。对话框期望处理器（install_dialog_expectations 的 _handler）不在抑制列：
# 弹窗事件证据照常留痕。
_FAULT_ACTIVE = False

# 「失败继续」计数器（label 列表）：每次脚本加载清空（_load_py_script / 参数组逐组 exec），
# 脚本跑完后由执行路径检查——非空则该次/该组判失败（AC-4：失败继续仍计失败步骤数）。
_FAULT_FAILURES = []

# 超时恢复基线：生产路径不设默认超时（Playwright 出厂 30s），收窄后显式恢复该值
_FAULT_DEFAULT_TIMEOUT_MS = 30000


def _reset_fault_failures():
    global _FAULT_FAILURES
    _FAULT_FAILURES = []


def _fault_failures():
    return list(_FAULT_FAILURES)


def run_fault_step(page, fn, action='step', label='', timeout=None, retry=0,
                   continue_on_fail=False, value=''):
    """步骤级容错包装（US-FAULT-01）：超时收窄 + 失败重试 + 失败继续。

    生成端把配置了 extra.fault 的步骤渲染为
    `run_fault_step(page, lambda: <原语句>, action=..., label=..., ...)` 单行：
    - timeout：尝试级收窄该步所有 Playwright 调用的默认超时（秒→毫秒），finally 恢复 30s 基线；
    - retry：失败立即重试至多 N 次（尝试内部已等待过，无需退避）；重试转成功以最后一次为准；
    - continue_on_fail：重试耗尽记「失败-已继续」行 + 计入 _FAULT_FAILURES + 返回 None
      （提取步依赖此形态：`__vars['x'] = run_fault_step(...)`，未取到即 None，引用步被
      生成端 `if __vars.get('x') is not None` 守卫跳过——BR-8 依赖跳过优先于失败继续）；
      否则抛出末次异常（现状失败语义，外层用例级重试照常分层外扩 BR-5）。
    - value：报告句式「值」位（按键名 / 断言期望值 / 输入值）——轨迹行结果只有
      「成功（第 N 次尝试）」，值另行带出，否则报告只剩定位摘要。
    轨迹：每次尝试记一行（成功带「第 N 次尝试」后缀、失败带「第 N/M 次」后缀），
    失败尝试附现场截图；返回 fn() 的结果。
    """
    global _FAULT_ACTIVE
    attempts = max(int(retry or 0) + 1, 1)
    reporter = _ACTIVE_REPORTER
    last_err = None
    for attempt in range(1, attempts + 1):
        if timeout:
            page.set_default_timeout(float(timeout) * 1000)
            page.set_default_navigation_timeout(float(timeout) * 1000)
        _FAULT_ACTIVE = True
        try:
            result = fn()
        except Exception as e:  # noqa: BLE001 步骤内任意异常都算本次尝试失败
            last_err = e
            if reporter is not None:
                shot = capture_step_screenshot(  # 失败必截：每次失败尝试留现场
                    page, reporter.report_dir, step_name=label or action,
                    run_id=_ACTIVE_RUN_ID)
                suffix = f'（第 {attempt}/{attempts} 次）' if attempts > 1 else ''
                reporter.add_step(action, label, _mask_sensitive(f'失败{suffix}: {e}'),
                                  screenshot=shot, value=value)
        else:
            if reporter is not None:
                shot = _ACTIVE_SHOTTER(label) if _ACTIVE_SHOTTER else None
                suffix = f'（第 {attempt} 次尝试）' if attempt > 1 else ''
                reporter.add_step(action, label, f'成功{suffix}', screenshot=shot, value=value)
            return result
        finally:
            _FAULT_ACTIVE = False
            if timeout:
                page.set_default_timeout(_FAULT_DEFAULT_TIMEOUT_MS)
                page.set_default_navigation_timeout(_FAULT_DEFAULT_TIMEOUT_MS)
    if continue_on_fail:
        _FAULT_FAILURES.append(label or action)
        if reporter is not None:
            reporter.add_step(action, label, _mask_sensitive(
                f'失败-已继续（重试 {attempts} 次耗尽）: {last_err}'), value=value)
        return None
    raise last_err


# ========== 主入口 ==========

def _load_py_script(script_path: str, secrets: dict = None, chain_vars: dict = None,
                    chain_generate: bool = False, env_vars: dict = None):
    """importlib 加载用户上传的 .py 脚本模块（US-SECRET-01 内存态渲染占位符）。

    脚本含 {{SECRET:...}} 时：读文本 → 内存渲染（secrets 缺失抛 RuntimeError，AC-3）
    → compile 建模块；渲染仅在内存，磁盘文件始终为占位符形态（BR-3 红线）。
    #105/#114：含 {{chain.x}}/{{env.x}}/{{rand.x}} 时同一内存渲染（缺失链变量显式报错）。
    """
    import importlib.util
    _reset_fault_failures()  # US-FAULT-01：每次加载（单跑重试/参数组逐组）计数清零
    source = Path(script_path).read_text(encoding='utf-8')
    if not any(tok in source for tok in ('{{SECRET:', '{{chain.', '{{env.', '{{rand.')):
        spec = importlib.util.spec_from_file_location('uploaded_case', script_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    rendered = _render_secrets(source, secrets or {}) if '{{SECRET:' in source else source
    rendered, _, missing_chain = render_variables(
        rendered, {}, chain_vars, chain_generate, env_vars)
    if missing_chain:
        raise RuntimeError(f'链变量缺失: {", ".join(missing_chain)}（无前置用例产出该变量）')
    module = importlib.util.module_from_spec(
        importlib.util.spec_from_loader('uploaded_case', loader=None))
    exec(compile(rendered, script_path, 'exec'), module.__dict__)
    return module


def _invoke_user_script(run_func, page, client, cfg: dict):
    """按签名调用用户脚本入口（P4-L4 上下文注入）。

    单参 run(page) 原样兼容；多参按名注入：
    client（PlatformClient，可拉元素/自愈回写/回传）、run_id、case_id。
    """
    import inspect
    params = list(inspect.signature(run_func).parameters)
    if len(params) <= 1:
        return run_func(page)
    kwargs = {}
    if 'client' in params:
        kwargs['client'] = client
    if 'run_id' in params:
        kwargs['run_id'] = cfg.get('run_id')
    if 'case_id' in params:
        kwargs['case_id'] = cfg.get('case_id')
    return run_func(page, **kwargs)


def _execute_param_groups(cfg: dict, client: 'PlatformClient', browser, reporter,
                          origin_page, storage_state, script_path: str,
                          script_source: str, secrets: dict, data_sheet: list,
                          injected_vars: dict = None, export_session: bool = False,
                          chain_vars: dict = None, chain_generate: bool = False,
                          env_vars: dict = None) -> dict:
    """US-REUSE-02 数据驱动多组执行（.py 路径，数据表非空时接管单跑）。

    逐组流程：组标记行 → create_page 新页（AUTH 注入随行）→ goto host →
    内存渲染（先 _render_secrets 再 _render_params，组缺列 →「参数缺失」失败不启动）→
    exec 跑 run()（__vars 随新 module dict 重置，组内隔离）。组失败不中断其他组；
    终态 total=组数，passed/failed 按组计。
    #40：每组 exec 后、run() 前灌入 injected_vars；成功组的 __vars 按组序合并采集
    （同名后者覆盖）。#41：export_session 时取最近成功组的 context storage_state。
    """
    import importlib.util

    global _CURRENT_PAGE
    total = len(data_sheet)
    passed, failed = 0, 0
    extracted_vars = {}   # #40：成功组采集合并（同名后组覆盖）
    chain_vars = dict(chain_vars or {})  # #105：链级变量（前置组生成、后续组复用）
    exported_state = None  # #41：最近成功组的登录态（组页即用即弃，关闭前摘取）
    fail_screenshot = ''  # #116：首失败组截图文件名
    # 启用动作级步骤记录（find_element 代理，与单跑路径同口径）
    _set_active_reporter(reporter)
    _set_active_run_id(cfg.get('run_id'))
    # --screenshot-mode all：动作成功后截图挂步骤行（取 _CURRENT_PAGE 跟随组页）
    if cfg.get('screenshot_mode', 'failure') == 'all':
        _set_active_shotter(
            lambda label: capture_step_screenshot(
                _CURRENT_PAGE or origin_page, reporter.report_dir,
                step_name=label, run_id=cfg.get('run_id')))
    try:
        for i, group in enumerate(data_sheet, 1):
            reporter.add_step('group', f'第 {i} 组', f'开始（数据行 {group}）')
            group_page = create_page(browser,
                                     ignore_https_errors=bool(cfg.get('ignore_https_errors')),
                                     storage_state=storage_state,  # AUTH 注入随行
                                     viewport=cfg.get('viewport'))  # US-ENV-02 透传（多组同口径）
            _CURRENT_PAGE = group_page  # 截图/失败捕获的动态页锚点随行切换
            try:
                if cfg.get('host'):
                    group_page.goto(cfg['host'])
                # 内存渲染顺序契约：先 _render_secrets（缺失即组失败），再三域变量渲染
                rendered = _render_secrets(script_source, secrets)
                rendered, missing, missing_chain = render_variables(
                    rendered, group, chain_vars, chain_generate, env_vars)
                if missing:
                    raise RuntimeError(f'参数缺失: {", ".join(missing)}')
                if missing_chain:
                    raise RuntimeError(
                        f'链变量缺失: {", ".join(missing_chain)}（无前置用例产出该变量）')
                # __vars 重置：每组 exec 进新 module dict（脚本头部 __vars = {} 重新初始化）
                _reset_fault_failures()  # US-FAULT-01：失败继续计数随组隔离
                module = importlib.util.module_from_spec(
                    importlib.util.spec_from_loader('uploaded_case', loader=None))
                module.__dict__['__file__'] = script_path  # 与 compile 文件名同口径（__file__ 相对路径脚本可用）
                exec(compile(rendered, script_path, 'exec'), module.__dict__)
                _inject_extracted_vars(module, injected_vars)  # #40：模块初始化后、run() 前灌入
                _inject_skip_labels(module, group)  # #114：当前数据行跳过标签
                outcome = _invoke_user_script(module.run, group_page, client, cfg)
                if outcome is False:
                    raise AssertionError('脚本 run(page) 返回 False')
                # US-FAULT-01 AC-4：失败继续的步骤仍计入失败（组级终态翻转）
                continued = _fault_failures()
                if continued:
                    raise AssertionError(
                        f'{len(continued)} 个步骤失败已继续（{"、".join(continued)}）')
                passed += 1
                group_vars = _collect_extracted_vars(
                    getattr(module, '__vars', None), (secrets or {}).keys())
                extracted_vars.update(group_vars)
                # #105：提取标记可覆盖链变量（页面实际值优先，如后端重写用户名）
                for chain_key in list(chain_vars):
                    value = group_vars.get(chain_key)
                    if chain_key in group_vars and not _is_empty_chain_value(value):
                        chain_vars[chain_key] = value
                if export_session:
                    # #41：组页关闭前摘取登录态（最近成功组覆盖；异常静默不阻断）
                    try:
                        exported_state = group_page.context.storage_state()
                    except Exception as e:  # noqa: BLE001
                        logger.warning(f'第 {i} 组登录态导出失败（不影响主流程）: {e}')
                reporter.add_step('group', f'第 {i} 组', '通过')
            except Exception as e:  # noqa: BLE001 组内任意异常按该组失败收口，不中断后续组
                failed += 1
                reporter.add_step('group', f'第 {i} 组', _mask_sensitive(f'失败: {e}'))
                shot_name = _capture_and_register_failure(
                    page=group_page, html_gen=reporter, report_dir=reporter.report_dir,
                    run_id=cfg.get('run_id'),
                    step_name=f'case_{cfg.get("case_id")}_group_{i}',
                    error=e)
                fail_screenshot = fail_screenshot or shot_name  # #116：首张失败组截图
            finally:
                try:
                    group_page.context.close()  # 组页即用即弃（防多组场景 context 堆积）
                except Exception:  # noqa: BLE001
                    pass
                _CURRENT_PAGE = origin_page
    finally:
        _set_active_reporter(None)
        _set_active_shotter(None)
        _set_active_run_id(None)
    return {'total': total, 'passed': passed, 'failed': failed,
            'extracted_vars': extracted_vars, 'session_state': exported_state,
            'chain_vars': chain_vars, 'fail_screenshot': fail_screenshot}


def _first_failed_step(reporter):
    """步骤表中第一条失败行（result 以「失败」开头；关键字/脚本两条路径同口径）。"""
    for step in getattr(reporter, 'steps', []) or []:
        if str(step.get('result', '')).startswith('失败'):
            return step
    return None


def _classify_failure(last_error, failed_step) -> str:
    """US-SUITE-02：失败归入 locator/assert/timeout/other（blocked 由服务端判定）。

    结构化优先（异常类型），其次消息关键词；未知一律 other，不猜。
    """
    message = str(last_error) if last_error else ''
    if not message and failed_step:
        message = str(failed_step.get('result') or '')
    lowered = message.lower()
    error_name = type(last_error).__name__.lower() if last_error else ''
    # 定位失效优先于超时：Playwright 的 locator 等待超时本质是定位问题（Story 四类口径）
    if ('waiting for' in lowered or 'strict mode' in lowered or 'locator' in lowered
            or '定位' in message):
        return 'locator'
    if 'timeout' in error_name or 'timeout' in lowered or '超时' in message:
        return 'timeout'
    if (isinstance(last_error, AssertionError) or 'assertion' in lowered
            or '断言' in message or '返回 false' in lowered or '失败已继续' in message):
        return 'assert'
    return 'other'


def _build_error_info(reporter, last_error, fail_screenshot: str = '') -> dict:
    """失败时的结构化错误信息（服务端失败聚合数据面）；消息脱敏并截断 500 字。

    fail_screenshot（#116）：首失败截图文件名，服务端截图端点据此内联缩略图。
    """
    step = _first_failed_step(reporter)
    reason = _classify_failure(last_error, step)
    message = str(last_error) if last_error else ''
    if not message and step:
        message = str(step.get('result') or '')
    info = {'reason': reason, 'message': _mask_sensitive(message)[:500]}
    if step:
        info['failed_step'] = {
            'action': step.get('action') or '',
            'target': step.get('target') or '',
        }
    if fail_screenshot:
        info['fail_screenshot'] = fail_screenshot
    return info


def execute_platform_case(cfg: dict, client: 'PlatformClient') -> dict:
    """平台模式主流程（P4-L1 链路补全）：执行用例脚本 → 生成 HTML 报告 → 回传结果。

    脚本分派：.xlsx → 关键字驱动引擎；.py → 约定入口 run(page)（返回 True/dict 通过，
    抛异常失败，按 --retry 重试）。返回 {total, passed, failed}。
    """
    try:
        from public.html_runner import HTMLReportGenerator  # 包模式
    except ImportError:
        from html_runner import HTMLReportGenerator  # 脚本直跑模式

    script_path = cfg.get('script')
    reporter = HTMLReportGenerator(report_dir=str(Path(__file__).parent.parent / 'reports'),
                                   run_id=cfg.get('run_id'))  # US-VERIFY-01：步骤流落盘锚点
    # US-METRICS-03：中文口径「缓存 → 服务端映射端点 → 内置表」三级（断网不阻断报告）
    try:
        from public.step_labels import resolve_labels  # 包模式
    except ImportError:
        from step_labels import resolve_labels  # 脚本直跑模式
    reporter.set_labels(resolve_labels(
        cache_path=Path(__file__).parent.parent / '.step_labels_cache.json',
        fetcher=client.get_step_labels if client else None,
    ))
    total, passed, failed = 0, 0, 0
    # US-SUITE-02：用例耗时与失败信息（失败原因聚类数据面；旧服务端忽略新键）
    started_monotonic = time.monotonic()
    last_error = None
    fail_screenshot = ''      # #116：.py 路径首失败截图文件名
    xlsx_fail_screenshot = ''  # #116：xlsx 首条失败行截图文件名
    # #40/#41 编排上下文（pre_context.json 文件通道，服务端 _execute_task 拉起前写入；缺省 {}=零回归）
    pre_ctx = _load_pre_context(cfg.get('pre_context_file'))
    injected_vars = pre_ctx.get('injected_vars')
    pre_session_state = pre_ctx.get('pre_session_state')
    export_session = bool(pre_ctx.get('export_session_state'))
    # #105：链级变量（前置产出 → 主用例消费）；chain_generate 仅前置角色为真
    chain_vars = dict(pre_ctx.get('chain_vars') or {})
    chain_generate = bool(pre_ctx.get('chain_generate'))
    # #114：任务下发环境键值（{{env.x}}），缺省 {}（进程环境兜底）
    env_vars = pre_ctx.get('env_vars') if isinstance(pre_ctx.get('env_vars'), dict) else {}
    extracted_vars = {}    # #40：本 run 采集的提取变量（回传 payload 用）
    exported_state = None  # #41：本 run 导出的登录态（仅前置角色 export 标记且执行成功时）
    secrets_failed = False  # P9 fail-closed：敏感值拉取失败时禁止 extracted_vars 上行

    global _CURRENT_PAGE, _FILES_DIR
    _FILES_DIR = _derive_files_dir(script_path)  # US-RECORD-03：上传取件目录（项目 files/）
    _set_active_client(client)  # #112：断言自愈留痕通道（结束后清空）
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        # US-AUTH-02：登录态注入（B8 拉取内存注入，不落盘不打印，BR-7；拉取失败按未注入执行）
        # #41 优先级：前置链导出的登录态（pre_session_state）> AuthProfile 注入——
        # 前置导出是同环境当次链路的最新态；存在即覆盖/跳过 profile 拉取注入
        storage_state = None
        if pre_session_state:
            storage_state = pre_session_state
            logger.info('使用前置链导出的登录态注入（跳过 AuthProfile 拉取）')
        elif cfg.get('auth_profile_id') and client:
            try:
                storage_state = client.get_auth_storage_state(cfg['auth_profile_id'])
            except Exception as e:  # noqa: BLE001
                logger.warning(f'登录态拉取失败（按未注入执行）: {e}')
        page = create_page(browser, ignore_https_errors=bool(cfg.get('ignore_https_errors')),
                           storage_state=storage_state,  # US-ENV-01 透传 + US-AUTH-02 注入
                           viewport=cfg.get('viewport'))  # US-ENV-02 透传
        _CURRENT_PAGE = page  # US-RECORD-01：截图/失败捕获的动态页锚点（switch_tab 更新）
        try:
            # 登录态失效检测（BR-4/BR-8：仅注入后检测——未注入不做，D12 零扰动）
            auth_invalid = False
            if cfg.get('host'):
                page.goto(cfg['host'])
                if storage_state and _wait_login_redirect(page, cfg['host']):
                    auth_invalid = True
            if auth_invalid:
                # BR-8：任务按既有 failed 终态收口 + 原因标注「登录态失效」（不新增状态枚举）
                total, failed = 1, 1
                reporter.add_step('auth_inject', f'登录态 profile={cfg.get("auth_profile_id")}',
                                  f'失败: 登录态失效——首次导航被重定向回登录页（{page.url}）')
            elif script_path.endswith('.xlsx'):
                result = run_keyword_case(page, script_path, client,
                                          reporter=reporter, report_dir=reporter.report_dir,
                                          run_id=cfg.get('run_id'),
                                          screenshot_mode=cfg.get('screenshot_mode', 'failure'),
                                          injected_vars=injected_vars)  # #40 前置变量灌入关键字引擎
                total, passed, failed = result['total'], result['passed'], result['failed']
                xlsx_fail_screenshot = result.get('fail_screenshot') or ''
                # KeywordDriver.run 返回 results（{step, success, message, screenshot}）——映射进步骤表
                for r in result.get('results', []):
                    msg = r.get('message', '-')
                    # US-FAULT-01 补齐：失败行统一「失败」前缀（ok 派生与 HTML 红行都靠此前缀，
                    # 关键字消息原生以「{kw} 执行失败」起头，此前失败行不标红）
                    if not r.get('success', True) and not str(msg).startswith('失败'):
                        msg = f'失败: {msg}'
                    reporter.add_step(r['step'].get('keyword', '-'),
                                      r['step'].get('target', '-'),
                                      msg,
                                      screenshot=r.get('screenshot'))
                    # US-FAULT-01 补齐：失败行截图同步入底部「截图记录」专区（base64 内嵌，
                    # 报告单文件分发不丢图；.py 路径由 _capture_and_register_failure 兜底末态）
                    if not r.get('success', True) and r.get('screenshot'):
                        reporter.add_screenshot(
                            f"{r['step'].get('keyword', '-')} {r['step'].get('target', '-')}"
                            f"（Excel 第 {r['step'].get('row', '?')} 行）",
                            r['screenshot'], inline=True)
            else:
                # .py 脚本：约定入口 run(page)，按 --retry 重试
                # US-SECRET-01：拉取用例敏感值（Token 通道唯一出口，BR-3），供内存渲染占位符
                secrets = {}
                if client and cfg.get('case_id'):
                    try:
                        secrets = client.get_case_secrets(cfg['case_id'])
                    except Exception as e:  # noqa: BLE001 拉取失败按缺失处理（渲染时报敏感值缺失）
                        logger.warning(f'拉取用例敏感值失败（按缺失处理）: {e}')
                        secrets_failed = True  # P9 fail-closed：过滤集不可信，extracted_vars 禁止上行
                # US-REUSE-02：拉取用例数据表（空表/异常/非 list → 按空表走旧单跑路径）
                data_sheet = []
                if client and cfg.get('case_id'):
                    try:
                        data_sheet = client.get_case_data_sheet(cfg['case_id']) or []
                    except Exception as e:  # noqa: BLE001 拉取失败按空表处理（不阻断执行）
                        logger.warning(f'拉取用例数据表失败（按空表执行）: {e}')
                    if not isinstance(data_sheet, list):
                        data_sheet = []
                try:
                    script_source = Path(script_path).read_text(encoding='utf-8')
                except Exception as e:  # noqa: BLE001 读取失败按无占位处理（单跑路径 _load_py_script 报错收口）
                    logger.warning(f'脚本读取失败（按无参数占位处理）: {e}')
                    script_source = ''
                if '{{param.' in script_source and not data_sheet:
                    # 执行前校验（US-REUSE-02）：含参数占位但数据表为空 → 直接失败（不启动脚本）
                    total, failed = 1, 1
                    reporter.add_step('param_check', Path(script_path).name,
                                      '失败: 含参数占位但数据表为空（请在用例编辑对话框配置数据表）')
                elif data_sheet:
                    # US-REUSE-02：数据表非空 → 逐组执行（组失败不中断其他组，终态按组计）
                    group_result = _execute_param_groups(
                        cfg, client, browser, reporter, page, storage_state,
                        script_path, script_source, secrets, data_sheet,
                        injected_vars=injected_vars, export_session=export_session,
                        chain_vars=chain_vars, chain_generate=chain_generate,
                        env_vars=env_vars)
                    total = group_result['total']
                    passed = group_result['passed']
                    failed = group_result['failed']
                    # #116：首失败组截图优先于末态兜底图
                    fail_screenshot = group_result.get('fail_screenshot') or fail_screenshot
                    extracted_vars = group_result.get('extracted_vars') or {}
                    exported_state = group_result.get('session_state')
                    chain_vars = group_result.get('chain_vars') or chain_vars
                else:
                    # 旧单跑路径（data_sheet 空）
                    total = 1
                    attempts = max(int(cfg.get('retry', 1)), 1)
                    last_error = ''
                    # 启用动作级步骤记录（find_element 代理）；xlsx 分支不启用（引擎自记录）
                    _set_active_reporter(reporter)
                    _set_active_run_id(cfg.get('run_id'))
                    # --screenshot-mode all：动作成功后截图挂步骤行（失败截图仍走底部专区）
                    # US-RECORD-01：截图取 _CURRENT_PAGE（switch_tab 后跟随当前 tab，防闭包滞后）
                    if cfg.get('screenshot_mode', 'failure') == 'all':
                        _set_active_shotter(
                            lambda label: capture_step_screenshot(
                                _CURRENT_PAGE or page, reporter.report_dir,
                                step_name=label, run_id=cfg.get('run_id')))
                    try:
                        for attempt in range(1, attempts + 1):
                            try:
                                module = _load_py_script(
                                    script_path, secrets, chain_vars=chain_vars,
                                    chain_generate=chain_generate, env_vars=env_vars)
                                # #40：前置变量灌入（模块级 __vars 初始化后、run() 前）
                                _inject_extracted_vars(module, injected_vars)
                                _inject_skip_labels(module, {})  # #114：单跑无数据行 → 空跳过集
                                outcome = _invoke_user_script(
                                    module.run, page, client, cfg)
                                if outcome is False:
                                    raise AssertionError('脚本 run(page) 返回 False')
                                # US-FAULT-01 AC-4：失败继续的步骤仍计入失败（终态翻转，
                                # 走既有失败分支 → 用例级重试分层外扩 BR-5）
                                continued = _fault_failures()
                                if continued:
                                    raise AssertionError(
                                        f'{len(continued)} 个步骤失败已继续（{"、".join(continued)}）')
                                passed = 1
                                # #40：run() 成功后采集模块 __vars（secrets 键/不可序列化值已剔）
                                extracted_vars = _collect_extracted_vars(
                                    getattr(module, '__vars', None), (secrets or {}).keys())
                                reporter.add_step('execute_script', Path(script_path).name,
                                                  f'通过（第 {attempt} 次尝试）')
                                break
                            except Exception as e:  # noqa: BLE001 用户脚本任意异常都算失败
                                last_error = e  # 保留异常对象（截图 label 需取类型名）
                                reporter.add_step('execute_script', Path(script_path).name,
                                                  _mask_sensitive(f'失败（第 {attempt}/{attempts} 次）: {e}'))
                    finally:
                        _set_active_reporter(None)
                        _set_active_shotter(None)
                        _set_active_run_id(None)
                    if not passed:
                        failed = 1
                        logger.error(f'脚本执行最终失败: {_mask_sensitive(last_error)}')
                        # 1.10.2：最终失败统一经 helper 截图注册（AssertionError/TimeoutError/任意异常）
                        # US-RECORD-01：截图取 _CURRENT_PAGE（switch_tab 后的当前 tab）
                        # #116：分组路径已有更早失败截图时不重复截末态图
                        if not fail_screenshot:
                            fail_screenshot = _capture_and_register_failure(
                                page=_CURRENT_PAGE or page, html_gen=reporter,
                                report_dir=reporter.report_dir,
                                run_id=cfg.get('run_id'),
                                step_name=f'case_{cfg.get("case_id")}',
                                error=last_error)
            # #41 登录态导出：仅前置角色（export_session_state 标记）且执行成功才摘取凭证
            # （参数组路径已在组内摘取最近成功组，此处兜底单跑 .py / xlsx 路径的主页 context）
            if export_session and exported_state is None and total > 0 and failed == 0:
                try:
                    exported_state = page.context.storage_state()
                except Exception as e:  # noqa: BLE001
                    logger.warning(f'登录态导出失败（不影响主流程）: {e}')
        finally:
            _CURRENT_PAGE = None  # 终态清空动态页锚点
            _set_active_client(None)  # #112：断言自愈留痕通道随执行结束清空
            browser.close()

    report_path = reporter.generate(f'case_{cfg.get("case_id")}', total, passed, failed)
    html_content = Path(report_path).read_text(encoding='utf-8')

    run_id = cfg.get('run_id')
    if run_id:
        payload = {
            'total': total, 'passed': passed, 'failed': failed,
            'html_content': html_content,
            # US-SUITE-02：耗时与结构化失败信息（旧服务端忽略，向后兼容）
            'duration_ms': int((time.monotonic() - started_monotonic) * 1000),
        }
        if failed:
            # #116：首失败截图随 error_info 上库（xlsx 首失败行优先于 .py 末态兜底图）
            payload['error_info'] = _build_error_info(
                reporter, last_error, xlsx_fail_screenshot or fail_screenshot)
        if extracted_vars:
            if secrets_failed:
                # P9 fail-closed：过滤集为空会放行与 secrets 同名的变量（凭证泄漏面），禁止上行
                logger.warning('敏感值拉取失败，变量回传已跳过（防过滤集为空泄漏）')
            else:
                payload['extracted_vars'] = extracted_vars  # #40 提取变量上行（空表不带，零回归）
        # #105：链级变量上行（前置生成值 → 服务端 chain_vars → 主用例注入）；提取标记可覆盖，
        # 但空值不覆盖原值、空值不入载荷（2026-10-24 拍板）
        if chain_vars and not secrets_failed:
            payload['chain_vars'] = {
                key: (value if _is_empty_chain_value(extracted_vars.get(key))
                      else extracted_vars[key])
                for key, value in chain_vars.items() if not _is_empty_chain_value(value)}
        if exported_state:
            payload['session_state'] = exported_state  # #41 登录态导出上行（仅前置角色）
        client.report_result(run_id, payload)
        print(f'结果已回传: run_id={run_id} total={total} passed={passed} failed={failed}')
    else:
        print('警告：未提供 --run-id，结果未回传')
    return {'total': total, 'passed': passed, 'failed': failed}


if __name__ == '__main__':
    # 关键：用户脚本/关键字引擎会 `from tools import ...`，Python 会把本文件以 'tools'
    # 名义二次导入为一个新模块实例，导致 _ACTIVE_REPORTER / _ACTIVE_SHOTTER 等运行时
    # 上下文分裂（报告记录、截图注册静默丢失）。把 __main__ 注册为 'tools' 让各方拿到
    # 同一实例。（平台执行即 `python public/tools.py ...` 脚本直跑模式）
    sys.modules.setdefault('tools', sys.modules['__main__'])

    args = parse_args()
    kw_file = args.keyword_file or load_config().get('keyword_file')

    # 关键字驱动模式：--local 不连平台也允许（target 用原始定位符）
    if kw_file:
        cfg = get_config()
        client = None
        if not cfg.get('local'):
            if not cfg.get('server') or not cfg.get('token'):
                print('错误：--server 和 --token 必须提供（或 client_config.json 中配置）')
                sys.exit(1)
            client = PlatformClient(cfg['server'], cfg['token'])
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = create_page(browser, ignore_https_errors=bool(cfg.get('ignore_https_errors')),  # US-ENV-01 透传（关键字直跑分支同口径）
                               viewport=cfg.get('viewport'))  # US-ENV-02 透传（同口径）
            if cfg.get('host'):
                page.goto(cfg['host'])
            # 直跑分支补截图上下文（BUG-022）：screenshot 关键字需要 report_dir，
            # 落盘 <客户端根>/reports/screenshots/（与 .py 直跑截图助手同一口径）；
            # 同时把 config 里的 screenshot_mode 传下去（原来漏传恒为 failure）
            local_report_dir = DEFAULT_REPORT_DIR
            result = run_keyword_case(page, kw_file, client,
                                      report_dir=local_report_dir,
                                      screenshot_mode=cfg.get('screenshot_mode', 'failure'),
                                      injected_vars=_load_pre_context(
                                          cfg.get('pre_context_file')).get('injected_vars'))  # #40 同口径注入
            browser.close()
        print(f"关键字用例执行完成: total={result['total']} passed={result['passed']} failed={result['failed']}")
        sys.exit(0 if result['failed'] == 0 else 1)

    cfg = get_config()
    if cfg.get('local'):
        print('本地调试模式：不连接平台')
        sys.exit(0)

    if not cfg.get('server') or not cfg.get('token'):
        print('错误：--server 和 --token 必须提供（或 client_config.json 中配置）')
        sys.exit(1)

    print(f'服务器: {cfg["server"]}')
    print(f'用例 ID: {cfg["case_id"]}')
    print(f'目标环境: {cfg["host"]}')

    if not cfg.get('script'):
        # 未下发脚本：无可执行内容（用例未上传脚本时平台会提前告警）
        print('警告：未提供 --script，无可执行内容')
        sys.exit(1)

    client = PlatformClient(cfg['server'], cfg['token'])
    summary = execute_platform_case(cfg, client)
    print(f"用例执行完成: total={summary['total']} passed={summary['passed']} failed={summary['failed']}")
    sys.exit(0 if summary['failed'] == 0 else 1)
