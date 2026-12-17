"""Bounded OpenAPI projection used for contract differences and business checks."""

import json
import math
import re
from copy import deepcopy
from urllib.parse import unquote


READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
METHODS = READ_METHODS | WRITE_METHODS
MAX_IMPORT_BYTES = 512 * 1024
MAX_OPERATIONS = 200
MAX_SCHEMA_NODES = 12_000
MAX_SAMPLES = 16
MAX_SAMPLE_BYTES = 30 * 1024
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}\Z")
PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_-]{0,63})\}")
PATH = re.compile(r"/(?:[A-Za-z0-9_.~/-]|\{[A-Za-z_][A-Za-z0-9_-]{0,63}\})*\Z")
SENSITIVE = re.compile(r"authorization|cookie|password|passwd|passphrase|secret|token|api[-_]?key|credential|密码|令牌|密钥", re.I)
SECRET_VALUE = re.compile(r"\b(?:Bearer|Basic)\s+\S+|-----BEGIN [A-Z ]*PRIVATE KEY-----|://[^\s/@]+:[^\s/@]+@", re.I)
TYPES = frozenset({"array", "boolean", "integer", "null", "number", "object", "string"})
MISSING = object()


def sensitive(name):
    return bool(SENSITIVE.search(name))


def _pairs(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("JSON 包含重复键")
    return result


def _nonfinite(_):
    raise ValueError("JSON 数值必须有限")


def read_json(data):
    return json.loads(data, object_pairs_hook=_pairs, parse_constant=_nonfinite, parse_float=_float)


def _float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("JSON 数值必须有限")
    return result


def _object(value):
    if not isinstance(value, dict):
        raise ValueError("OpenAPI 字段必须是对象")
    return value


def _json_schema(content):
    media = _object(content).get("application/json", {})
    return _object(media).get("schema", True)


def _path_names(path):
    if (not PATH.fullmatch(path) or len(path) > 500 or "//" in path
            or {".", ".."}.intersection(path.split("/"))):
        raise ValueError("OpenAPI 接口路径须为固定相对路径或包含安全的路径变量")
    return dict.fromkeys(PLACEHOLDER.findall(path))


def _resolve_one(document, value, seen):
    ref = value["$ref"]
    if (not isinstance(ref, str) or not ref.startswith("#/") or ref in seen or len(seen) >= 16):
        raise ValueError("OpenAPI 仅支持可解析、非循环的本地 $ref")
    current = document
    try:
        for token in unquote(ref[2:]).split("/"):
            current = _object(current)[token.replace("~1", "/").replace("~0", "~")]
    except KeyError:
        raise ValueError("OpenAPI 本地 $ref 不存在") from None
    return current, seen + (ref,)


class Projection:
    def __init__(self, document):
        self.document = document
        self.remaining = MAX_SCHEMA_NODES

    def resolve(self, node, seen=()):
        while isinstance(node, dict) and "$ref" in node:
            node, seen = _resolve_one(self.document, node, seen)
        return node, seen

    def schema(self, value, seen=(), depth=0, private=False):
        self.remaining -= 1
        if self.remaining < 0 or depth > 20:
            raise ValueError("OpenAPI 契约结构超限")
        value, seen = self.resolve(value, seen)
        if isinstance(value, bool):
            return value
        value = _object(value)
        result = {}
        if "type" in value:
            types = value["type"] if isinstance(value["type"], list) else [value["type"]]
            if not types or any(not isinstance(item, str) or item not in TYPES for item in types):
                raise ValueError("OpenAPI schema 类型无效")
            result["type"] = sorted(set(types)) if isinstance(value["type"], list) else types[0]
        if value.get("nullable") is True:
            result["nullable"] = True
        for field in ("format", "pattern"):
            if isinstance(value.get(field), str) and len(value[field]) <= 256 and not SECRET_VALUE.search(value[field]):
                result[field] = value[field]
        if "required" in value:
            required = value["required"]
            if not isinstance(required, list) or any(not isinstance(k, str) or len(k) > 128 for k in required):
                raise ValueError("OpenAPI schema required 无效")
            result["required"] = sorted(set(required))
        if not private:
            if "enum" in value:
                enum = value["enum"]
                if (not isinstance(enum, list) or not 1 <= len(enum) <= 100
                        or any(isinstance(item, (list, dict)) or isinstance(item, str) and len(item) > 512
                               for item in enum)):
                    raise ValueError("OpenAPI enum 须为不超过 100 项标量值")
                if not any(isinstance(item, str) and SECRET_VALUE.search(item) for item in enum):
                    result["enum"] = enum
            if ("const" in value and not isinstance(value["const"], (list, dict))
                    and not (isinstance(value["const"], str) and SECRET_VALUE.search(value["const"]))):
                result["const"] = value["const"]
        for field in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
                      "minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties"):
            number = value.get(field)
            if field.startswith(("minL", "maxL", "minI", "maxI", "minP", "maxP")):
                if type(number) is int and number >= 0:
                    result[field] = number
            elif type(number) in (int, float) or field.startswith("exclusive") and type(number) is bool:
                result[field] = number
        if "properties" in value:
            properties = _object(value["properties"])
            if any(len(k) > 128 for k in properties):
                raise ValueError("OpenAPI schema 字段名过长")
            result["properties"] = {k: self.schema(v, seen, depth + 1, private or sensitive(k))
                                    for k, v in properties.items()}
        for field in ("items", "additionalProperties", "not"):
            if field in value:
                result[field] = self.schema(value[field], seen, depth + 1, private)
        for field in ("oneOf", "anyOf", "allOf"):
            if field in value:
                group = value[field]
                if not isinstance(group, list) or not 1 <= len(group) <= 16:
                    raise ValueError("OpenAPI schema 分支数量无效")
                result[field] = [self.schema(v, seen, depth + 1, private) for v in group]
        return result

    def parameters(self, values, parameters):
        if not isinstance(values, list) or len(values) > 100:
            raise ValueError("OpenAPI 参数数量无效")
        for entry in values:
            entry, seen = self.resolve(entry)
            entry = _object(entry)
            name, location = entry.get("name"), entry.get("in")
            if not isinstance(name, str) or not name or len(name) > 128 or location not in parameters:
                raise ValueError("OpenAPI 参数名称或位置无效")
            parameters[location][name] = {
                "required": location == "path" or entry.get("required") is True,
                "schema": self.schema(entry.get("schema", True), seen, private=sensitive(name)),
            }

    def operation(self, method, path, path_parameters, obj):
        obj = _object(obj)
        parameters = {key: {} for key in ("path", "query", "header", "cookie")}
        self.parameters(path_parameters, parameters)
        self.parameters(obj.get("parameters", []), parameters)
        names = _path_names(path)
        if parameters["path"].keys() - names.keys():
            raise ValueError("OpenAPI 路径参数和模板不匹配")
        for name in names:
            parameters["path"].setdefault(name, {"required": True, "schema": {"type": "string"}})
        body = None
        if "requestBody" in obj:
            body_obj, seen = self.resolve(obj["requestBody"])
            body_obj = _object(body_obj)
            media = _object(body_obj.get("content", {}))
            body = {"required": body_obj.get("required") is True,
                    "json": "application/json" in media,
                    "schema": self.schema(_json_schema(media), seen)}
        responses = {}
        for code, response in _object(obj.get("responses", {})).items():
            if code != "default" and not re.fullmatch(r"[1-5](?:[0-9]{2}|XX)", code):
                raise ValueError("OpenAPI 响应状态码无效")
            item, seen = self.resolve(response)
            content = _object(_object(item).get("content", {}))
            json_content = next((v for k, v in sorted(content.items()) if k.endswith("+json")), None)
            json_content = content.get("application/json", json_content)
            responses[code] = (self.schema(_object(json_content).get("schema", True), seen)
                               if json_content is not None else None)
        success = sorted(int(k) for k in responses if re.fullmatch(r"2[0-9]{2}", k))
        return {"method": method, "path": path, "parameters": parameters, "body": body,
                "responses": responses, "expected_status": success[0] if success else 200}


