"""SPA 托管视图（生产部署）：以 Django 直接服务 frontend/dist。

路由形态（config/urls.py 末尾 catch-all，白名单放行 api/admin/static 之后）：
- 请求路径在 dist 中存在对应文件（/assets/*、/favicon.svg 等）→ 直接返回文件
- 其余（/login、/ui-auto/* 等前端路由）→ 返回 dist/index.html（SPA 客户端路由接管）
- dist 不存在（未构建）→ 503 明确提示（不静默 404，部署排障直观）
"""
import mimetypes
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, HttpResponse


def spa_view(request, path: str = ''):
    dist = Path(settings.FRONTEND_DIST)
    index = dist / 'index.html'
    if not index.is_file():
        return HttpResponse(
            '前端产物未构建（frontend/dist/index.html 不存在）——请先执行 npm run build',
            status=503, content_type='text/plain; charset=utf-8')

    candidate = (dist / path).resolve() if path else None
    if candidate and candidate.is_file() and candidate.is_relative_to(dist.resolve()):
        content_type = mimetypes.guess_type(candidate.name)[0] or 'application/octet-stream'
        return FileResponse(open(candidate, 'rb'), content_type=content_type)

    return FileResponse(open(index, 'rb'), content_type='text/html')
