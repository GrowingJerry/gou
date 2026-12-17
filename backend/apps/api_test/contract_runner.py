"""Execute authored business assertions against the operator-approved QA environment."""

import re
from json import dumps
from time import monotonic
from urllib.parse import urlsplit

import requests
from requests.utils import check_header_validity

from .contract_schema import (
    METHODS, MISSING, NAME, PLACEHOLDER, SECRET_VALUE, WRITE_METHODS, json_equal, read_json,
    response_matches, sensitive,
)
from .perf_inputs import MAX_REQUEST_BYTES, read_input
from .runner import check_target

MAX_CALLS = 20
MAX_RESPONSE_BYTES = 64 * 1024
SEGMENT = re.compile(r"[A-Za-z0-9_~.-]{1,128}\Z")
REFERENCE = re.compile(r"\{\{\s*(data\.[A-Za-z_][A-Za-z0-9_.-]*|steps\.[A-Za-z_][A-Za-z0-9_-]*\.[A-Za-z_][A-Za-z0-9_-]*)\s*\}\}\Z")
HEADER_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,63}\Z")
HEADER_DENY = re.compile(r"(?:host|connection|content-length|transfer-encoding|upgrade|te|trailer|keep-alive|expect|via|forwarded|content-encoding|accept-encoding|range|proxy-.*|x-(?:forwarded|original|rewrite|http|method|real)-.*)\Z", re.I)


def _pointer_valid(pointer):
    return (isinstance(pointer, str) and len(pointer) <= 300 and (pointer == "" or pointer.startswith("/"))
            and not re.search(r"~(?![01])", pointer))


def _pointer(value, pointer):
    if not pointer:
        return value
    for key in pointer[1:].split("/"):
        key = key.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict):
            value = value.get(key, MISSING)
        elif isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]{0,5}", key):
            index = int(key)
            value = value[index] if index < len(value) else MISSING
        else:
            return MISSING
    return value


def _name(value):
    return isinstance(value, str) and NAME.fullmatch(value) and not sensitive(value)


def _auth_pointer(pointer):
    return any(sensitive(key) for key in pointer.split("/"))


def _value(value, context, reference, *, depth=0):
    if depth > 18:
        raise ValueError("输入结构嵌套过深")
    if isinstance(value, list):
        return [_value(v, context, reference, depth=depth + 1) for v in value]
    if isinstance(value, dict):
        if any(sensitive(k) for k in value):
            raise ValueError("认证信息仅能通过送测环境引用")
        return {k: _value(v, context, reference, depth=depth + 1) for k, v in value.items()}
    if isinstance(value, str) and SECRET_VALUE.search(value):
        raise ValueError("认证信息仅能通过送测环境引用")
    if isinstance(value, str) and ("{{" in value or "}}" in value):
        matched = REFERENCE.fullmatch(value) if reference else None
        if not matched:
            raise ValueError("输入引用须使用 {{data.字段}} 或 {{steps.步骤.别名}}")
        resolved = context(matched[1].split("."))
        return value if resolved is MISSING else _value(resolved, context, False, depth=depth + 1)
    return value


def normalize_steps(raw_steps, operations):
    if not isinstance(raw_steps, list) or not 1 <= len(raw_steps) <= MAX_CALLS:
        raise ValueError("场景须包含 1 至 20 个接口步骤")
    steps = []
    exports = {}
    for raw in raw_steps:
        if not isinstance(raw, dict) or raw.keys() - {
            "key", "operation_id", "expected_status", "path", "query", "body", "extract", "assertions", "depends_on",
        }:
            raise ValueError("步骤只能包含接口、输入、提取、断言和依赖，认证信息须来自环境")
        key, op_id = raw.get("key"), raw.get("operation_id")
        if not _name(key) or key in exports:
            raise ValueError("步骤名称须为不重复的标识符")
        if type(op_id) is not int or op_id not in operations:
            raise ValueError("请选择当前项目的有效契约接口")
        operation = operations[op_id]
        expected = raw.get("expected_status")
        if expected is not None and (type(expected) is not int or not (200 <= expected < 300 or 400 <= expected <= 599)):
            raise ValueError("预期状态码须为 2xx、4xx 或 5xx")
        deps = raw.get("depends_on", [])
        if not isinstance(deps, list) or len(deps) > MAX_CALLS or any(not _name(part) or part not in exports for part in deps):
            raise ValueError("依赖只能引用前序步骤")
        dependencies = set(deps)

        def register(parts):
            if any(sensitive(part) for part in parts[1:]):
                raise ValueError("认证信息仅能通过送测环境引用")
            if parts[0] == "steps":
                _, step, alias = parts
                if alias not in exports.get(step, {}):
                    raise ValueError("引用的前序步骤或响应别名不存在")
                dependencies.add(step)
            return MISSING

        step = {"key": key, "operation_id": op_id, "expected_status": expected}
        for location in ("path", "query"):
            bindings = raw.get(location, {})
            if not isinstance(bindings, dict) or bindings.keys() - operation["parameters"][location].keys():
                raise ValueError("绑定的路径或查询参数不在契约中")
            if location == "path" and bindings.keys() != operation["parameters"][location].keys():
                raise ValueError("请为所有路径参数设置绑定")
            step[location] = _value(bindings, register, True)
        if "body" in raw:
            if operation["method"] not in WRITE_METHODS or not (operation["body"] or {}).get("json"):
                raise ValueError("该接口不支持 JSON 请求体")
            step["body"] = _value(raw["body"], register, True)
        extract = raw.get("extract", {})
        if (not isinstance(extract, dict) or len(extract) > 16
                or any(not _name(name) or not _pointer_valid(pointer) or not pointer or _auth_pointer(pointer)
                       for name, pointer in extract.items())):
            raise ValueError("响应提取须使用命名别名和非敏感 JSON Pointer")
        assertions = raw.get("assertions", [])
        if not isinstance(assertions, list) or len(assertions) > 16:
            raise ValueError("单个步骤最多支持 16 个业务断言")
        step["assertions"] = []
        for assertion in assertions:
            if (not isinstance(assertion, dict) or assertion.keys() - {"pointer", "op", "value"}
                    or not _pointer_valid(assertion.get("pointer")) or _auth_pointer(assertion["pointer"])
                    or assertion.get("op") not in ("exists", "equals", "not_equals")):
                raise ValueError("业务断言须使用 JSON Pointer、存在、等于或不等于")
            entry = {"pointer": assertion["pointer"], "op": assertion["op"]}
            if entry["op"] != "exists":
                if "value" not in assertion:
                    raise ValueError("等值断言须填写预期值")
                entry["value"] = _value(assertion["value"], register, True)
            step["assertions"].append(entry)
        step["extract"] = exports[key] = extract
        step["depends_on"] = [part for part in exports if part in dependencies]
        steps.append(step)
    return steps


