from datetime import date

from django.test import Client, TestCase
from django.urls import reverse

from payments.models import AuditLog, Contract, Payment, Student

from .factories import make_contract, make_user, pay


class AccessTests(TestCase):
    def setUp(self):
        self.accountant = make_user("buh")
        self.specialist = make_user("spec", role="Специалист по работе со студентами")
        self.nobody = make_user("guest", role=None)
        self.contract = make_contract(self.accountant)

    def test_anonymous_is_redirected_to_login(self):
        response = self.client.get(reverse("payments:dashboard"))
        self.assertRedirects(response, f"{reverse('login')}?next=/")

    def test_user_without_role_gets_403(self):
        self.client.force_login(self.nobody)
        self.assertEqual(self.client.get(reverse("payments:contract_list")).status_code, 403)

    def test_specialist_can_view_but_not_pay(self):
        self.client.force_login(self.specialist)
        detail = self.client.get(reverse("payments:contract_detail", args=[self.contract.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertNotContains(detail, "Провести оплату")

        response = self.client.post(
            reverse("payments:payment_add", args=[self.contract.pk]),
            {"amount": "100", "paid_on": "2026-09-01", "method": "sbp", "transaction_id": "X1"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Payment.objects.count(), 0)

    def test_specialist_cannot_terminate_contract(self):
        self.client.force_login(self.specialist)
        detail = self.client.get(reverse("payments:contract_detail", args=[self.contract.pk]))
        self.assertNotContains(detail, "Расторжение договора")
        response = self.client.post(reverse("payments:contract_terminate", args=[self.contract.pk]), {"reason": "x"})
        self.assertEqual(response.status_code, 403)
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, Contract.Status.ACTIVE)

    def test_specialist_cannot_open_audit_log(self):
        self.client.force_login(self.specialist)
        self.assertEqual(self.client.get(reverse("payments:audit_log")).status_code, 403)

    def test_post_without_csrf_token_is_rejected(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.accountant)
        response = client.post(
            reverse("payments:payment_add", args=[self.contract.pk]),
            {"amount": "100", "paid_on": "2026-09-01", "method": "sbp", "transaction_id": "X1"},
        )
        self.assertEqual(response.status_code, 403)


class AccountantFlowTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.client.force_login(self.user)

    def test_create_student_and_contract(self):
        self.client.post(
            reverse("payments:student_create"),
            {"last_name": "Петрова", "first_name": "Анна", "record_book": "ЦЭ-1", "group": "ЦЭБ-251"},
        )
        student = Student.objects.get(record_book="ЦЭ-1")
        response = self.client.post(
            reverse("payments:contract_create"),
            {
                "number": "ДО-2026-0100",
                "student": student.pk,
                "academic_year": "2026/2027",
                "signed_on": "2026-08-20",
                "total_amount": "240000.00",
                "plan": "monthly",
                "first_due_date": "2026-09-01",
            },
        )
        contract = Contract.objects.get(number="ДО-2026-0100")
        self.assertRedirects(response, reverse("payments:contract_detail", args=[contract.pk]))
        self.assertEqual(contract.installments.count(), 10)

    def test_contract_form_validates_dates_and_year(self):
        student = Student.objects.create(last_name="Петрова", first_name="Анна", record_book="ЦЭ-2", group="ЦЭБ-251")
        response = self.client.post(
            reverse("payments:contract_create"),
            {
                "number": "ДО-X",
                "student": student.pk,
                "academic_year": "2026-27",
                "signed_on": "2026-08-20",
                "total_amount": "0",
                "plan": "full",
                "first_due_date": "2026-08-01",
            },
        )
        form = response.context["form"]
        self.assertIn("academic_year", form.errors)
        self.assertIn("total_amount", form.errors)
        self.assertIn("first_due_date", form.errors)
        self.assertFalse(Contract.objects.exists())

    def test_payment_through_form(self):
        contract = make_contract(self.user)
        url = reverse("payments:payment_add", args=[contract.pk])
        data = {"amount": "60000.00", "paid_on": "2026-08-30", "method": "card", "transaction_id": "CARD-77"}

        response = self.client.post(url, data, follow=True)
        self.assertContains(response, "Оплата 60000.00 руб. проведена.")

        response = self.client.post(url, data)
        self.assertContains(response, "уже проведена")
        self.assertEqual(Payment.objects.count(), 1)

    def test_reversal_through_form(self):
        contract = make_contract(self.user)
        payment = pay(contract, self.user, "1000.00")
        response = self.client.post(
            reverse("payments:payment_reverse", args=[payment.pk]), {"reason": "Ошибка в сумме"}, follow=True
        )
        self.assertContains(response, "сторнирована")
        payment.refresh_from_db()
        self.assertFalse(payment.is_posted)

    def test_termination_through_form(self):
        contract = make_contract(self.user)
        url = reverse("payments:contract_terminate", args=[contract.pk])
        response = self.client.post(url, {"reason": "Приказ об отчислении"}, follow=True)
        self.assertContains(response, "расторгнут")
        self.assertNotContains(response, "Провести оплату")
        contract.refresh_from_db()
        self.assertEqual(contract.status, Contract.Status.TERMINATED)

    def test_debtors_csv_export(self):
        contract = make_contract(self.user, total="100000.00", plan="full")
        response = self.client.get(reverse("payments:debtors"), {"format": "csv"})
        content = response.content.decode("utf-8-sig")
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("Договор;Студент;Группа;Задолженность", content)
        self.assertIn(f"{contract.number};Иванов Иван;ЦЭБ-241;100000,00;01.09.2026", content)

        entry = AuditLog.objects.get(action=AuditLog.Action.DEBTORS_EXPORTED)
        self.assertEqual(entry.user, self.user)
        self.assertIsNone(entry.contract)
        self.assertIn("строк: 1", entry.details)
        self.assertContains(self.client.get(reverse("payments:audit_log")), "Выгружен список должников")

    def test_debtors_page_is_not_logged(self):
        self.client.get(reverse("payments:debtors"))
        self.assertFalse(AuditLog.objects.filter(action=AuditLog.Action.DEBTORS_EXPORTED).exists())

    def test_tax_certificate(self):
        contract = make_contract(self.user)
        pay(contract, self.user, "60000.00", paid_on=date(2026, 8, 30))
        response = self.client.get(reverse("payments:tax_certificate", args=[contract.pk]), {"year": 2026})
        self.assertContains(response, "Справка об оплате образовательных услуг")
        self.assertContains(response, "60\u00a0000,00\u00a0₽")

    def test_tax_certificate_requires_valid_year(self):
        contract = make_contract(self.user)
        response = self.client.get(reverse("payments:tax_certificate", args=[contract.pk]), {"year": "abc"})
        self.assertRedirects(response, reverse("payments:contract_detail", args=[contract.pk]))

    def test_contract_list_is_paginated_and_keeps_filter(self):
        for i in range(55):
            make_contract(self.user, number=f"ДО-{i:03}")
        response = self.client.get(reverse("payments:contract_list"), {"query": "ДО-0"})
        self.assertEqual(len(response.context["contracts"]), 50)
        self.assertContains(response, "Страница 1 из 2, всего договоров: 55")
        self.assertContains(response, "?query=%D0%94%D0%9E-0&amp;page=2")

        response = self.client.get(reverse("payments:contract_list"), {"query": "ДО-0", "page": 2})
        self.assertEqual(len(response.context["contracts"]), 5)

    def test_search_contracts(self):
        make_contract(self.user, number="ДО-111")
        response = self.client.get(reverse("payments:contract_list"), {"query": "ЦЭБ-241"})
        self.assertContains(response, "ДО-111")
        response = self.client.get(reverse("payments:contract_list"), {"query": "Сидоров"})
        self.assertContains(response, "Договоры не найдены.")
