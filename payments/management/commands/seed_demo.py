from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.utils import timezone

from payments import services
from payments.models import Contract, Student

STUDENTS = [
    ("Кузнецова", "Анна", "Сергеевна", "ЦЭ-24-001", "ЦЭБ-241", "Кузнецова Ольга Петровна"),
    ("Смирнов", "Дмитрий", "Игоревич", "ЦЭ-24-002", "ЦЭБ-241", ""),
    ("Волкова", "Мария", "Андреевна", "ЦЭ-24-003", "ЦЭБ-242", ""),
    ("Орлов", "Никита", "Павлович", "ЦЭ-25-001", "ЦЭБ-251", "Орлов Павел Викторович"),
    ("Лебедева", "Екатерина", "Олеговна", "ЦЭ-25-002", "ЦЭБ-251", ""),
]


class Command(BaseCommand):
    help = "Заполняет базу демонстрационными данными"

    def handle(self, *args, **options):
        if Contract.objects.exists():
            self.stdout.write("Данные уже есть, пропускаю.")
            return

        call_command("setup_roles")
        accountant = self._user("buh", "Бухгалтер", "Ирина", "Соколова")
        self._user("specialist", "Специалист по работе со студентами", "Алексей", "Морозов")

        today = timezone.localdate()
        year_start = date(today.year if today.month >= 9 else today.year - 1, 9, 1)
        academic_year = f"{year_start.year}/{year_start.year + 1}"
        plans = [Contract.Plan.SEMESTER, Contract.Plan.MONTHLY, Contract.Plan.FULL, Contract.Plan.MONTHLY, Contract.Plan.SEMESTER]
        paid_parts = [2, 1, 1, 4, 0]

        for i, (row, plan, parts) in enumerate(zip(STUDENTS, plans, paid_parts), start=1):
            last, first, middle, record_book, group, payer = row
            student = Student.objects.create(
                last_name=last, first_name=first, middle_name=middle, record_book=record_book, group=group,
                email=f"{record_book.lower().replace('-', '')}@student.example.ru",
            )
            contract = services.create_contract(
                Contract(
                    number=f"ДО-{year_start.year}-{i:04d}",
                    student=student,
                    payer_name=payer,
                    academic_year=academic_year,
                    signed_on=year_start - timedelta(days=20),
                    total_amount=Decimal("240000.00"),
                    plan=plan,
                ),
                year_start,
                accountant,
            )
            for installment in contract.installments.all()[:parts]:
                if installment.due_date <= today:
                    services.register_payment(
                        contract,
                        amount=installment.amount,
                        paid_on=installment.due_date - timedelta(days=2),
                        method="sbp",
                        transaction_id=f"SBP{installment.due_date:%Y%m%d}{contract.pk:03d}{installment.number:02d}",
                        user=accountant,
                    )

        self.stdout.write(self.style.SUCCESS("Демонстрационные данные созданы. Пароль пользователей: Demo-pass-2026"))

    def _user(self, username, group, first_name, last_name):
        user = User.objects.create_user(
            username, password="Demo-pass-2026", first_name=first_name, last_name=last_name
        )
        user.groups.add(Group.objects.get(name=group))
        return user
