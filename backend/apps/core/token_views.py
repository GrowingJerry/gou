from django.core.paginator import EmptyPage, Paginator
from django.http import JsonResponse

from apps.core.accounts import is_supervisor
from apps.core.models import ApiToken, Project
from apps.core.utils.platform import auth_required
from apps.core.utils.response import api_response


def project_tokens(request, pk):
    denied = auth_required(request)
    if denied is not None:
        return denied
    if not is_supervisor(request.user):
        return JsonResponse(api_response(code=403, message='仅测试主管可查看项目令牌'), status=403)
    if request.method != 'GET':
        return JsonResponse(api_response(code=405, message='Method Not Allowed'), status=405)
    if not Project.objects.filter(pk=pk).exists():
        return JsonResponse(api_response(code=404, message='项目不存在'), status=404)
    try:
        page = int(request.GET.get('page', 1))
        page_size = min(100, max(1, int(request.GET.get('page_size', 20))))
        if page < 1:
            raise ValueError
    except (ValueError, TypeError):
        return JsonResponse(api_response(code=400, message='分页参数无效'), status=400)
    fields = ('id', 'project_id', 'subsystem', 'run_id', 'is_active', 'created_by_id',
              'created_at', 'expired_at', 'last_used_at', 'revoked_at')
    tokens = ApiToken.objects.filter(project_id=pk).order_by('-created_at', '-id').values(*fields)
    paginator = Paginator(tokens, page_size)
    try:
        rows = paginator.page(page)
    except EmptyPage:
        return JsonResponse(api_response(code=400, message='分页超出范围'), status=400)
    response = JsonResponse(api_response(data={
        'count': paginator.count, 'page': page, 'page_size': page_size,
        'results': list(rows),
    }))
    response['Cache-Control'] = 'private, no-store'
    return response