class ContractTarget:
    def __init__(self, project_id, base, auth):
        if not isinstance(base, str) or not isinstance(auth, dict):
            raise ValueError("送测环境配置无效")
        try:
            url = urlsplit(base)
            valid = url.scheme in ("https", "http") and url.hostname and (url.port is None or url.port > 0)
        except ValueError:
            valid = False
        if (not valid or url.username is not None or url.password is not None or url.query or url.fragment
                or "\\" in base or "%" in base or not re.fullmatch(r"[A-Za-z0-9_.~/-]*", url.path)
                or "//" in url.path or {".", ".."}.intersection(url.path.split("/"))):
            raise ValueError("送测环境地址无效")
        if len(auth) > 16 or any(not isinstance(k, str) or not HEADER_NAME.fullmatch(k) or HEADER_DENY.fullmatch(k)
                                 or not isinstance(v, str) or len(v) > 8192 for k, v in auth.items()):
            raise ValueError("认证引用包含不受支持的环境请求头")
        try:
            for header in auth.items():
                check_header_validity(header)
                header[1].encode("latin-1")
        except (requests.RequestException, UnicodeError):
            raise ValueError("认证引用包含无效的环境请求头") from None
        self.project_id = project_id
        self.base = base.rstrip("/")
        self.headers = {"Accept": "application/json", "Accept-Encoding": "identity", **auth}

    def authorize(self, operations):
        for operation in operations.values():
            method = operation["method"]
            if method not in METHODS:
                raise ValueError("接口方法不受支持")
            try:
                check_target(self.project_id, self.base + operation["path"], method)
            except ValueError:
                raise ValueError("此项目尚未授权送测环境的接口路径和方法，请检查 QUALITY_HTTP_TARGETS") from None

    def url_for(self, operation, bindings):
        names = operation["parameters"]["path"]
        if bindings.keys() != names.keys():
            raise ValueError("路径参数绑定与当前契约不匹配")

        def segment(match):
            value = bindings[match[1]]
            if type(value) not in (str, int) or str(value) in (".", "..") or not SEGMENT.fullmatch(str(value)):
                raise ValueError("路径参数须为单个安全路径片段")
            return str(value)

        return self.base + PLACEHOLDER.sub(segment, operation["path"])


def send(url, method, query, headers, body, read_body):
    start = monotonic()
    status = None
    try:
        with requests.Session() as session:
            session.trust_env = False
            body_args = {} if body is MISSING else (
                {"data": "null", "headers": {**headers, "Content-Type": "application/json"}}
                if body is None else {"json": body}
            )
            body_args.setdefault("headers", headers)
            with session.request(method, url, params=query, **body_args, stream=True,
                                 allow_redirects=False, timeout=(1, 2)) as response:
                status = response.status_code
                if 300 <= status < 400:
                    return status, None, "redirect"
                if not read_body:
                    return status, MISSING, None
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    return status, None, "response_encoding"
                data = bytearray()
                for chunk in response.iter_content(chunk_size=1):
                    if len(data) + len(chunk) > MAX_RESPONSE_BYTES or monotonic() - start > 4:
                        return status, None, "response_limit"
                    data.extend(chunk)
                if not data:
                    return status, MISSING, None
                try:
                    return status, read_json(data), None
                except (ValueError, RecursionError, UnicodeError):
                    return status, None, "response_json"
    except requests.RequestException:
        return status, None, "unconfirmed" if method in WRITE_METHODS and status is None else "transport_error"
    except (UnicodeError, OverflowError, RecursionError, ValueError):
        return status, None, "invalid_inputs"


