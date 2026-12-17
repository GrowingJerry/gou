from django.urls import path

from .contract_views import workspace

urlpatterns = [
    path("", workspace, {"endpoint": "catalog"}),
    path("imports/", workspace, {"endpoint": "imports"}),
    path("imports/<int:pk>/", workspace, {"endpoint": "import"}),
    path("imports/<int:pk>/apply/", workspace, {"endpoint": "apply"}),
    path("operations/<int:pk>/samples/", workspace, {"endpoint": "samples"}),
    path("scenarios/", workspace, {"endpoint": "scenarios"}),
    path("scenarios/<int:pk>/", workspace, {"endpoint": "scenario"}),
    path("scenarios/<int:pk>/runs/preview/", workspace, {"endpoint": "preflight"}),
    path("scenarios/<int:pk>/runs/", workspace, {"endpoint": "execute"}),
    path("runs/", workspace, {"endpoint": "runs"}),
    path("runs/<int:pk>/", workspace, {"endpoint": "run"}),
]
