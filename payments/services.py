import calendar
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, Decimal

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from .models import AuditLog, Contract, Installment, Payment

CENT = Decimal("0.01")
ZERO = Decimal("0.00")

INSTALLMENTS_BY_PLAN = {
    Contract.Plan.FULL: (1, 0),
    Contract.Plan.SEMESTER: (2, 5),
    Contract.Plan.MONTHLY: (10, 1),
}


class PaymentError(Exception):
    pass


def add_months(value: date, months: int) -> date:
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def split_amount(total: Decimal, parts: int) -> list[Decimal]:
    """Делит сумму на части до копейки, остаток от округления уходит в последний платёж."""
    if parts < 1:
        raise ValueError("Количество платежей должно быть больше нуля.")
    base = (total / parts).quantize(CENT, rounding=ROUND_DOWN)
    return [base] * (parts - 1) + [total - base * (parts - 1)]


def build_schedule(contract: Contract, first_due_date: date) -> list[Installment]:
    count, step = INSTALLMENTS_BY_PLAN[contract.plan]
    contract.installments.all().delete()
    installments = [
        Installment(contract=contract, number=i + 1, due_date=add_months(first_due_date, i * step), amount=amount)
        for i, amount in enumerate(split_amount(contract.total_amount, count))
    ]
    return Installment.objects.bulk_create(installments)


@transaction.atomic
def create_contract(contract: Contract, first_due_date: date, user) -> Contract:
    contract.save()
    build_schedule(contract, first_due_date)
    AuditLog.objects.create(
        user=user,
        action=AuditLog.Action.CONTRACT_CREATED,
        contract=contract,
        details=f"Стоимость {contract.total_amount} руб., порядок оплаты: {contract.get_plan_display()}",
    )
    return contract


def with_paid_total(contracts):
    return contracts.annotate(
        paid_sum=Sum("payments__amount", filter=Q(payments__status=Payment.Status.POSTED))
    ).prefetch_related("installments")


def paid_total(contract: Contract) -> Decimal:
    # Если договор получен через with_paid_total, сумма уже посчитана в том же запросе
    if hasattr(contract, "paid_sum"):
        result = contract.paid_sum
    else:
        result = contract.payments.filter(status=Payment.Status.POSTED).aggregate(total=Sum("amount"))["total"]
    # SQLite возвращает сумму без копеек (20000 вместо 20000.00)
    return (result or ZERO).quantize(CENT)


@dataclass
class InstallmentState:
    installment: Installment
    paid: Decimal
    status: str

    @property
    def remaining(self) -> Decimal:
        return self.installment.amount - self.paid

    @property
    def status_label(self) -> str:
        return {
            "paid": "Оплачен",
            "partial": "Оплачен частично",
            "overdue": "Просрочен",
            "upcoming": "Ожидается",
        }[self.status]


def schedule_state(contract: Contract, on_date: date, paid: Decimal | None = None) -> list[InstallmentState]:
    """Распределяет оплаты по графику по очереди: сначала гасится самый ранний платёж."""
    available = paid_total(contract) if paid is None else paid
    states = []
    # Порядок по номеру задан в Meta модели, order_by здесь сбросил бы prefetch_related
    for installment in contract.installments.all():
        paid = min(available, installment.amount)
        available -= paid
        if paid == installment.amount:
            status = "paid"
        elif installment.due_date < on_date:
            status = "overdue"
        elif paid > 0:
            status = "partial"
        else:
            status = "upcoming"
        states.append(InstallmentState(installment, paid, status))
    return states


@dataclass
class ContractSummary:
    total: Decimal
    paid: Decimal
    due: Decimal
    debt: Decimal
    remaining: Decimal
    overdue_since: date | None
    next_installment: InstallmentState | None


def contract_summary(contract: Contract, on_date: date) -> ContractSummary:
    paid = paid_total(contract)
    states = schedule_state(contract, on_date, paid)
    due = sum((s.installment.amount for s in states if s.installment.due_date < on_date), ZERO)
    overdue = [s for s in states if s.status == "overdue"]
    upcoming = [s for s in states if s.status in ("upcoming", "partial")]
    return ContractSummary(
        total=contract.total_amount,
        paid=paid,
        due=due,
        debt=max(ZERO, due - paid),
        remaining=max(ZERO, contract.total_amount - paid),
        overdue_since=overdue[0].installment.due_date if overdue else None,
        next_installment=upcoming[0] if upcoming else None,
    )