def _inputs(step, operation, target, resolve):
    path = _value(step["path"], resolve, True)
    query = _value(step["query"], resolve, True)
    body = _value(step["body"], resolve, True) if "body" in step else MISSING
    if query.keys() - operation["parameters"]["query"].keys():
        raise ValueError("查询参数绑定与当前契约不匹配")
    if any(type(value) not in (int, float, bool, str, type(None))
           for values in query.values() for value in (values if isinstance(values, list) else [values])):
        raise ValueError("查询参数只能是标量或标量数组")
    if body is not MISSING and (operation["method"] not in WRITE_METHODS or not (operation["body"] or {}).get("json")):
        raise ValueError("接口不支持绑定的 JSON 请求体")
    return target.url_for(operation, path), query, body


def execute_steps(target, steps, operations, rows, *, passed_reads=None):
    target.authorize(operations)
    results, first, stop = [], None, False
    deadline = monotonic() + 35
    for number, row in enumerate(rows, 1):
        outcomes, exports = {}, {}

        def resolve(parts):
            if parts[0] == "steps":
                _, key, alias = parts
                value = exports.get(key, {}).get(alias, MISSING)
            else:
                value = row["values"]
                for part in parts[1:]:
                    value = value.get(part, MISSING) if isinstance(value, dict) else MISSING
            if value is MISSING:
                raise ValueError("输入或前序响应值不存在")
            return value

        for step in steps:
            start = monotonic()
            operation = operations[step["operation_id"]]
            expected = step["expected_status"] or operation["expected_status"]
            item = {"row": number, "step": step["key"], "operation_id": step["operation_id"],
                    "method": operation["method"], "actual": None, "expected": expected}
            blockers = [key for key in step["depends_on"] if outcomes.get(key) != "passed"]
            if stop or blockers:
                item["outcome"] = "unconfirmed_skipped" if stop else "dependency_skipped"
                if blockers:
                    item["blocked_by"] = blockers
            else:
                item["outcome"] = "failed"
                try:
                    url, query, body = _inputs(step, operation, target, resolve)
                    assertions = [MISSING if entry["op"] == "exists" else _value(entry["value"], resolve, True)
                                  for entry in step["assertions"]]
                    if len(dumps([query, None if body is MISSING else body], allow_nan=False).encode()) > MAX_REQUEST_BYTES:
                        raise ValueError("请求数据超过限制")
                except (ValueError, OverflowError, RecursionError):
                    item["reason"] = "invalid_inputs"
                else:
                    if monotonic() >= deadline:
                        item["reason"] = "deadline"
                    else:
                        schema = operation["responses"].get(str(expected), operation["responses"].get(
                            f"{expected // 100}XX", operation["responses"].get("default")))
                        read_body = bool(schema is not None or assertions or step["extract"])
                        status, payload, reason = send(url, operation["method"], query, target.headers, body, read_body)
                        item["actual"] = status
                        if reason == "unconfirmed":
                            stop = True
                            item["outcome"], item["reason"] = "unconfirmed", reason
                        elif reason:
                            item["reason"] = reason
                        elif status != expected:
                            item["reason"] = "status"
                        elif schema is not None and (payload is MISSING or not response_matches(schema, payload)):
                            item["reason"] = "response_schema"
                        else:
                            checks = []
                            for index, (assertion, value) in enumerate(zip(step["assertions"], assertions), 1):
                                found = _pointer(payload, assertion["pointer"])
                                passed = found is not MISSING and (
                                    assertion["op"] == "exists" or json_equal(found, value) == (assertion["op"] == "equals"))
                                checks.append({"index": index, "op": assertion["op"], "passed": passed})
                            item["assertions"] = checks
                            extracted = {alias: _pointer(payload, pointer) for alias, pointer in step["extract"].items()}
                            if any(not entry["passed"] for entry in checks):
                                item["reason"] = "business_assertion"
                            elif any(value is MISSING for value in extracted.values()):
                                item["reason"] = "missing_extract"
                            else:
                                exports[step["key"]] = extracted
                                item["outcome"] = "passed"
                                if passed_reads is not None and operation["method"] == "GET":
                                    read = read_input(number, url, query, expected, grant_url=target.base + operation["path"])
                                    passed_reads.append(read)
                if "reason" in item and first is None:
                    first = {key: item[key] for key in ("row", "step", "reason")}
            item["ms"] = round((monotonic() - start) * 1000)
            outcomes[step["key"]] = item["outcome"]
            results.append(item)
    return {"steps": results, "first_failure": first, "status": "unconfirmed" if stop else "failed" if first else "passed"}
