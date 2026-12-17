from django.http import JsonResponse
from django.views.decorators.http import require_http_methods

from apps.core.utils.platform import auth_required, parse_json
from apps.core.utils.response import api_response
from .models import NotificationPreference


@require_http_methods(["GET", "PATCH"])
def preferences(request):
    error = auth_required(request)
    if error is not None:
        return error
    if not request.user.is_active:
        return JsonResponse(api_response(code=403, message="账号已停用"), status=403)
    if request.method == "PATCH":
        data, error = parse_json(request)
        if error is not None:
            return error
        if set(data) != {"mode"} or data.get("mode") not in NotificationPreference.Mode.values:
            return JsonResponse(api_response(code=400, message="mode 必须为 important、all 或 off"), status=400)
        preference, _ = NotificationPreference.objects.update_or_create(
            user=request.user, defaults={"mode": data["mode"]},
        )
        mode = preference.mode
    else:
        mode = NotificationPreference.objects.filter(user=request.user).values_list("mode", flat=True).first() or "all"
    return JsonResponse(api_response(data={"mode": mode}))