@transaction.atomic
def register_payment(contract: Contract, *, amount: Decimal, paid_on: date, method: str, transaction_id: str, user) -> Payment:
    contract = Contract.objects.select_for_update().get(pk=contract.pk)
    transaction_id = transaction_id.strip()

    if contract.status == Contract.Status.TERMINATED:
        raise PaymentError("Договор расторгнут, оплата по нему не принимается.")
    if amount <= 0:
        raise PaymentError("Сумма оплаты должна быть больше нуля.")
    if paid_on > timezone.localdate():
        raise PaymentError("Дата оплаты не может быть в будущем.")
    if Payment.objects.filter(transaction_id=transaction_id).exists():
        raise PaymentError(f"Операция {transaction_id} уже проведена. Повторное проведение запрещено.")

    remaining = contract.total_amount - paid_total(contract)
    if amount > remaining:
        raise PaymentError(f"Сумма превышает остаток по договору ({remaining} руб.).")

    payment = Payment.objects.create(
        contract=contract,
        amount=amount,
        paid_on=paid_on,
        method=method,
        transaction_id=transaction_id,
        created_by=user,
    )
    if amount == remaining:
        contract.status = Contract.Status.PAID
        contract.save(update_fields=["status"])

    AuditLog.objects.create(
        user=user,
        action=AuditLog.Action.PAYMENT_POSTED,
        contract=contract,
        details=f"{amount} руб., {payment.get_method_display()}, операция {transaction_id}",
    )
    return payment


@transaction.atomic
def reverse_payment(payment: Payment, *, reason: str, user) -> Payment:
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    reason = reason.strip()

    if not payment.is_posted:
        raise PaymentError("Оплата уже сторнирована.")
    if not reason:
        raise PaymentError("Укажите причину сторнирования.")

    payment.status = Payment.Status.REVERSED
    payment.reversed_by = user
    payment.reversed_at = timezone.now()
    payment.reversal_reason = reason
    payment.save(update_fields=["status", "reversed_by", "reversed_at", "reversal_reason"])

    contract = payment.contract
    if contract.status == Contract.Status.PAID:
        contract.status = Contract.Status.ACTIVE
        contract.save(update_fields=["status"])

    AuditLog.objects.create(
        user=user,
        action=AuditLog.Action.PAYMENT_REVERSED,
        contract=contract,
        details=f"{payment.amount} руб., операция {payment.transaction_id}. Причина: {reason}",
    )
    return payment


@transaction.atomic
def terminate_contract(contract: Contract, *, reason: str, user) -> Contract:
    contract = Contract.objects.select_for_update().get(pk=contract.pk)
    reason = reason.strip()

    if contract.status == Contract.Status.TERMINATED:
        raise PaymentError("Договор уже расторгнут.")
    if not reason:
        raise PaymentError("Укажите основание расторжения.")

    contract.status = Contract.Status.TERMINATED
    contract.save(update_fields=["status"])
    AuditLog.objects.create(
        user=user,
        action=AuditLog.Action.CONTRACT_TERMINATED,
        contract=contract,
        details=f"Основание: {reason}. Оплачено на дату расторжения {paid_total(contract)} руб.",
    )
    return contract


def debtors(on_date: date) -> list[tuple[Contract, ContractSummary]]:
    result = []
    contracts = with_paid_total(Contract.objects.filter(status=Contract.Status.ACTIVE).select_related("student"))
    for contract in contracts:
        summary = contract_summary(contract, on_date)
        if summary.debt > 0:
            result.append((contract, summary))
    return sorted(result, key=lambda item: item[1].debt, reverse=True)


def paid_in_year(contract: Contract, year: int) -> Decimal:
    result = contract.payments.filter(status=Payment.Status.POSTED, paid_on__year=year).aggregate(
        total=Sum("amount")
    )["total"]
    return (result or ZERO).quantize(CENT)
