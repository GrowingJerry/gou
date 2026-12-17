"""Project-scoped TDSP revision access through the platform session."""

import json
import os

from requests import RequestException

from apps.core.utils.platform import auth_required, resolve_project
from .project_policy import project_policy
from .resources import reply, scoped
from .services import SourceLimitExceeded, fetch


def revision_data(response, stage, doc):
    if not isinstance(response, dict) or response.get("code") != 0:
        raise ValueError("文档助手返回错误")
    data = response.get("data")
    if not isinstance(data, dict) or not all(isinstance(data.get(k), dict) for k in ("stage", "document")):
        raise ValueError("文档助手返回格式错误")
    if str(data["stage"]["id"]) != stage or str(data["document"]["id"]) != doc:
        return None
    return data


def present(data, writable):
    for key in ("fields", "revisions"):
        if not isinstance(data.get(key, []), list) or not all(isinstance(item, dict) for item in data.get(key, [])):
            raise ValueError("文档助手返回格式错误")
    if type(data.get("selectedRevisionId")) is not int or not isinstance(data["document"].get("name"), str):
        raise ValueError("文档助手返回格式错误")
    return {
        "fields": [
            {"label": item.get("label") or item.get("elementName") or item.get("elementKey"),
             "value": item.get("resolvedValue", item.get("value"))}
            for item in data.get("fields", [])
            if item.get("elementCode") in {"TEXT_SINGLE", "TEXT_MULTI", "DATE", "TABLE"}
        ],
        "revisions": [
            {"id": r["id"], "label": r.get("versionLabel") or str(r["id"])}
            for r in data.get("revisions", [])
        ],
        "selected": data["selectedRevisionId"],
        "latest": data.get("latestRevisionId"),
        "can_append": writable,
        "name": data["document"]["name"],
    }


def document(request, project_id, pk):
    if (err := auth_required(request)) is not None:
        return err
    project = resolve_project(request.user, project_id)
    if not project:
        return reply(status=404, message="项目不存在")
    if request.method != "GET":
        return reply(status=405, message="不支持此操作")
    if project_policy(project)[0]:
        return reply(status=403, message="受控项目仅展示目录")
    article = scoped("knowledge", project, request.user).filter(pk=pk).first()
    if not article or not article.source_ref.startswith("tdsp:"):
        return reply(status=404, message="未关联文档助手")
    try:
        _, stage, doc = article.source_ref.split(":")
        mapping = json.loads(os.environ.get("QUALITY_SOURCE_MAP", "{}")).get(str(project.pk), {})
        base = os.environ.get("QUALITY_TDSP_URL", "").rstrip("/")
        if not base or str(mapping.get("tdsp")) != stage:
            return reply(status=409, message="文档对应的项目映射已变更")
        url = f"{base}/api/documents/{int(doc)}"
        revisions = request.GET.getlist("revision")
        if revisions and (len(revisions) != 1 or not revisions[0].isascii()
                          or not revisions[0].isdecimal() or int(revisions[0]) <= 0):
            return reply(status=400, message="修订编号无效")
        params = {"revisionId": int(revisions[0])} if revisions else {}
        data = revision_data(fetch(url, params=params), stage, doc)
        if data is None or (params and data["selectedRevisionId"] != params["revisionId"]):
            return reply(status=404, message="修订不存在或文档已移动")
        return reply(present(data, False))
    except SourceLimitExceeded as exc:
        return reply(status=502, message=str(exc))
    except (ValueError, KeyError, TypeError, RequestException):
        return reply(status=502, message="无法读取上游文档或修订")
