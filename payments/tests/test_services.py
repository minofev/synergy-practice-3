from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.test import TestCase

from payments import services
from payments.models import AuditLog, Contract, Payment

from .factories import make_contract, make_user, pay

TODAY = date(2026, 12, 8)


class SplitAmountTests(TestCase):
    def test_sum_of_parts_equals_total(self):
        parts = services.split_amount(Decimal("100000.00"), 3)
        self.assertEqual(parts, [Decimal("33333.33"), Decimal("33333.33"), Decimal("33333.34")])
        self.assertEqual(sum(parts), Decimal("100000.00"))

    def test_single_part(self):
        self.assertEqual(services.split_amount(Decimal("500.50"), 1), [Decimal("500.50")])

    def test_zero_parts_is_error(self):
        with self.assertRaises(ValueError):
            services.split_amount(Decimal("1.00"), 0)


class AddMonthsTests(TestCase):
    def test_end_of_month_is_clamped(self):
        self.assertEqual(services.add_months(date(2026, 1, 31), 1), date(2026, 2, 28))

    def test_year_rollover(self):
        self.assertEqual(services.add_months(date(2026, 9, 1), 5), date(2027, 2, 1))


class ScheduleTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def test_plans_create_expected_number_of_installments(self):
        expected = {Contract.Plan.FULL: 1, Contract.Plan.SEMESTER: 2, Contract.Plan.MONTHLY: 10}
        for i, (plan, count) in enumerate(expected.items()):
            contract = make_contract(self.user, number=f"ДО-{i}", plan=plan)
            self.assertEqual(contract.installments.count(), count)
            self.assertEqual(sum(x.amount for x in contract.installments.all()), contract.total_amount)

    def test_semester_due_dates(self):
        contract = make_contract(self.user)
        dates = list(contract.installments.values_list("due_date", flat=True))
        self.assertEqual(dates, [date(2026, 9, 1), date(2027, 2, 1)])

    def test_contract_creation_is_logged(self):
        contract = make_contract(self.user)
        self.assertTrue(AuditLog.objects.filter(contract=contract, action=AuditLog.Action.CONTRACT_CREATED).exists())


class SummaryTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.contract = make_contract(self.user, total="100000.00", plan=Contract.Plan.MONTHLY)

    def test_debt_without_payments(self):
        summary = services.contract_summary(self.contract, TODAY)
        # к 08.12 наступили сроки сентября, октября, ноября и декабря
        self.assertEqual(summary.due, Decimal("40000.00"))
        self.assertEqual(summary.debt, Decimal("40000.00"))
        self.assertEqual(summary.overdue_since, date(2026, 9, 1))

    def test_payments_cover_earliest_installments_first(self):
        pay(self.contract, self.user, "25000.00")
        states = services.schedule_state(self.contract, TODAY)
        self.assertEqual([s.status for s in states[:4]], ["paid", "paid", "overdue", "overdue"])
        self.assertEqual(states[2].paid, Decimal("5000.00"))
        self.assertEqual(services.contract_summary(self.contract, TODAY).debt, Decimal("15000.00"))

    def test_partial_payment_of_future_installment(self):
        pay(self.contract, self.user, "45000.00")
        state = services.schedule_state(self.contract, TODAY)[4]
        self.assertEqual(state.status, "partial")
        self.assertEqual(state.remaining, Decimal("5000.00"))

    def test_reversed_payments_are_not_counted(self):
        payment = pay(self.contract, self.user, "40000.00")
        services.reverse_payment(payment, reason="Ошибочный договор", user=self.user)
        self.assertEqual(services.contract_summary(self.contract, TODAY).paid, Decimal("0.00"))

    def test_debtors_sorted_by_debt(self):
        other = make_contract(self.user, number="ДО-2", total="300000.00", plan=Contract.Plan.FULL)
        result = services.debtors(TODAY)
        self.assertEqual([c.pk for c, _ in result], [other.pk, self.contract.pk])

    def test_paid_contract_is_not_debtor(self):
        pay(self.contract, self.user, "100000.00")
        self.assertEqual(services.debtors(TODAY), [])

    def test_debtors_query_count_does_not_grow(self):
        for i in range(5):
            contract = make_contract(self.user, number=f"ДО-Н{i}", total="100000.00", plan=Contract.Plan.MONTHLY)
            pay(contract, self.user, f"{(i + 1) * 5000}.00", transaction_id=f"N{i}")
        pay(self.contract, self.user, "15000.00", transaction_id="N-reversed")
        services.reverse_payment(Payment.objects.get(transaction_id="N-reversed"), reason="тест", user=self.user)

        # договоры, студенты и сумма оплат одним запросом, график вторым
        with self.assertNumQueries(2):
            result = services.debtors(TODAY)

        self.assertEqual(len(result), 6)
        for contract, summary in result:
            fresh = Contract.objects.get(pk=contract.pk)
            self.assertEqual(summary, services.contract_summary(fresh, TODAY))


class TerminateContractTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.contract = make_contract(self.user)

    def test_terminated_contract_is_logged_and_closed_for_payments(self):
        pay(self.contract, self.user, "20000.00")
        services.terminate_contract(self.contract, reason="Приказ об отчислении № 15", user=self.user)

        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, Contract.Status.TERMINATED)
        entry = AuditLog.objects.get(action=AuditLog.Action.CONTRACT_TERMINATED)
        self.assertIn("Приказ об отчислении № 15", entry.details)
        self.assertIn("20000.00", entry.details)
        with self.assertRaises(services.PaymentError):
            pay(self.contract, self.user, "1000.00")

    def test_reason_is_required(self):
        with self.assertRaises(services.PaymentError):
            services.terminate_contract(self.contract, reason="  ", user=self.user)
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, Contract.Status.ACTIVE)

    def test_second_termination_is_rejected(self):
        services.terminate_contract(self.contract, reason="Заявление", user=self.user)
        with self.assertRaises(services.PaymentError):
            services.terminate_contract(self.contract, reason="Заявление", user=self.user)


class RegisterPaymentTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.contract = make_contract(self.user, total="120000.00")

    def test_payment_is_posted_and_logged(self):
        payment = pay(self.contract, self.user, "60000.00")
        self.assertEqual(payment.status, Payment.Status.POSTED)
        self.assertEqual(payment.created_by, self.user)
        self.assertTrue(AuditLog.objects.filter(action=AuditLog.Action.PAYMENT_POSTED).exists())

    def test_duplicate_transaction_is_rejected(self):
        pay(self.contract, self.user, "1000.00", transaction_id="SBP-1")
        with self.assertRaisesMessage(services.PaymentError, "уже проведена"):
            pay(self.contract, self.user, "1000.00", transaction_id=" SBP-1 ")
        self.assertEqual(Payment.objects.count(), 1)

    def test_overpayment_is_rejected(self):
        pay(self.contract, self.user, "100000.00")
        with self.assertRaisesMessage(services.PaymentError, "превышает остаток"):
            pay(self.contract, self.user, "20000.01")

    def test_future_date_is_rejected(self):
        with self.assertRaisesMessage(services.PaymentError, "в будущем"):
            pay(self.contract, self.user, "100.00", paid_on=date.today() + timedelta(days=1))

    def test_terminated_contract_does_not_accept_payments(self):
        self.contract.status = Contract.Status.TERMINATED
        self.contract.save()
        with self.assertRaisesMessage(services.PaymentError, "расторгнут"):
            pay(self.contract, self.user, "100.00")

    def test_full_payment_closes_contract_and_reversal_reopens(self):
        payment = pay(self.contract, self.user, "120000.00")
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, Contract.Status.PAID)

        services.reverse_payment(payment, reason="Возврат по заявлению", user=self.user)
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, Contract.Status.ACTIVE)

    def test_payment_is_rolled_back_if_audit_fails(self):
        with mock.patch.object(AuditLog.objects, "create", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                pay(self.contract, self.user, "100.00")
        self.assertEqual(Payment.objects.count(), 0)


class ReversePaymentTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.payment = pay(make_contract(self.user), self.user, "500.00")

    def test_reason_is_required(self):
        with self.assertRaisesMessage(services.PaymentError, "причину"):
            services.reverse_payment(self.payment, reason="  ", user=self.user)

    def test_second_reversal_is_rejected(self):
        services.reverse_payment(self.payment, reason="Ошибка", user=self.user)
        with self.assertRaisesMessage(services.PaymentError, "уже сторнирована"):
            services.reverse_payment(self.payment, reason="Ошибка", user=self.user)

    def test_reversal_keeps_payment_record(self):
        services.reverse_payment(self.payment, reason="Ошибка", user=self.user)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.REVERSED)
        self.assertEqual(self.payment.reversed_by, self.user)
        self.assertEqual(self.payment.reversal_reason, "Ошибка")


class TaxCertificateDataTests(TestCase):
    def test_only_posted_payments_of_the_year(self):
        user = make_user()
        contract = make_contract(user, total="300000.00", plan=Contract.Plan.MONTHLY)
        pay(contract, user, "30000.00", paid_on=date(2025, 12, 20))
        pay(contract, user, "30000.00", paid_on=date(2026, 1, 20))
        reversed_payment = pay(contract, user, "30000.00", paid_on=date(2026, 2, 20))
        services.reverse_payment(reversed_payment, reason="Ошибка", user=user)

        self.assertEqual(services.paid_in_year(contract, 2026), Decimal("30000.00"))
        self.assertEqual(services.paid_in_year(contract, 2025), Decimal("30000.00"))
