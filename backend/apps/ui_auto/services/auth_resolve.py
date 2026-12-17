"""登录态解析服务：明确匿名 → 用例覆盖 → 集覆盖 → 环境默认 → 自然匿名。

① 作用域=按环境匹配（环境默认而非全局唯一）；
② auth_mode=anonymous 直接返回 None，屏蔽用例、测试集、环境默认及前置导出状态；
③ 用例覆盖（TestCase.auth_profile，host 匹配才生效）→ 集覆盖（Suite.auth_profile）
   → 环境默认（host 匹配+is_default）→ 均无则不注入；
④ profile + NULL（档案已删除）不拦截继承回退，保持原有 SET_NULL 语义。
"""


def _norm_host(host: str) -> str:
    """host 规范化（去尾斜杠 + 小写）：环境匹配比较基准（'.../' 与 '...' 同值）。"""
    return (host or '').strip().rstrip('/').lower()


def resolve_auth_profile(case=None, host: str = None, project=None, suite_profile=None):
    """解析本次应注入的 AuthProfile；无匹配返回 None（不注入按现状执行）。

    case：TestCase（anonymous 优先；指定覆盖优先；临时用例复制会话策略）。
    host：本次执行/录制目标环境（match 基准）。
    project：环境默认查询域（case 为空时必填）。
    suite_profile：US-SUITE-01 集级登录态——插在用例覆盖与环境默认之间（BR-4）。
    """
    if case is not None and getattr(case, 'auth_mode', 'inherit') == 'anonymous':
        return None

    target = _norm_host(host)
    if not target:
        return None

    # ① 用例覆盖（host 匹配才生效——跨环境 cookie 域无效不注入，边界 5）
    profile = getattr(case, 'auth_profile', None) if case is not None else None
    if profile is not None and _norm_host(profile.host) == target:
        return profile

    # ② 集级覆盖（US-SUITE-01 BR-4：TestCase.auth_profile > Suite.auth_profile）
    if suite_profile is not None and _norm_host(suite_profile.host) == target:
        return suite_profile

    # ③ 环境默认（host 匹配 + 项目显式标记；库中 host 可能带尾斜杠，归一比对）
    if project is None and case is not None:
        project = case.project
    if project is not None:
        from apps.ui_auto.models import AuthProfile
        for p in AuthProfile.objects.filter(project=project, is_default=True):
            if _norm_host(p.host) == target:
                return p
    return None


def resolve_session_auth_profile(session, host=None):
    """解析录制会话登录态；anonymous 同时屏蔽绑定用例和环境默认。"""
    mode = getattr(session, 'auth_mode', 'inherit')
    if mode == 'anonymous':
        return None
    target_host = session.host if host is None else host
    profile = session.auth_profile
    if profile is not None and _norm_host(profile.host) == _norm_host(target_host):
        return profile
    return resolve_auth_profile(
        case=session.bound_case, host=target_host, project=session.project)
