import getpass

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.core.accounts import ADMIN_USERNAME
from apps.core.models import AccountAudit, PlatformAccount


class Command(BaseCommand):
    help = '离线轮换已初始化的固定管理员密码并使旧会话失效。'

    def add_arguments(self, parser):
        parser.add_argument('--reason', required=True, help='恢复工单或原因，请勿填写密码')

    @transaction.atomic
    def handle(self, *args, **options):
        reason = options['reason'].strip()
        if not reason or len(reason) > 200:
            raise CommandError('请输入不超过 200 字的恢复工单或原因。')
        account = PlatformAccount.objects.select_for_update().select_related('user').filter(
            is_fixed_admin=True, user__username=ADMIN_USERNAME, user__is_active=True,
            role=PlatformAccount.Role.SUPERVISOR,
        ).first()
        if account is None:
            raise CommandError('未找到已初始化且启用的固定管理员。')
        password = getpass.getpass('新管理员密码：')
        if password != getpass.getpass('确认新密码：'):
            raise CommandError('两次密码输入不一致。')
        if len(password) > 128 or account.user.check_password(password):
            raise CommandError('请使用与原密码不同且不超过 128 个字符的新密码。')
        try:
            validate_password(password, account.user)
        except ValidationError as exc:
            raise CommandError('；'.join(exc.messages)) from exc
        account.user.set_password(password)
        account.user.save(update_fields=['password'])
        account.session_version += 1
        account.must_change_password = False
        account.save(update_fields=['session_version', 'must_change_password'])
        AccountAudit.objects.create(target=account.user, action='recover_fixed_admin', detail={
            'source': 'offline_management_command', 'reason': reason,
        })
        self.stdout.write('固定管理员密码已轮换，旧会话已失效。')
