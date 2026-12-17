from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "待办仅在站内展示，保留旧调度命令入口。"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        self.stdout.write(f"dry_run={options['dry_run']} eligible=0 sent=0 skipped=0 failed=0")
