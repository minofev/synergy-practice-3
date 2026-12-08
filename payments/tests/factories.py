from datetime import date
from decimal import Decimal
from io import StringIO

from django.contrib.auth.models import Group, User
from django.core.management import call_command

from payments import services
from payments.models import Contract, Student


def make_user(username="buh", role="Бухгалтер"):
    call_command("setup_roles", stdout=StringIO())
    user = User.objects.create_user(username, password="Test-pass-2026")
    if role:
        user.groups.add(Group.objects.get(name=role))
    return user


def make_contract(user, *, number="ДО-1", total="120000.00", plan=Contract.Plan.SEMESTER, first_due=date(2026, 9, 1)):
    student, _ = Student.objects.get_or_create(
        record_book=f"RB-{number}",
        defaults={"last_name": "Иванов", "first_name": "Иван", "group": "ЦЭБ-241", "email": "ivanov@example.ru"},
    )
    contract = Contract(
        number=number,
        student=student,
        academic_year="2026/2027",
        signed_on=date(2026, 8, 15),
        total_amount=Decimal(total),
        plan=plan,
    )
    return services.create_contract(contract, first_due, user)


def pay(contract, user, amount, paid_on=date(2026, 8, 30), transaction_id=None):
    return services.register_payment(
        contract,
        amount=Decimal(amount),
        paid_on=paid_on,
        method="sbp",
        transaction_id=transaction_id or f"T-{contract.pk}-{amount}-{paid_on:%Y%m%d}",
        user=user,
    )
