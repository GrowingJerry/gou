import json
import re
from collections import Counter
from datetime import date
from decimal import Decimal
from hashlib import sha256
from random import Random
from uuid import UUID, uuid4

from django.db import transaction

from .factory_models import FactoryTemplate, FactoryTemplateVersion
from .models import DataSet

ROW_LIMIT = 1000
MAX_ID = 2**63 - 1
JS_INT = 2**53 - 1
FIELD_LIMIT = 40
KINDS = {'sequence', 'integer', 'decimal', 'date', 'enum', 'constant', 'reference', 'preserved'}
SENSITIVE = re.compile(r'(password|passwd|secret|credential|authorization|cookie|token|api[_\- ]?key|私钥|密码|令牌|密钥)', re.I)
SECRET_VALUE = re.compile(r'\b(?:Bearer|Basic)\s+\S+|-----BEGIN .*PRIVATE KEY-----|://[^\s/@]+:[^\s/@]+@', re.I)
DECIMAL = re.compile(r'-?(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,8})?\Z')
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}\Z')


class FactoryConflict(ValueError):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def number(value, minimum, maximum, message):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(message)
    return value


def text(value, limit, message, *, empty=False, secrets=False):
    if (not isinstance(value, str) or len(value) > limit or (not empty and not value.strip())
            or any(ord(c) < 32 and c not in '\t\n\r' for c in value)
            or (secrets and SECRET_VALUE.search(value))):
        raise ValueError(message)
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise ValueError(message) from None
    return value


def field_name(value):
    message = '字段名为空、无效或包含凭据名称'
    name = text(value, 64, message)
    if name != name.strip() or not name.isprintable() or SENSITIVE.search(name) or name.startswith('factory_'):
        raise ValueError(message)
    return name


def safe_value(value, depth=0):
    if depth > 5:
        raise ValueError('样本值嵌套过深')
    if isinstance(value, dict):
        return {field_name(key): safe_value(item, depth + 1) for key, item in value.items()}
    if isinstance(value, list):
        return [safe_value(item, depth + 1) for item in value]
    if isinstance(value, str):
        return text(value, 2000, '样本值过长或含凭据', empty=True, secrets=True)
    if value is None or type(value) in (int, float, bool):
        if type(value) is int and not -JS_INT <= value <= JS_INT:
            raise ValueError('整数超过安全范围')
        canonical(value)
        return value
    raise ValueError('输入必须为 JSON 数据')


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        raise ValueError('日期格式必须为 YYYY-MM-DD')
    return date.fromisoformat(value)


def _decimal(value, scale):
    if not isinstance(value, str) or not DECIMAL.fullmatch(value) or len(value.partition('.')[2]) > scale:
        raise ValueError('金额必须是符合小数位数的十进制文本')
    return Decimal(value)


