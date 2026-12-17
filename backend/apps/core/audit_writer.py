import ipaddress
import logging
import uuid

from apps.core.models import PlatformAuditEvent, Project

logger = logging.getLogger(__name__)
DETAIL_LIMITS = {'method': 10, 'route': 200, 'status_code': 3}


def write_audit_event(request, *, action, result, actor=None, project=None, detail=None):
    clean = {}
    for key, limit in DETAIL_LIMITS.items():
        value = (detail or {}).get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            clean[key] = str(value)[:limit]
    try:
        ip = str(ipaddress.ip_address(request.META.get('REMOTE_ADDR', '')))
    except ValueError:
        ip = None
    trace = getattr(request, 'audit_trace_id', '')
    if not isinstance(trace, str) or len(trace) != 32 or any(c not in '0123456789abcdef' for c in trace):
        trace = uuid.uuid4().hex
    user_agent = request.META.get('HTTP_USER_AGENT', '')[:1024]
    browser = next((name for marker, name in (
        ('Edg/', 'Edge'), ('Firefox/', 'Firefox'), ('Chrome/', 'Chrome'),
        ('Safari/', 'Safari'),
    ) if marker in user_agent), '')
    try:
        return PlatformAuditEvent.objects.create(
            project=project if isinstance(project, Project) and project.pk else None,
            actor=actor if actor and actor.is_authenticated and actor.pk else None,
            action=action[:50], object_type='http_request', object_id='', result=result[:20],
            ip=ip, user_agent=browser,
            trace_id=trace, detail=clean,
        )
    except Exception:
        logger.error('Platform audit event persistence failed')
        return None
