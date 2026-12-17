"""Read-only source projections; source business records stay in their own systems."""

import hashlib
import json
import os
from urllib.parse import urlsplit

from django.core.cache import cache
from django.utils import timezone
from requests import RequestException
from redis.exceptions import RedisError

from apps.core.utils.platform import auth_required, resolve_project
from . import services
from .documents import present, revision_data
from .project_policy import project_policy
from .resources import reply


class SourceMoved(Exception):
    pass


class CaseNotLinked(Exception):
    pass


def document_entry(request):
    if (err := auth_required(request)) is not None:
        return err
    if request.method != "GET":
        return reply(status=405, message="入口接口仅支持读取")
    url = os.environ.get("QUALITY_TDSP_WEB_URL", "").strip()
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or any(ch in url for ch in "\\?#") or any(ch.isspace() or ord(ch) < 32 for ch in url)
            or parsed.port == 0
        ):
            url = None
    except ValueError:
        url = None
    response = reply({"url": url})
    response["Cache-Control"] = "private, no-store"
    return response


def configuration(project, source):
    mapping = json.loads(os.environ.get("QUALITY_SOURCE_MAP", "{}")).get(str(project.pk), {})
    remote = services.source_integer(mapping.get(source))
    base = os.environ.get(f"QUALITY_{source.upper()}_URL", "").rstrip("/")
    parsed = urlsplit(base)
    if remote <= 0 or parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("invalid integration configuration")
    token = os.environ.get("QUALITY_ZENTAO_TOKEN", "") if source == "zentao" else ""
    if source == 'zentao' and not token.strip():
        raise ValueError('missing source token')
    return remote, base, token


def record_source_status(source, kind, **fields):
    try:
        cache.set(f'quality-source-status:{source}:{kind}',
                  {'at': timezone.now().isoformat(), **fields}, 86400)
    except RedisError:
        pass


def source_failure(source, status, category, message):
    record_source_status(source, 'error', category=category, hint=message)
    return reply(status=status, message=message)


def cached_read(identity, read):
    key = "quality-source:" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    result = cache.get(key)
    if result is not None:
        return result, True
    if not cache.add(key + ":loading", True, 15):
        raise BlockingIOError()
    try:
        result = {"data": read(), "fetched_at": timezone.now().isoformat()}
        cache.set(key, result, 30)
        return result, False
    finally:
        cache.delete(key + ":loading")


def positive_param(request, name, default, maximum):
    values = request.GET.getlist(name)
    if not values:
        return default
    if len(values) != 1 or not values[0].isascii() or not values[0].isdecimal():
        raise ValueError()
    value = int(values[0])
    if not 0 < value <= maximum:
        raise ValueError()
    return value


def zentao_case_id(record, seen):
    identifier = record.get("id") if isinstance(record, dict) else None
    linked = isinstance(identifier, str) and identifier.startswith("case_")
    if linked:
        pk = services.source_integer(identifier.removeprefix("case_"))
        if services.source_integer(record.get("case")) != pk or services.source_integer(record.get("caseID", pk)) != pk:
            raise ValueError()
        record = {**record, "id": pk}
    return services.source_row_id(record, "title", seen), linked


def projection(source, raw, remote, page):
    if source == "tdsp":
        if not isinstance(raw, dict) or raw.get("code") != 0 or not isinstance(raw.get("data"), list):
            raise ValueError()
        if len(raw["data"]) > 5000:
            raise services.SourceLimitExceeded("阶段文档超过 5000 条，请在文档助手中按阶段拆分后重试")
        records, total = raw["data"], len(raw["data"])
    else:
        if not isinstance(raw, dict) or not isinstance(raw.get("cases"), list):
            raise ValueError()
        total = services.source_integer(raw.get("total"))
        records = [item for item in raw["cases"] if not (isinstance(item, dict) and item.get("isScene") is True)]
        if total < 0 or len(records) != min(25, max(0, total - (page - 1) * 25)):
            raise ValueError()
        if "page" in raw and services.source_integer(raw["page"]) != page:
            raise ValueError()
    seen, rows = set(), []
    for record in records:
        pk, linked = (services.source_row_id(record, "name", seen), False) if source == "tdsp" else zentao_case_id(record, seen)
        seen.add(pk)
        owner = record.get("stageId" if source == "tdsp" else "project")
        if owner is not None and services.source_integer(owner) not in ({remote, 0} if linked else {remote}):
            raise ValueError()
        row = {"id": pk, "source_ref": f"{source}:{remote}:{pk}",
               "status": str(record.get("status") or "未提供"),
               "updated_at": record.get("updatedAt") or record.get("lastEditedDate")}
        if source == "tdsp":
            row.update(title=record["name"], category=str(record.get("documentTypeName") or "文档助手"),
                       content="\n".join(f"{label}: {record[key]}" for key, label in (
                           ("fileNumber", "文档编号"), ("currentVersionLabel", "版本"), ("templateName", "模板")) if record.get(key)))
        else:
            steps = record.get("steps")
            if steps is not None and not isinstance(steps, (dict, list)):
                raise ValueError()
            row.update(name=record["title"], priority=str(record.get("pri") or "未提供"), steps=steps)
        rows.append(row)
    return {"results": rows, "total": total}


