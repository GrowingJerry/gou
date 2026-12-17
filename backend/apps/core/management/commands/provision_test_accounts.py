import getpass
import sys

from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

from apps.core.accounts import ADMIN_USERNAME
from apps.core.models import PlatformAccount


class Command(BaseCommand):
    help = '幂等初始化测试主管和测试人员，不接管已有账号、不修改密码或项目归属。'

    def add_arguments(self, parser):
        parser.add_argument('--supervisor', required=True)
        parser.add_argument('--tester', required=True)
        parser.add_argument('--password-stdin', action='store_true', help='依次读取主管、人员密码各一行，仅新账号需要')

    def handle(self, *args, **options):
        names = [User.normalize_username(options[key].strip()) for key in ('supervisor', 'tester')]
        if len({name.casefold() for name in names}) != 2 or ADMIN_USERNAME in {name.casefold() for name in names}:
            raise CommandError('账号名必须不同且不能使用固定管理员名称。')
        try:
            for name in names:
                User._meta.get_field('username').clean(name, User(username=name))
            with transaction.atomic():
                for name, role in zip(names, (PlatformAccount.Role.SUPERVISOR, PlatformAccount.Role.TESTER)):
                    user = User.objects.select_for_update().filter(username__iexact=name).first()
                    if user is not None:
                        profile = getattr(user, 'platform_account', None)
                        if (user.username != name or not user.is_active or user.is_staff or user.is_superuser
                                or not profile or profile.role != role or profile.is_fixed_admin or profile.local_demo_only):
                            raise CommandError('已有账号与目标普通业务角色不一致；全部变更已回滚。')
                        continue
                    password = sys.stdin.readline().rstrip('\r\n') if options['password_stdin'] else getpass.getpass(f'{role} 新账号密码：')
                    if not password or len(password) > 128:
                        raise CommandError('密码不能为空或超过 128 个字符。')
                    validate_password(password, User(username=name))
                    user = User.objects.create_user(name, password=password)
                    PlatformAccount.objects.create(user=user, role=role)
        except ValidationError as exc:
            raise CommandError('；'.join(exc.messages)) from exc
        except IntegrityError as exc:
            raise CommandError('账号初始化冲突；请核对后重试。') from exc
        self.stdout.write('两类业务账号已就绪；已有密码、项目成员及负责人未变更。')
