"""接入配置自检：把散落在环境变量里的门禁集中展示，避免只返回 400/409/503。"""

import json
import os
import shutil
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from apps.core.accounts import is_supervisor
from apps.core.ai_service.models import AIProviderConfig
from apps.core.utils.response import api_response
from apps.ui_auto.models import TestReport


def _json_env(key):
    raw = os.environ.get(key, "").strip()
    if not raw:
        return None, "未配置"
    try:
        value = json.loads(raw)
    except ValueError:
        return None, "不是有效 JSON"
    return value, ""


def _item(key, label, ok, detail, hint="", level=None):
    return {
        "key": key,
        "label": label,
        "ok": bool(ok),
        "level": level or ("ok" if ok else "error"),
        "detail": detail,
        "hint": hint,
    }


def _need_env(key, label, hint):
    value = os.environ.get(key, "").strip()
    return _item(key, label, bool(value), "已配置" if value else "未配置", hint)


@csrf_exempt
def config_health(request):
    if request.method != "GET":
        return JsonResponse(api_response(code=405, message="仅支持读取"), status=405)
    if not request.user.is_authenticated or not is_supervisor(request.user):
        return JsonResponse(api_response(code=403, message="仅测试主管可查看接入状态"), status=403)

    items = []
    targets, target_error = _json_env("QUALITY_HTTP_TARGETS")
    if target_error:
        items.append(_item("QUALITY_HTTP_TARGETS", "接口测试目标白名单", False, target_error,
                           "配置形如 {\"项目ID\":{\"https://host/path\":[\"GET\"]}}"))
    else:
        from apps.api_test.runner import check_target

        count = 0
        try:
            for project_id, urls in targets.items():
                for url, methods in urls.items():
                    if not isinstance(methods, list):
                        raise ValueError
                    for method in methods:
                        check_target(project_id, url, method)
                        count += 1
        except (AttributeError, ValueError, TypeError):
            count = 0
        items.append(_item("QUALITY_HTTP_TARGETS", "接口测试目标白名单", count > 0,
                           f"已授权 {count} 个方法" if count else "未授权任何目标",
                           "接口/性能/契约执行前必须在此授权完整地址与方法"))

    source_map, source_error = _json_env("QUALITY_SOURCE_MAP")
    if source_error:
        items.append(_item("QUALITY_SOURCE_MAP", "禅道 / TDSP 项目映射", False, source_error,
                           "配置形如 {\"项目ID\":{\"zentao\":9,\"tdsp\":4}}"))
    else:
        count = len(source_map) if isinstance(source_map, dict) else 0
        items.append(_item("QUALITY_SOURCE_MAP", "禅道 / TDSP 项目映射", count > 0,
                           f"已映射 {count} 个项目" if count else "未映射项目",
                           "未映射时禅道/文档助手页面只能展示未配置提示"))

    approvals, approval_error = _json_env("QUALITY_DELIVERY_APPROVALS")
    if approval_error:
        items.append(_item("QUALITY_DELIVERY_APPROVALS", "应用测试环境审批", False, approval_error,
                           "配置仓库、目标环境与凭据环境变量名；不要在此写明文密钥"))
    else:
        count = len(approvals) if isinstance(approvals, dict) else 0
        items.append(_item("QUALITY_DELIVERY_APPROVALS", "应用测试环境审批", count > 0,
                           f"已批准 {count} 个项目" if count else "未批准任何项目",
                           "未配置时送测单无法触发 GitLab 或登记共享环境"))

    for key, label, hint in (
        ("QUALITY_TDSP_URL", "文档助手服务地址", "服务端读取 TDSP 文档/修订"),
        ("QUALITY_TDSP_WEB_URL", "文档助手浏览器入口", "用户浏览器打开原系统"),
        ("QUALITY_ZENTAO_URL", "禅道 API 地址", "只读聚合禅道用例"),
        ("QUALITY_ZENTAO_TOKEN", "禅道 API 令牌", "令牌只在服务端注入，不进入仓库"),
        ("QUALITY_RELEASE_ROOT", "前端预发布目录", "前端静态发布与回滚的持久目录"),
    ):
        items.append(_need_env(key, label, hint))

    config = AIProviderConfig.objects.first()
    provider = config.current_provider if config else ""
    if provider == "ollama":
        ai_ok = bool(config and config.model or os.environ.get("AI_OLLAMA_MODEL"))
        ai_detail = f"Ollama · {config.model if config else '未保存模型'}"
        ai_hint = "确保 Ollama 服务可访问；未配置模型时 AI 页面只提供本地规则检查"
    elif provider == "openai_compat":
        ai_ok = bool(os.environ.get("AI_ONLINE_API_KEY"))
        ai_detail = f"在线模型 · {config.model if config else '未保存模型'}"
        ai_hint = "在线模型密钥只在服务端环境变量中配置"
    else:
        ai_ok = False
        ai_detail = "未选择 Provider"
        ai_hint = "在系统设置 → AI Provider 中选择模型"
    items.append(_item("AI_PROVIDER", "AI 服务", ai_ok, ai_detail, ai_hint,
                       level="ok" if ai_ok else "warn"))

    from apps.ui_auto.services import redis_runtime

    redis_ok = bool(settings.REDIS_URL) and redis_runtime.is_available(refresh=True)
    redis_detail = "未配置"
    if settings.REDIS_URL:
        redis_detail = "连接正常" if redis_ok else "已配置，连接失败"
    items.append(_item("REDIS_URL", "执行队列 / 实时通道", redis_ok, redis_detail,
                       "请联系平台运维检查 Redis 服务、网络与凭据，恢复后刷新此页"))

    from django.core.cache import cache
    from redis.exceptions import RedisError

    shared = settings.CACHES['default']['BACKEND'].endswith('.RedisCache')
    for source in ('zentao', 'tdsp'):
        prefix = f'quality-source-status:{source}:'
        detail = ['共享 Redis' if shared else '进程内缓存']
        level = 'ok' if shared else 'warn'
        try:
            entries = cache.get_many([prefix + 'success', prefix + 'error'])
            success, error = entries.get(prefix + 'success'), entries.get(prefix + 'error')
            if success:
                state = '缓存命中' if success['cached'] else '读取上游'
                detail.append(f"最近成功 {success['at']}（{state}），上游读取于 {success['fetched_at']}")
            if error:
                detail.append(f"最近错误 {error['at']} [{error['category']}] {error['hint']}")
                if not success or error['at'] > success['at']:
                    level = 'error'
            if not entries:
                detail.append('近 24 小时无读取记录')
        except RedisError:
            level = 'error'
            detail.append('共享缓存不可用，请检查 Redis 连通性与凭据')
        items.append(_item(f'{source.upper()}_CACHE', f'{source} 只读缓存', level == 'ok',
                           ' · '.join(detail), '多进程部署需配置 REDIS_URL；数据缓存 30 秒，诊断记录保留 24 小时',
                           level=level))

    dist = Path(settings.FRONTEND_DIST)
    items.append(_item("FRONTEND_DIST", "前端构建产物", (dist / "index.html").is_file(),
                       str(dist), "前端预发布需要先执行 npm run build"))

    runtime = Path(settings.BASE_DIR) / "client_runtime" / "public" / "tools.py"
    items.append(_item("CLIENT_RUNTIME", "UI 自动化客户端", runtime.is_file(), str(runtime.parent),
                       "本地执行/录制依赖该目录与 Playwright"))

    # 运行时状态：执行队列积压与近 24 小时失败规模，帮助定位“平台是否在运转”。
    now = timezone.now()
    queued = TestReport.objects.filter(status__in=("queued", "running")).count()
    stale = TestReport.objects.filter(
        status="running", started_at__lt=now - timedelta(hours=1)
    ).count()
    items.append(_item(
        "EXECUTION_BACKLOG", "UI 执行队列",
        queued == 0 or stale == 0,
        f"排队/执行中 {queued} 条" + (f"，其中 {stale} 条已运行超过 1 小时" if stale else ""),
        "积压或长时间运行通常意味着执行端离线、Token 失效或浏览器环境异常",
        level="warn" if queued or stale else "ok",
    ))
    failed_24h = TestReport.objects.filter(
        finished_at__gte=now - timedelta(hours=24), status__in=("failed", "timeout")
    ).count()
    items.append(_item(
        "RECENT_FAILURES", "近 24 小时执行失败",
        failed_24h < 5,
        f"{failed_24h} 条失败/超时",
        "失败集中出现时请检查被测环境、登录态或脚本定位",
        level="warn" if failed_24h >= 5 else "ok",
    ))

    node = shutil.which("node")
    pm_engine = Path(settings.BASE_DIR) / "apps" / "test_mgmt" / "pm_engine" / "domain.cjs"
    items.append(_item(
        "PM_ENGINE", "项目管理领域引擎",
        bool(node) and pm_engine.is_file(),
        f"Node: {node or '未找到'} · 引擎: {'存在' if pm_engine.is_file() else '缺失'}",
        "项目命令依赖 Node 子进程；缺失时项目管理只能只读",
        level="ok" if node and pm_engine.is_file() else "error",
    ))

    errors = sum(item["level"] == "error" and not item["ok"] for item in items)
    warns = sum(item["level"] == "warn" for item in items)
    return JsonResponse(api_response(data={
        "items": items,
        "summary": {"total": len(items), "errors": errors, "warnings": warns},
    }))
