from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

ROLES = {
    "Бухгалтер": [
        "view_student", "add_student",
        "view_contract", "add_contract", "change_contract",
        "view_payment", "add_payment", "change_payment",
        "view_auditlog",
    ],
    "Специалист по работе со студентами": [
        "view_student", "view_contract", "view_payment",
    ],
}


class Command(BaseCommand):
    help = "Создаёт группы пользователей с правами доступа"

    def handle(self, *args, **options):
        for name, codenames in ROLES.items():
            group, _ = Group.objects.get_or_create(name=name)
            permissions = Permission.objects.filter(content_type__app_label="payments", codename__in=codenames)
            group.permissions.set(permissions)
            self.stdout.write(f"{name}: прав доступа — {permissions.count()}")
