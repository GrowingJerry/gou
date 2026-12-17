import getpass
import sys

from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

from apps.core.accounts import ADMIN_USERNAME, loopback_deployment
from apps.core.models import PlatformAccount


class Command(BaseCommand):
    help = '一次性初始化固定管理员，不重置已有管理员，不授予 Django 后台权限。'

    def add_arguments(self, parser):
        parser.add_argument('--password-stdin', action='store_true', help='从标准输入读取一行密码')
        parser.add_argument('--adopt-user-id', type=int, help='显式保留既有同名普通账号及其项目')
        parser.add_argument('--local-demo', action='store_true', help='仅在只允许回环主机的隔离演示中允许演示密码')

    def handle(self, *args, **options):
        if PlatformAccount.objects.filter(is_fixed_admin=True).exists():
            self.stdout.write('固定管理员已初始化；账号及密码未变更。')
            return
        demo = options['local_demo']
        if demo and not loopback_deployment():
            raise CommandError('本机演示要求 ALLOWED_HOSTS 仅包含回环地址，并将监听端口绑定本机。')
        password = sys.stdin.readline().rstrip('\r\n') if options['password_stdin'] else getpass.getpass('管理员密码：')
        if not password or len(password) > 128:
            raise CommandError('密码不能为空或超过 128 个字符')
        if not demo:
            try:
                validate_password(password, User(username=ADMIN_USERNAME))
            except ValidationError as exc:
                raise CommandError('；'.join(exc.messages)) from exc
        try:
            with transaction.atomic():
                user = User.objects.select_for_update().filter(username__iexact=ADMIN_USERNAME).first()
                expected = options['adopt_user_id']
                if user is not None:
                    if (user.pk != expected or user.username != ADMIN_USERNAME or not user.is_active or
                            user.is_staff or user.is_superuser or not user.check_password(password)):
                        raise CommandError('已存在同名账号；请核对账号 ID、当前密码及普通账号状态。未作变更。')
                    if PlatformAccount.objects.filter(user=user).exists():
                        raise CommandError('不能重新指定已配置的平台账号。')
                    # 初始化是提权边界；使用新盐使旧会话失效，不改变用户输入的密码。
                    user.set_password(password)
                    user.save(update_fields=['password'])
                elif expected is not None:
                    raise CommandError('未找到要求保留的账号。未作变更。')
                else:
                    user = User.objects.create_user(ADMIN_USERNAME, password=password)
                PlatformAccount.objects.create(user=user, role=PlatformAccount.Role.SUPERVISOR,
                                               is_fixed_admin=True, local_demo_only=demo)
        except IntegrityError as exc:
            raise CommandError('初始化并发冲突；请重新核对初始化结果。') from exc
        self.stdout.write('固定管理员已就绪；未授予 Django 后台权限。')
