from django.urls import path
from apps.test_mgmt.actions import run

urlpatterns = [path("<int:project_id>/execute/", run, {"action": "perf"})]
