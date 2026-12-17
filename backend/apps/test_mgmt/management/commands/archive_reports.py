"""预览或导出一个项目已超过热保留期的统一报告。"""

import json
import os
from datetime import timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.core.models import Project
from apps.test_mgmt.models import ReportArtifact
from apps.test_mgmt.report_sync import REPORT_HOT_DAYS
from apps.test_mgmt.resources import RESOURCES, resource_row


class Command(BaseCommand):
    help = '预览超过热保留期的已索引报告；指定 --output 才导出 JSONL 快照，保留原报告和证据。'

    def add_arguments(self, parser):
        parser.add_argument('--project', required=True, type=int)
        parser.add_argument('--output', type=Path)

    def handle(self, *args, **options):
        project = options['project']
        if not Project.objects.filter(pk=project).exists():
            raise CommandError('项目不存在')
        archived = ReportArtifact.objects.filter(project_id=project, reported_at__lt=timezone.now() - timedelta(days=REPORT_HOT_DAYS))
        output = options['output']
        if output is None:
            self.stdout.write(f'归档预览：{archived.count()} 条已索引报告')
            return
        count = 0
        temporary = None
        try:
            with NamedTemporaryFile(mode='w', encoding='utf-8', dir=output.parent, delete=False) as handle:
                temporary = Path(handle.name)
                for row in archived.order_by('pk').iterator(chunk_size=300):
                    record = resource_row('reports', row, (*RESOURCES['reports'].extra, 'created_by_id', 'updated_at'))
                    handle.write(json.dumps({'project_id': project, **record}, ensure_ascii=False) + '\n')
                    count += 1
            os.link(temporary, output)
        except OSError as exc:
            raise CommandError(str(exc)) from exc
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
        self.stdout.write(f'已导出 {count} 条报告：{output}')
