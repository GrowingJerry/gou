import re

from .factory_models import FactoryRecipe
from .factory_samples import IDENTIFIER, field_name, number, safe_value, text

PATH = re.compile(r'/[A-Za-z0-9_-][A-Za-z0-9_.~-]*(?:/[A-Za-z0-9_-][A-Za-z0-9_.~-]*)*/?\Z')
VARIANTS = ('pending', 'repeat', 'paid')
STEP_LIMIT = 8


def endpoint(value):
    if not isinstance(value, str) or len(value) > 240 or not PATH.fullmatch(value):
        raise ValueError('请输入固定的相对 QA 路径，不可包含域名、参数或占位符')
    return value


def validate_steps(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= STEP_LIMIT:
        raise ValueError(f'配方必须包含 1 至 {STEP_LIMIT} 个按序步骤')
    steps, outputs = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError('配方步骤格式无效')
        kind = item.get('kind')
        if kind not in ('create', 'update'):
            raise ValueError('步骤只支持创建或更新本次运行的对象')
        step = {
            'name': text(item.get('name'), 100, '步骤名称无效', secrets=True),
            'kind': kind,
            'path': endpoint(item.get('path')),
            'verify_path': endpoint(item['verify_path']) if item.get('verify_path') else '',
            'expected_status': number(item.get('expected_status', 201 if kind == 'create' else 200), 200, 299, '步骤状态码必须是 2xx'),
        }
        if step['expected_status'] in (204, 205):
            raise ValueError('QA 响应必须包含操作归属确认')
        raw_bindings = item.get('bindings', {})
        if not isinstance(raw_bindings, dict) or len(raw_bindings) > 20:
            raise ValueError('每个步骤最多支持 20 个参数绑定')
        bindings = {}
        for key, binding in raw_bindings.items():
            field_name(key)
            if not IDENTIFIER.fullmatch(key) or (kind == 'update' and key == 'id'):
                raise ValueError('参数名称无效或为保留字段')
            if not isinstance(binding, dict) or len(binding) != 1:
                raise ValueError('每个参数绑定只能有一个值来源')
            source, value = next(iter(binding.items()))
            if source == 'sample':
                field_name(value)
            elif source == 'output':
                if not isinstance(value, str) or value not in outputs:
                    raise ValueError('请绑定此前步骤已创建的对象')
            elif source == 'value':
                value = safe_value(value)
            else:
                raise ValueError('配方仅支持列、前置输出和 JSON 常量绑定')
            bindings[key] = {source: value}
        step['bindings'] = bindings
        if kind == 'create':
            output = field_name(item.get('output'))
            response_field = field_name(item.get('response_field', 'id'))
            if (output in outputs or not IDENTIFIER.fullmatch(output) or not IDENTIFIER.fullmatch(response_field)
                    or response_field in ('state', 'created')):
                raise ValueError('输出名称重复或响应字段无效')
            step.update(
                output=output, response_field=response_field, cleanup_path=endpoint(item.get('cleanup_path')),
                cleanup_verify_path=endpoint(item['cleanup_verify_path']) if item.get('cleanup_verify_path') else '',
            )
            outputs.add(output)
        else:
            target = item.get('object_output')
            if not isinstance(target, str) or target not in outputs:
                raise ValueError('更新步骤必须引用本行前置步骤创建的对象')
            step['object_output'] = target
        steps.append(step)
    if not outputs:
        raise ValueError('配方须至少创建一个本次运行的对象')
    return steps


def create_recipe(project, user, body):
    variant = text(body.get('variant', ''), 20, '场景类型无效', empty=True)
    if variant and variant not in VARIANTS:
        raise ValueError('订单取消场景类型无效')
    return FactoryRecipe.objects.create(
        project=project, created_by=user, variant=variant,
        name=text(body.get('name'), 150, '请输入配方名称', secrets=True).strip(),
        expected=text(body.get('expected', ''), 500, '场景预期过长或无效', empty=True, secrets=True),
        steps=validate_steps(body.get('steps')),
    )


def cancellation_preset(variant):
    labels = dict(zip(VARIANTS, ('普通取消', '重复取消', '已支付后取消')))
    expected = {
        'pending': '取消成功，查询订单状态为已取消。',
        'repeat': '再次取消不重复变更订单，退款或撤销动作至多发生一次。',
        'paid': '核对已支付订单的取消规则和退款状态，退款至多一次。',
    }
    root = '/qa/factory'
    steps = [
        {'name': '创建测试用户', 'kind': 'create', 'path': f'{root}/users', 'output': 'user_id',
         'verify_path': f'{root}/users/operation', 'cleanup_path': f'{root}/users/cleanup',
         'cleanup_verify_path': f'{root}/users/cleanup-operation', 'bindings': {}},
        {'name': '创建待支付订单', 'kind': 'create', 'path': f'{root}/orders', 'output': 'order_id',
         'verify_path': f'{root}/orders/operation', 'cleanup_path': f'{root}/orders/cleanup',
         'cleanup_verify_path': f'{root}/orders/cleanup-operation', 'bindings': {'user_id': {'output': 'user_id'}}},
    ]
    if variant == 'paid':
        steps.append({'name': '标记本次订单为已支付', 'kind': 'update', 'path': f'{root}/orders/paid',
                      'verify_path': f'{root}/orders/paid-operation', 'object_output': 'order_id', 'bindings': {}})
    return {'variant': variant, 'name': labels[variant], 'expected': expected[variant], 'steps': steps}
