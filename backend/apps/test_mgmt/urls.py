from django.urls import include, path
from .knowledge_import import knowledge_import
from .notification_views import preferences
from . import actions, assistance, resources, documents, worklogs, integrations, pm

urlpatterns = [
    path("notification-preferences/", preferences),
    path("pm/", pm.read),
    path("pm/commands/", pm.command),
    path("pm/backup/", pm.backup),
    path("pm/restore/", pm.restore),
    path("pm/<int:project_id>/attachments/<uuid:key>/", pm.attachment),
    path("workspace/", worklogs.overview),
    path("integrations/tdsp/entry/", integrations.document_entry),
    path("<int:project_id>/knowledge/import/preview/", knowledge_import, {"action": "preview"}),
    path("<int:project_id>/knowledge/import/confirm/", knowledge_import, {"action": "confirm"}),
    path("<int:project_id>/assistance/", assistance.assistance),
    path("<int:project_id>/assistance/decisions/", assistance.decide),
    path("<int:project_id>/integrations/<slug:source>/", integrations.integration),
    path("<int:project_id>/integrations/tdsp/<int:pk>/revision/", integrations.integration, {"source": "tdsp"}),
    path("<int:project_id>/integrations/zentao/<int:pk>/case/", integrations.integration, {"source": "zentao"}),
    path("<int:project_id>/todos/<int:pk>/work-logs/", worklogs.task_logs),
    path("<int:project_id>/work-logs/", worklogs.project_logs),
    path("<int:project_id>/work-logs/<int:pk>/", worklogs.project_logs),
    path("<int:project_id>/documents/<int:pk>/revision/", documents.document),
    path("<int:project_id>/delivery/", include("apps.test_mgmt.delivery_urls")),
    path("<int:project_id>/factory/", include("apps.test_mgmt.factory_urls")),
    path("<int:project_id>/contracts/", include("apps.api_test.contract_urls")),
    path("<int:project_id>/expert/", include("apps.test_mgmt.expert_urls")),
    path("<int:project_id>/snapshot/", actions.snapshot),
    path("<int:project_id>/actions/<slug:action>/", actions.run),
    path("<int:project_id>/<slug:key>/", resources.resource),
    path("<int:project_id>/<slug:key>/<int:pk>/", resources.resource),
]