def parse_contract(raw):
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_IMPORT_BYTES:
        raise ValueError("OpenAPI JSON 文件大小须介于 1 字节与 512 KiB 之间")
    try:
        document = _object(read_json(raw))
    except (ValueError, RecursionError, UnicodeError):
        raise ValueError("请提供有效的 OpenAPI 3.x JSON 文件") from None
    version = document.get("openapi")
    if not isinstance(version, str) or not re.fullmatch(r"3\.[01]\.\d+", version):
        raise ValueError("仅支持 OpenAPI 3.0 / 3.1 JSON")
    projection = Projection(document)
    result = {}
    for path, item in _object(document.get("paths")).items():
        if path.startswith("x-"):
            continue
        _path_names(path)
        item = _object(projection.resolve(item)[0])
        for key, value in item.items():
            method = key.upper()
            if method not in METHODS or key.lower() != key:
                continue
            if len(result) >= MAX_OPERATIONS:
                raise ValueError("契约最多包含 200 个可执行接口")
            result[f"{method} {path}"] = projection.operation(method, path, item.get("parameters", []), value)
    if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > 2 * MAX_IMPORT_BYTES:
        raise ValueError("OpenAPI 展开后的结构超限")
    return result


def required_fields(operation):
    result = [f"{location}.{name}" for location, parameters in operation["parameters"].items()
              for name, item in parameters.items() if item["required"]]

    def walk(schema, prefix):
        if not isinstance(schema, dict):
            return
        for key in schema.get("required", []):
            result.append(f"{prefix}.{key}")
        for name, child in schema.get("properties", {}).items():
            walk(child, f"{prefix}.{name}")
        walk(schema.get("items"), f"{prefix}[]")
        for branch in schema.get("allOf", []):
            walk(branch, prefix)

    body = operation["body"]
    if body:
        if body["required"]:
            result.append("body")
        walk(body["schema"], "body")
    return sorted(set(result))