def zentao_page(base, remote, token, page):
    return services.fetch(f"{base}/projects/{remote}/testcases", headers={"Token": token},
                          params={"page": page, "limit": 25, "order": "id_asc"})


def zentao_case(base, remote, token, page, pk):
    raw = zentao_page(base, remote, token, page)
    rows = projection("zentao", raw, remote, page)["results"]
    records = (item for item in raw["cases"] if item.get("isScene") is not True)
    for row, record in zip(rows, records):
        if row["id"] == pk:
            if row["steps"] is not None:
                return row
            version = services.source_integer(record.get("version"))
            product = services.source_integer(record.get("product"))
            if version <= 0 or product < 0:
                raise ValueError()
            detail = services.fetch(f"{base}/testcases/{pk}", headers={"Token": token}, params={"version": version})
            if (not isinstance(detail, dict) or services.source_integer(detail.get("id")) != pk
                    or services.source_integer(detail.get("product")) != product or not isinstance(detail.get("steps"), list)
                    or ("currentVersion" in detail and services.source_integer(detail["currentVersion"]) != version)
                    or detail.get("deleted") is True):
                raise ValueError()
            return {**row, "steps": detail["steps"]}
    raise CaseNotLinked()


def integration(request, project_id, source, pk=None):
    if (err := auth_required(request)) is not None:
        return err
    project = resolve_project(request.user, project_id)
    if project is None or source not in {"tdsp", "zentao"}:
        return reply(status=404, message="来源不存在")
    if request.method != "GET":
        return reply(status=405, message="聚合接口仅支持读取，业务操作请前往原系统")
    if project_policy(project)[0]:
        return reply(status=403, message="受控项目仅展示目录")
    try:
        page = positive_param(request, "page", 1, 100000)
        if (pk is None or source != "tdsp") and "revision" in request.GET:
            raise ValueError()
        revision = positive_param(request, "revision", None, 2**53 - 1) if pk is not None and source == "tdsp" else None
    except ValueError:
        return reply(status=400, message="页码或修订编号无效")
    try:
        remote, base, token = configuration(project, source)
    except (ValueError, TypeError, AttributeError):
        return source_failure(source, 409, 'configuration', '请检查来源服务地址、项目映射与所需凭据')
    try:
        def read():
            if pk is not None and source == "zentao":
                return zentao_case(base, remote, token, page, pk)
            if pk is not None:
                raw = services.fetch(f"{base}/api/documents/{pk}", params={"revisionId": revision} if revision else {})
                data = revision_data(raw, str(remote), str(pk))
                if data is None or (revision and data["selectedRevisionId"] != revision):
                    raise SourceMoved()
                return present(data, False)
            if source == "tdsp":
                raw = services.fetch(f"{base}/api/stages/{remote}/documents")
            else:
                raw = zentao_page(base, remote, token, page)
            return projection(source, raw, remote, page)
        result, cached = cached_read([project.pk, request.user.pk, source, remote, base, token,
                                      pk, revision, page if source == "zentao" else None], read)
        data = dict(result["data"])
        if pk is None:
            if source == "tdsp":
                query = request.GET.get("q", "").strip()[:200].casefold()
                rows = [r for r in data["results"] if not query or query in " ".join(str(r[k]) for k in ("title", "category", "content", "source_ref")).casefold()]
                data.update(results=rows[(page - 1) * 25:page * 25], total=len(rows))
            data.update(page_size=25, editable=False)
        data.update(fetched_at=result["fetched_at"], cached=cached)
        record_source_status(source, 'success', fetched_at=result['fetched_at'], cached=cached)
        response = reply(data)
        response["Cache-Control"] = "private, no-store"
        return response
    except BlockingIOError:
        response = source_failure(source, 503, 'busy', '来源数据正在读取，请稍后重试')
        response["Retry-After"] = "2"
        return response
    except services.SourceLimitExceeded as exc:
        return source_failure(source, 502, 'size_limit', str(exc))
    except SourceMoved:
        return source_failure(source, 404, 'ownership', '文档归属或修订已变更，请刷新目录')
    except CaseNotLinked:
        return source_failure(source, 404, 'ownership', '当前页找不到该禅道用例，请刷新列表')
    except RedisError:
        return reply(status=503, message='只读缓存不可用，请联系平台运维检查 Redis')
    except (ValueError, KeyError, TypeError, RequestException) as exc:
        if str(exc) in {'上游返回 HTTP 401', '上游返回 HTTP 403'}:
            category, reason = 'permission', '请检查来源凭据和项目读取权限'
        elif isinstance(exc, RequestException):
            category, reason = 'connection', '来源连接失败，请检查地址、网络与超时'
        elif str(exc).startswith('上游返回 HTTP '):
            category, reason = 'upstream_http', '来源服务返回异常状态，请检查接口路径与原系统服务状态'
        else:
            category, reason = 'contract', '请检查来源响应格式、数据规模与项目归属'
        return source_failure(source, 502, category, reason)
