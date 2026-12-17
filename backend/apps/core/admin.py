from django.contrib import admin
from django.contrib.auth.models import Group, User

# 账号只从平台用户管理维护，避免旧 Django 后台绕过固定账号和软删除约束。
admin.site.unregister([User, Group])
