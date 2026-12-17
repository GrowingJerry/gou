"""接口集合后台执行：把长耗时集合执行移出请求线程，结果仍落 ApiRun + 统一报告索引。"""

import logging
from django_q.tasks import async_task
from django.db import transaction

from django.contrib.auth.models import User
from django.db import close_old_connections

from apps.api_test.models import ApiEnvironment, ApiRun
from apps.api_test.perf_inputs import manual_snapshot
from apps.api_test.runner import execute
from apps.api_test.sample_manifest import manual_sample_manifest
from apps.core.models import Project
from apps.test_mgmt.models import DataSet

logger = logging.getLogger(__name__)


def schedule_api_execution(run_id, user_id, project_id, environment_id, dataset_id):
    return async_task('apps.test_mgmt.api_background._execute', run_id, user_id,
                      project_id, environment_id, dataset_id)


def _execute(run_id, user_id, project_id, environment_id, dataset_id):
    close_old_connections()
    try:
        if not ApiRun.objects.filter(pk=run_id, status='queued').update(status='running'):
            return
        run = ApiRun.objects.select_related('collection').get(pk=run_id)
        project = Project.objects.get(pk=project_id)
        environment = ApiEnvironment.objects.get(pk=environment_id)
        dataset = DataSet.objects.get(pk=dataset_id) if dataset_id else None
        collection = run.collection
        sample = manual_sample_manifest(dataset)
        reads = []
        results = execute(project, collection, environment, dataset, passed_reads=reads)
        skipped = sum(item["outcome"] == "skipped" for item in results)
        total, passed = len(results) - skipped, sum(item["passed"] for item in results)
        duration = round(sum(item["ms"] for item in results))
        state = "unconfirmed" if any(item["outcome"] == "unconfirmed" for item in results) else None
        status = state or ("passed" if passed == total else "failed")
        summary = {
            "checks": results,
            "skipped": skipped,
            "collection_id": collection.pk,
            "environment_id": environment.pk,
            "sample": sample,
            "background": True,
        }
        run.total = total
        run.passed = passed
        run.failed = total - passed
        run.duration_ms = duration
        run.status = status
        run.summary = summary
        run.perf_snapshot = manual_snapshot(
            project, collection, environment, results, reads, sample=sample
        )
        from .actions import publish_report

        with transaction.atomic():
            run.save(update_fields=['total', 'passed', 'failed', 'duration_ms', 'status',
                                    'summary', 'perf_snapshot', 'updated_at'])
            publish_report(User.objects.get(pk=user_id), project, 'api', collection.name,
                           run.pk, total, passed, duration, summary, state=state)
    except Exception:
        logger.exception("接口集合后台执行失败: run_id=%s", run_id)
        ApiRun.objects.filter(pk=run_id).update(status="failed")
    finally:
        close_old_connections()
