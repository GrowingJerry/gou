"""Bounded HTTP checks against operator-approved QA endpoints only."""

import os
import re
from time import monotonic
from urllib.parse import urlsplit

import requests
from requests.utils import check_header_validity

from apps.test_mgmt.delivery_models import DeliveryEnvironment
from apps.test_mgmt.gitlab_delivery import DeliveryError, origin

from .contract_schema import METHODS, WRITE_METHODS, read_json
from .perf_inputs import read_input, secret_reference


def check_target(project_id, url, method):
    error = "此项目尚未授权该地址和方法，请检查 QUALITY_HTTP_TARGETS"
    try:
        config = read_json(os.getenv("QUALITY_HTTP_TARGETS", "{}"))
        uri = urlsplit(url)
        valid_url = (uri.scheme in ("http", "https") and uri.hostname and uri.port != 0
                     and uri.username is None and uri.password is None
                     and not any(c.isspace() or ord(c) < 32 or c in "\\?#" for c in url))
    except (ValueError, TypeError, RecursionError):
        raise ValueError(error) from None
    targets = config.get(str(project_id)) if isinstance(config, dict) else None
    if not valid_url or not isinstance(targets, dict):
        raise ValueError(error)
    for methods in targets.values():
        if not isinstance(methods, list) or any(not isinstance(m, str) or m not in METHODS for m in methods):
            raise ValueError(error)
    if method not in targets.get(url, ()):
        raise ValueError(error)


def probe(url, method="GET", expected=200, query=None, headers=None, body=None):
    start = monotonic()
    status = None
    outcome = "transport_error"
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.request(
                method,
                url,
                params=query,
                headers=headers,
                json=body if method in WRITE_METHODS else None,
                stream=True,
                allow_redirects=False,
                timeout=(1, 2),
            ) as response:
                status = response.status_code
                outcome = "passed" if status == expected else "mismatch"
    except requests.RequestException:
        if method in WRITE_METHODS:
            outcome = "unconfirmed"
    return {
        "actual": status,
        "expected": expected,
        "passed": status == expected,
        "outcome": outcome,
        "ms": round((monotonic() - start) * 1000, 2),
    }


def interpolate(value, variables):
    if isinstance(value, dict):
        return {k: interpolate(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [interpolate(v, variables) for v in value]
    if isinstance(value, str) and value.startswith("{{") and value.endswith("}}"):
        key = value[2:-2].strip()
        if key not in variables:
            raise ValueError(f"缺少变量 {key}")
        return variables[key]
    return value


def _environment_scope(address):
    scheme, host, port = origin(address)
    if not host:
        raise ValueError("无法核对测试环境地址")
    path = urlsplit(address).path
    # On a managed origin, do not guess how a proxy or server normalizes an ambiguous path.
    canonical = (re.fullmatch(r"[A-Za-z0-9_.~/\-]*", path) and "//" not in path
                 and not {".", ".."}.intersection(path.split("/")))
    return (scheme, host.rstrip("."), port), path.rstrip("/") if canonical else None


def unmanaged_urls(urls):
    managed = {}
    for address in DeliveryEnvironment.objects.values_list('access_url', flat=True):
        site, prefix = _environment_scope(address)
        managed.setdefault(site, []).append(prefix)
    result = set()
    for url in urls:
        site, path = _environment_scope(url)
        if all(path is not None and prefix is not None and path != prefix and not path.startswith(prefix + '/')
               for prefix in managed.get(site, ())):
            result.add(url)
    return result


def check_manual_targets(urls):
    if unmanaged_urls(urls) != urls:
        raise DeliveryError('此地址由应用测试环境管理，请从对应送测单执行并核对就绪版本', 409)


def execute(project, collection, environment, dataset, *, passed_reads=None):
    items = list(collection.requests.filter(enabled=True).order_by("pk")[:21])
    variables = dataset.rows if dataset else [{}]
    if not items or not variables or len(items) * len(variables) > 20:
        raise ValueError("每次执行需包含 1 至 20 个请求（含数据行）")
    calls = []
    for i, values in enumerate(variables):
        for item in items:
            url = environment.base_url.rstrip("/") + "/" + item.path.lstrip("/")
            check_target(project.pk, url, item.method)
            if any(
                k.lower() not in ("accept", "content-type", "x-test-case")
                or not isinstance(v, str)
                for k, v in item.headers.items()
            ):
                raise ValueError("仅支持 Accept、Content-Type、X-Test-Case 请求头")
            try:
                for header in item.headers.items():
                    check_header_validity(header)
                    header[1].encode("latin-1")
            except (requests.RequestException, UnicodeError):
                raise ValueError("请求头含无效字符") from None
            context = {**environment.variables, **values}
            calls.append(
                (
                    item,
                    i,
                    url,
                    interpolate(item.body, context),
                    interpolate(item.query, context),
                )
            )
    check_manual_targets({call[2] for call in calls})
    results = []
    stopped = False
    for item, i, url, body, query in calls:
        result = (
            {"actual": None, "expected": item.expected_status, "passed": False,
             "ms": 0, "outcome": "skipped"}
            if stopped else probe(url, item.method, item.expected_status, query, item.headers, body)
        )
        if passed_reads is not None and item.method == "GET" and result["outcome"] == "passed":
            passed_reads.append(None if secret_reference(item.query) else
                                read_input(i + 1, url, query, item.expected_status, headers=item.headers))
        results.append(dict(name=item.name, row=i + 1, **result))
        stopped = stopped or result["outcome"] == "unconfirmed"
    return results
