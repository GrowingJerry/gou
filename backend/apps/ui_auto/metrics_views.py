"""指标查询接口族（US-METRICS-01）：A-1 手动回填 + A-2~A-6 查询。

统一口径：
- 鉴权走 ``_project_for_request``（404 项目不存在 / 403 非成员）；
- ``days`` 严格 7/30/90，非法 400；缺省 30；
- Redis 不可用（BR-9）→ 503 统一文案，不做"绕过缓存直查 DB"降级；
- 响应统一 ``api_response`` 包裹，五区块字段名见 tech-plan api-spec §2（US-METRICS-02 冻结契约）。
"""
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from apps.core.utils.response import api_response
from apps.ui_auto.services import metrics_service
from apps.ui_auto.views import _project_for_request

UNAVAILABLE_MESSAGE = '指标服务暂不可用（缓存服务异常），请稍后重试'


def _days(request):
    raw = request.query_params.get('days')
    if raw in (None, ''):
        return metrics_service.DEFAULT_RANGE, None
    try:
        days = int(raw)
    except (TypeError, ValueError):
        days = None
    if days not in metrics_service.RANGE_CHOICES:
        return None, Response(api_response(code=400, message='days 仅支持 7/30/90'),
                              status=status.HTTP_400_BAD_REQUEST)
    return days, None


def _suite_id(request):
    raw = request.query_params.get('suite_id')
    if raw in (None, ''):
        return None, None
    try:
        return int(raw), None
    except (TypeError, ValueError):
        return None, Response(api_response(code=400, message='suite_id 必须为整数'),
                              status=status.HTTP_400_BAD_REQUEST)


def _unavailable():
    return Response(api_response(code=503, message=UNAVAILABLE_MESSAGE),
                    status=status.HTTP_503_SERVICE_UNAVAILABLE)


@api_view(['POST'])
def metrics_aggregate(request, project_id):
    """A-1 手动回填：同步全档重算（幂等），返回最近聚合时间。"""
    _, err = _project_for_request(request, project_id)
    if err:
        return err
    try:
        meta = metrics_service.aggregate_all(project_id)
    except metrics_service.MetricsUnavailable:
        return _unavailable()
    return Response(api_response(
        message='指标已重算',
        data={'recomputed': True,
              'last_aggregated_at': meta.get('last_aggregated_at')}))


@api_view(['GET'])
def metrics_dashboard(request, project_id):
    """A-2 五区块一次返回（大报表页首屏唯一请求）。"""
    _, err = _project_for_request(request, project_id)
    if err:
        return err
    days, err = _days(request)
    if err:
        return err
    try:
        data = metrics_service.read_dashboard(project_id, days)
    except metrics_service.MetricsUnavailable:
        return _unavailable()
    return Response(api_response(data=data))


@api_view(['GET'])
def metrics_trend(request, project_id):
    """A-3 通过率趋势（suite_id 可选叠加；不存在的集返回空趋势 200）。"""
    _, err = _project_for_request(request, project_id)
    if err:
        return err
    days, err = _days(request)
    if err:
        return err
    suite_id, err = _suite_id(request)
    if err:
        return err
    try:
        data = metrics_service.read_trend(project_id, days, suite_id)
    except metrics_service.MetricsUnavailable:
        return _unavailable()
    return Response(api_response(data=data))


@api_view(['GET'])
def metrics_matrix(request, project_id):
    """A-4 测试集×通过率矩阵（行=项目内测试集全集）。"""
    _, err = _project_for_request(request, project_id)
    if err:
        return err
    days, err = _days(request)
    if err:
        return err
    try:
        data = metrics_service.read_matrix(project_id, days)
    except metrics_service.MetricsUnavailable:
        return _unavailable()
    return Response(api_response(data=data))


@api_view(['GET'])
def metrics_health(request, project_id):
    """A-5 元素健康榜 Top10（当前快照，days 仅契约占位）。"""
    _, err = _project_for_request(request, project_id)
    if err:
        return err
    days, err = _days(request)
    if err:
        return err
    try:
        data = metrics_service.read_health(project_id, days)
    except metrics_service.MetricsUnavailable:
        return _unavailable()
    return Response(api_response(data=data))


@api_view(['GET'])
def metrics_stability(request, project_id):
    """A-6 稳定性榜（稳定/不稳定各 TOP3，样本不足为空数组）。"""
    _, err = _project_for_request(request, project_id)
    if err:
        return err
    days, err = _days(request)
    if err:
        return err
    try:
        data = metrics_service.read_stability(project_id, days)
    except metrics_service.MetricsUnavailable:
        return _unavailable()
    return Response(api_response(data=data))