def _type_matches(kind, value):
    return {
        "array": isinstance(value, list), "boolean": type(value) is bool,
        "integer": type(value) is int or type(value) is float and value.is_integer(),
        "null": value is None, "number": type(value) in (int, float),
        "object": isinstance(value, dict), "string": isinstance(value, str),
    }[kind]


def json_equal(left, right):
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(json_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(json_equal(v, right[k]) for k, v in left.items())
    return (type(left) is type(right) or type(left) in (int, float) and type(right) in (int, float)) and left == right


def _numeric_matches(schema, value):
    for field, basic, is_lower in (("exclusiveMinimum", "minimum", True), ("exclusiveMaximum", "maximum", False)):
        exclusive = schema.get(field)
        boundary = schema.get(basic)
        if boundary is not None and ((value < boundary) if is_lower else (value > boundary)):
            return False
        strict = boundary if exclusive is True else exclusive if type(exclusive) in (int, float) else None
        if strict is not None and ((value <= strict) if is_lower else (value >= strict)):
            return False
    multiple = schema.get("multipleOf")
    if multiple and multiple > 0:
        if type(value) is int and type(multiple) is int:
            return value % multiple == 0
        try:
            return math.isclose(value % multiple, 0., abs_tol=1e-9) or math.isclose(
                value % multiple, multiple, rel_tol=1e-9)
        except (OverflowError, ValueError):
            return False
    return True


def response_matches(schema, value):
    remaining = 25_000

    def matches(rule, item):
        nonlocal remaining
        remaining -= 1
        if remaining < 0:
            return False
        if type(rule) is bool:
            return rule
        kind = rule.get("type")
        if kind and not (item is None and rule.get("nullable")):
            kinds = kind if isinstance(kind, list) else [kind]
            if not any(_type_matches(k, item) for k in kinds):
                return False
        if "enum" in rule and not any(json_equal(e, item) for e in rule["enum"]):
            return False
        if "const" in rule and not json_equal(item, rule["const"]):
            return False
        if isinstance(item, dict):
            properties = rule.get("properties", {})
            if not set(rule.get("required", [])).issubset(item):
                return False
            if not rule.get("minProperties", 0) <= len(item) <= rule.get("maxProperties", len(item)):
                return False
            if not all(matches(properties.get(k, rule.get("additionalProperties", True)), v) for k, v in item.items()):
                return False
        if isinstance(item, list):
            if not rule.get("minItems", 0) <= len(item) <= rule.get("maxItems", len(item)):
                return False
            if "items" in rule and not all(matches(rule["items"], v) for v in item):
                return False
        if isinstance(item, str) and not rule.get("minLength", 0) <= len(item) <= rule.get("maxLength", len(item)):
            return False
        if type(item) in (int, float) and not _numeric_matches(rule, item):
            return False
        if "not" in rule and matches(rule["not"], item):
            return False
        return (all(matches(part, item) for part in rule.get("allOf", []))
                and ("anyOf" not in rule or any(matches(part, item) for part in rule["anyOf"]))
                and ("oneOf" not in rule or sum(matches(part, item) for part in rule["oneOf"]) == 1))

    return matches(schema, value) and remaining >= 0


def _sample_values(schema):
    if not isinstance(schema, dict):
        return ["sample"]
    if "enum" in schema:
        return [v for v in schema["enum"][:MAX_SAMPLES]]
    if "const" in schema:
        return [schema["const"]]
    branches = schema.get("oneOf") or schema.get("anyOf")
    if branches:
        return [_sample_values(part)[0] for part in branches]
    kind = schema.get("type", "object" if "properties" in schema else "string")
    if isinstance(kind, list):
        kind = next((key for key in kind if key != "null"), "null")
    if kind in ("number", "integer"):
        low = schema.get("minimum")
        high = schema.get("maximum")
        low_exclusive, high_exclusive = schema.get("exclusiveMinimum"), schema.get("exclusiveMaximum")
        delta = 1 if kind == "integer" else 0.01
        if type(low_exclusive) in (int, float):
            low = low_exclusive + delta
        elif low_exclusive is True and low is not None:
            low += delta
        if type(high_exclusive) in (int, float):
            high = high_exclusive - delta
        elif high_exclusive is True and high is not None:
            high -= delta
        if kind == "integer":
            low = math.ceil(low) if low is not None else None
            high = math.floor(high) if high is not None else None
        options = [low if low is not None else high if high is not None else 0]
        options += ([low - delta] if low is not None else []) + ([high, high + delta] if high is not None else [])
        return list(dict.fromkeys(item for item in options if type(item) is int or math.isfinite(item))) or [0]
    if kind == "boolean":
        return [False, True]
    if kind == "null":
        return [None]
    if kind == "array":
        item = _sample_values(schema.get("items", True))[0]
        minimum, maximum = schema.get("minItems", 0), schema.get("maxItems", 1)
        sizes = [max(minimum, min(maximum, 1)), max(0, minimum - 1), maximum, maximum + 1]
        return [[item] * size for size in dict.fromkeys(sizes)
                if 0 <= size <= 20 and _sample_fits([item] * size, MAX_SAMPLE_BYTES // 4)] or [[]]
    if kind == "object" or "allOf" in schema:
        result = {}
        for part in schema.get("allOf", []):
            value = _sample_values(part)[0]
            if isinstance(value, dict):
                result.update(value)
        for name, child in schema.get("properties", {}).items():
            if not sensitive(name):
                result[name] = _sample_values(child)[0]
        return [result]
    lo, hi = schema.get("minLength", 0), schema.get("maxLength", 256)
    formatted = {"date": "2026-01-01", "date-time": "2026-01-01T00:00:00Z",
                 "uuid": "00000000-0000-4000-8000-000000000001"}.get(schema.get("format"), "sample")
    lengths = [max(lo, min(hi, len(formatted)))]
    if "minLength" in schema:
        lengths.extend([lo, max(0, lo - 1)])
    if "maxLength" in schema:
        lengths.extend([hi, hi + 1])
    return [(formatted + "x" * n)[:n] for n in dict.fromkeys(lengths) if n <= 256] or [formatted]


def _sample_fits(value, budget):
    # JSON container costs include separators; aliases in Python arrays still cost bytes in the response.
    items = [value]
    while items and budget >= 0:
        item = items.pop()
        if isinstance(item, dict):
            budget -= 2 + 4 * len(item)
            items.extend(item.keys())
            items.extend(item.values())
        elif isinstance(item, list):
            budget -= 2 + 2 * len(item)
            items.extend(item)
        else:
            budget -= len(json.dumps(item))
    return not items and budget >= 0


def samples(operation):
    seed = {"path": {}, "query": {}}
    variants = []

    def add(value, schema, path):
        options = _sample_values(schema)
        container = value
        for key in path[:-1]:
            container = container[key]
        if path:
            container[path[-1]] = options[0]
        if len(variants) < MAX_SAMPLES - 1:
            variants.extend((path, option) for option in options[1:MAX_SAMPLES - len(variants)])
        if isinstance(schema, dict) and isinstance(options[0], dict):
            for name, child in schema.get("properties", {}).items():
                if not sensitive(name):
                    add(value, child, path + (name,))

    for location in ("path", "query"):
        for name, item in operation["parameters"][location].items():
            if not sensitive(name):
                add(seed, item["schema"], (location, name))
    if operation["body"] and operation["body"]["json"]:
        add(seed, operation["body"]["schema"], ("body",))
    budget = MAX_SAMPLE_BYTES // MAX_SAMPLES
    if not _sample_fits(seed, budget):
        return []
    result = [seed]
    for path, value in variants[:MAX_SAMPLES - 1]:
        row = deepcopy(seed)
        cursor = row
        for key in path[:-1]:
            cursor = cursor[key]
        cursor[path[-1]] = value
        if _sample_fits(row, budget):
            result.append(row)
    return result