def validate_rules(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= FIELD_LIMIT:
        raise ValueError(f'样本必须配置 1 至 {FIELD_LIMIT} 列')
    rules, names = [], set()
    for spec in raw:
        if not isinstance(spec, dict):
            raise ValueError('列规则必须为对象')
        name, kind = field_name(spec.get('name')), spec.get('kind')
        if not isinstance(kind, str) or kind not in KINDS or name in names:
            raise ValueError('列名重复或生成规则无效')
        required, unique = spec.get('required', True), spec.get('unique', False)
        if type(required) is not bool or type(unique) is not bool:
            raise ValueError('必填和唯一约束必须为布尔值')
        rule = {'name': name, 'kind': kind, 'required': required, 'unique': unique}
        low, high = spec.get('min'), spec.get('max')
        if kind == 'integer':
            number(low, -JS_INT, JS_INT, '整数范围无效')
            number(high, low, JS_INT, '整数范围无效')
            rule.update(min=low, max=high)
        if kind == 'decimal':
            scale = number(spec.get('scale'), 0, 8, '金额小数位数必须在 0 至 8 之间')
            start, stop = _decimal(low, scale), _decimal(high, scale)
            if start > stop or (stop - start).scaleb(scale) >= MAX_ID:
                raise ValueError('金额范围无效或跨度过大')
            rule.update(min=low, max=high, scale=scale)
        if kind == 'date':
            if _date(low) > _date(high):
                raise ValueError('日期范围无效')
            rule.update(min=low, max=high)
        if kind == 'enum':
            options = spec.get('options')
            if not isinstance(options, list) or not 1 <= len(options) <= 100:
                raise ValueError('请提供 1 至 100 个枚举选项')
            rule['options'] = [text(value, 160, '枚举选项无效', secrets=True) for value in options]
            if len(set(options)) != len(options):
                raise ValueError('枚举选项重复')
        if kind == 'constant':
            rule['value'] = safe_value(spec.get('value'))
        if kind == 'sequence':
            rule['prefix'] = text(spec.get('prefix', ''), 100, '编号前缀无效', empty=True, secrets=True)
        if kind == 'reference':
            source = field_name(spec.get('source'))
            if source not in names:
                raise ValueError('关联字段必须引用前面配置的列')
            rule['source'] = source
        names.add(name)
        rules.append(rule)
    return rules


def _valid(rule, value, values):
    kind = rule['kind']
    if rule['required'] and (value is None or value == ''):
        return False
    if kind == 'reference':
        return rule['source'] in values and canonical(values[rule['source']]) == canonical(value)
    if kind == 'integer':
        return type(value) is int and rule['min'] <= value <= rule['max']
    if kind == 'decimal':
        scale = rule['scale']
        return _decimal(rule['min'], scale) <= _decimal(value, scale) <= _decimal(rule['max'], scale)
    if kind == 'date':
        return _date(rule['min']) <= _date(value) <= _date(rule['max'])
    if kind == 'enum':
        return value in rule['options']
    if kind == 'sequence':
        return isinstance(value, str) and value.startswith(rule['prefix']) and value[len(rule['prefix']):].isdigit()
    return True


def _fields(raw, names):
    if (not isinstance(raw, list) or any(not isinstance(field, str) or field not in names for field in raw)
            or len(raw) != len(set(raw))):
        raise ValueError('无效值或缺失字段标记与模板列不匹配')
    return raw


def _row_uuid(value):
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise ValueError('样本行标识无效') from None


def validate_rows(rules, raw, previous_ids=None):
    if not isinstance(raw, list) or not 1 <= len(raw) <= ROW_LIMIT:
        raise ValueError(f'样本行数量必须为 1 至 {ROW_LIMIT}')
    names = {rule['name'] for rule in rules}
    seen = {rule['name']: set() for rule in rules if rule['unique']}
    rows, row_ids = [], set()
    for index, row in enumerate(raw, 1):
        if not isinstance(row, dict) or not isinstance(row.get('values'), dict):
            raise ValueError('样本行必须包含值对象')
        missing = _fields(row.get('missing_fields', []), names)
        invalid = _fields(row.get('invalid_fields', []), names)
        values = safe_value(row['values'])
        if set(missing) & set(invalid) or set(values) != names - set(missing):
            raise ValueError(f'第 {index} 行必须填写或明确标记每个字段')
        for rule in rules:
            name = rule['name']
            if name in missing or name in invalid:
                continue
            value = values[name]
            try:
                valid = _valid(rule, value, values)
            except ValueError:
                valid = False
            if not valid:
                raise ValueError(f'第 {index} 行 {name} 不符合约束，请修正或标记为故意无效')
            if name in seen:
                key = canonical(value)
                if key in seen[name]:
                    raise ValueError(f'第 {index} 行 {name} 必须唯一')
                seen[name].add(key)
        row_id = row.get('row_id')
        if row_id is not None:
            row_id = _row_uuid(row_id)
            if row_id in row_ids or (previous_ids is not None and row_id not in previous_ids):
                raise ValueError('样本行标识重复或不属于上一版本')
            row_ids.add(row_id)
        rows.append({
            'row_id': row_id, 'values': values, 'missing_fields': missing, 'invalid_fields': invalid,
            'intent': text(row.get('intent', ''), 500, '测试意图过长或无效', empty=True, secrets=True),
            'expected': text(row.get('expected', ''), 500, '预期结果过长或无效', empty=True, secrets=True),
        })
    if len(canonical(rows).encode()) > 256 * 1024:
        raise ValueError('样本批次超过 256 KB，请分批保存')
    return rows


def generate_samples(raw_rules, count, seed):
    rules = validate_rules(raw_rules)
    number(count, 1, ROW_LIMIT, '生成数量无效')
    number(seed, 0, 2**32 - 1, '随机种子无效')
    if any(rule['kind'] == 'preserved' for rule in rules):
        raise ValueError('保留原值的列必须先选择生成规则')
    rng = Random(seed)
    pools = {}
    for rule in rules:
        kind = rule['kind']
        if kind == 'integer':
            pools[rule['name']] = range(rule['min'], rule['max'] + 1)
        if kind == 'decimal':
            scale = rule['scale']
            low, high = (int(_decimal(rule[key], scale).scaleb(scale)) for key in ('min', 'max'))
            pools[rule['name']] = range(low, high + 1)
        if kind == 'date':
            pools[rule['name']] = range(_date(rule['min']).toordinal(), _date(rule['max']).toordinal() + 1)
        if kind == 'enum':
            pools[rule['name']] = rule['options']
    unique = {}
    for rule in rules:
        name = rule['name']
        if rule['unique'] and name in pools:
            if len(pools[name]) < count:
                raise ValueError(f'{name} 的可选值不足以生成 {count} 个唯一值')
            unique[name] = rng.sample(pools[name], count)
    rows = []
    for index in range(count):
        values = {}
        for rule in rules:
            name, kind = rule['name'], rule['kind']
            if kind == 'sequence':
                value = f"{rule['prefix']}{index + 1:04d}"
            elif kind == 'constant':
                value = rule['value']
            elif kind == 'reference':
                value = values[rule['source']]
            else:
                value = unique[name][index] if name in unique else rng.choice(pools[name])
                if kind == 'decimal':
                    value = format(Decimal(value).scaleb(-rule['scale']), f".{rule['scale']}f")
                if kind == 'date':
                    value = date.fromordinal(value).isoformat()
            values[name] = value
        rows.append({'values': values})
    return validate_rows(rules, rows)


def dataset(project, pk):
    number(pk, 1, MAX_ID, '旧数据集编号无效')
    row = DataSet.objects.filter(project=project, pk=pk).first()
    if row is None:
        raise ValueError('旧数据集不存在或不属于当前项目')
    return row


def legacy_rows(data):
    counts = Counter()
    rows = []
    for values in data.rows:
        if not isinstance(values, dict):
            raise ValueError('旧数据集行格式无效')
        fingerprint = sha256(canonical(values).encode()).hexdigest()
        counts[fingerprint] += 1
        row_id = sha256(f'{data.pk}:{fingerprint}:{counts[fingerprint]}'.encode()).hexdigest()
        rows.append({'row_id': row_id, 'values': values, 'intent': '', 'expected': '',
                     'missing_fields': [], 'invalid_fields': []})
    return rows


def create_template(project, user, body, template_id=None):
    source = None
    if 'dataset_id' in body:
        if template_id is not None or 'rules' in body or 'rows' in body:
            raise ValueError('请选择导入旧数据集或编辑样本')
        source = dataset(project, body['dataset_id'])
        body = {**body, 'rules': [{'name': name, 'kind': 'preserved', 'required': False} for name in source.schema],
                'rows': [{'values': values} for values in source.rows]}
    rules = validate_rules(body.get('rules'))
    with transaction.atomic():
        if template_id is None:
            name = text(body.get('name'), 150, '请输入样本模板名称', secrets=True).strip()
            template = FactoryTemplate(project=project, created_by=user, name=name, source_dataset=source)
            previous = None
        else:
            template = FactoryTemplate.objects.filter(project=project, pk=template_id).select_for_update().first()
            if template is None:
                raise ValueError('样本模板不存在')
            previous = template.versions.first()
            if type(body.get('base_version_id')) is not int or body['base_version_id'] != previous.pk:
                raise FactoryConflict('模板已有新版，请重新打开后编辑')
        previous_ids = {row['row_id'] for row in previous.rows} if previous else set()
        rows = validate_rows(rules, body.get('rows'), previous_ids)
        for row in rows:
            row['row_id'] = row['row_id'] or str(uuid4())
        if template.pk is None:
            template.save()
        return FactoryTemplateVersion.objects.create(
            template=template, version=previous.version + 1 if previous else 1,
            rules=rules, rows=rows, created_by=user,
        )
