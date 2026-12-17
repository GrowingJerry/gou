from django.core.paginator import EmptyPage, Paginator
from django.http import JsonResponse

from apps.core.accounts import is_supervisor
from apps.core.models import PlatformAuditEvent
from apps.core.utils.platform import accessible_projects, auth_required
from apps.core.utils.response import api_response


def platform_audit_events(request):
    denied = auth_required(request)
    if denied is not None:
        return denied
    if request.method != 'GET':
        return JsonResponse(api_response(code=405, message='Method Not Allowed'), status=405)
    events = PlatformAuditEvent.objects.all()
    if not is_supervisor(request.user):
        events = events.filter(project__in=accessible_projects(request.user))
    try:
        if 'project_id' in request.GET:
            project_id = request.GET['project_id']
            if not project_id.isascii() or not project_id.isdigit() or not 0 < int(project_id) <= 9223372036854775807:
                raise ValueError
            events = events.filter(project_id=int(project_id))
        if 'trace_id' in request.GET:
            trace_id = request.GET['trace_id']
            if len(trace_id) != 32 or any(c not in '0123456789abcdef' for c in trace_id):
                raise ValueError
            events = events.filter(trace_id=trace_id)
    except (ValueError, TypeError):
        return JsonResponse(api_response(code=400, message='筛选参数无效'), status=400)
    try:
        page = int(request.GET.get('page', 1))
        page_size = min(100, max(1, int(request.GET.get('page_size', 20))))
        if page < 1:
            raise ValueError
    except (ValueError, TypeError):
        return JsonResponse(api_response(code=400, message='分页参数无效'), status=400)
    paginator = Paginator(events, page_size)
    try:
        rows = paginator.page(page)
    except EmptyPage:
        return JsonResponse(api_response(code=400, message='分页超出范围'), status=400)
    fields = ('id', 'project_id', 'actor_id', 'action', 'object_type', 'object_id', 'result',
              'ip', 'user_agent', 'trace_id', 'detail', 'created_at')
    return JsonResponse(api_response(data={
        'count': paginator.count, 'page': page, 'page_size': page_size,
        'results': [{field: getattr(event, field) for field in fields} for event in rows],
    }))
