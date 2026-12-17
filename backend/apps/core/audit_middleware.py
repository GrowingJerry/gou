import uuid

from apps.core.audit_writer import write_audit_event


class PlatformAuditMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = getattr(request, 'user', None)
        request.audit_actor = user if user and user.is_authenticated else None

    def __call__(self, request):
        request.audit_trace_id = uuid.uuid4().hex
        response = self.get_response(request)
        response['X-Request-ID'] = request.audit_trace_id
        match = getattr(request, 'resolver_match', None)
        from apps.core.views import login_view

        is_login = bool(match and match.func == login_view and request.method == 'POST')
        user = getattr(request, 'user', None)
        actor = user if user and user.is_authenticated else getattr(request, 'audit_actor', None)
        detail = {'method': request.method, 'status_code': response.status_code,
                  'route': match.route if match else ''}
        common = {'actor': actor, 'project': getattr(request, 'audit_project', None), 'detail': detail}
        if is_login:
            success = 200 <= response.status_code < 300 and user and user.is_authenticated
            write_audit_event(request, action='login', result='success' if success else 'failure', **common)
        if response.status_code in (401, 403):
            write_audit_event(request, action='access_denied', result='denied', **common)
        if not is_login and request.path.startswith('/api/') and (actor or getattr(request, 'auth', None)) and request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            write_audit_event(request, action='api_write',
                              result='success' if response.status_code < 400 else 'failure', **common)
        return response
