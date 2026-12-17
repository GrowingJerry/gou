from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.core.models import AccountAudit, PlatformAccount


class Command(BaseCommand):
    help = '逐账号盘点无业务档案的 Django staff；默认 dry-run，显式指定用户名和角色才可迁移。'

    def add_arguments(self, parser):
        parser.add_argument('--username', help='精确匹配待迁移的账号名')
        parser.add_argument('--role', choices=PlatformAccount.Role.values)
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        username, role = options['username'], options['role']
        if options['apply'] and (not username or not role):
            raise CommandError('--apply 必须同时指定 --username 和 --role；禁止批量隐式提权。')
        if role and not username:
            raise CommandError('--role 必须与 --username 一起指定。')
        with transaction.atomic():
            users = User.objects.filter(is_staff=True, platform_account__isnull=True).order_by('pk')
            if options['apply']:
                users = users.select_for_update(of=('self',))
            if username:
                users = users.filter(username=username)
            users = list(users)
            if username and not users:
                raise CommandError('未找到指定的无业务档案 staff 账号；已有业务档案不会被覆盖。')
            for user in users:
                self.stdout.write(f'id={user.pk} username={user.username} active={user.is_active} '
                                  f'staff={user.is_staff} superuser={user.is_superuser} '
                                  f'current_role=unassigned target_role={role or "unspecified"}')
                if options['apply']:
                    PlatformAccount.objects.create(user=user, role=role)
                    AccountAudit.objects.create(target=user, action='migrate_legacy_staff', detail={
                        'source': 'management_command', 'username': user.username,
                        'previous_role': None, 'role': role,
                        'is_staff': user.is_staff, 'is_superuser': user.is_superuser,
                    })
        self.stdout.write(f'{"APPLIED" if options["apply"] else "DRY-RUN"}: {len(users)} account(s)')
