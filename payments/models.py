from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models

MIN_AMOUNT = MinValueValidator(Decimal("0.01"))


class Student(models.Model):
    last_name = models.CharField("Фамилия", max_length=60)
    first_name = models.CharField("Имя", max_length=60)
    middle_name = models.CharField("Отчество", max_length=60, blank=True)
    record_book = models.CharField("Номер зачётной книжки", max_length=20, unique=True)
    group = models.CharField("Группа", max_length=30)
    email = models.EmailField("Электронная почта", blank=True)

    class Meta:
        ordering = ["last_name", "first_name"]
        verbose_name = "студент"
        verbose_name_plural = "студенты"

    def __str__(self):
        return f"{self.full_name} ({self.group})"

    @property
    def full_name(self):
        return " ".join(part for part in (self.last_name, self.first_name, self.middle_name) if part)


class Contract(models.Model):
    class Plan(models.TextChoices):
        FULL = "full", "Единовременно"
        SEMESTER = "semester", "По семестрам"
        MONTHLY = "monthly", "Ежемесячно (рассрочка)"

    class Status(models.TextChoices):
        ACTIVE = "active", "Действует"
        PAID = "paid", "Оплачен полностью"
        TERMINATED = "terminated", "Расторгнут"

    number = models.CharField("Номер договора", max_length=30, unique=True)
    student = models.ForeignKey(Student, on_delete=models.PROTECT, related_name="contracts", verbose_name="Студент")
    payer_name = models.CharField(
        "Плательщик",
        max_length=150,
        blank=True,
        help_text="Заполняется, если оплачивает не сам студент (например, родитель)",
    )
    academic_year = models.CharField(
        "Учебный год",
        max_length=9,
        validators=[RegexValidator(r"^\d{4}/\d{4}$", "Укажите учебный год в формате 2026/2027.")],
    )
    signed_on = models.DateField("Дата заключения")
    total_amount = models.DecimalField("Стоимость обучения", max_digits=12, decimal_places=2, validators=[MIN_AMOUNT])
    plan = models.CharField("Порядок оплаты", max_length=10, choices=Plan.choices, default=Plan.SEMESTER)
    status = models.CharField("Статус", max_length=10, choices=Status.choices, default=Status.ACTIVE)
    created_at = models.DateTimeField("Создан", auto_now_add=True)

    class Meta:
        ordering = ["-signed_on", "number"]
        verbose_name = "договор"
        verbose_name_plural = "договоры"

    def __str__(self):
        return f"Договор № {self.number}"

    @property
    def payer(self):
        return self.payer_name or self.student.full_name


class Installment(models.Model):
    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, related_name="installments")
    number = models.PositiveSmallIntegerField("Номер платежа")
    due_date = models.DateField("Срок оплаты")
    amount = models.DecimalField("Сумма", max_digits=12, decimal_places=2, validators=[MIN_AMOUNT])

    class Meta:
        ordering = ["contract", "number"]
        constraints = [models.UniqueConstraint(fields=["contract", "number"], name="unique_installment_number")]
        verbose_name = "платёж по графику"
        verbose_name_plural = "график платежей"

    def __str__(self):
        return f"{self.contract}, платёж {self.number}"


class Payment(models.Model):
    class Method(models.TextChoices):
        CARD = "card", "Банковская карта"
        SBP = "sbp", "СБП"
        TRANSFER = "transfer", "Банковский перевод"
        MATERNITY = "maternity", "Материнский капитал"
        LOAN = "loan", "Образовательный кредит"

    class Status(models.TextChoices):
        POSTED = "posted", "Проведена"
        REVERSED = "reversed", "Сторнирована"

    contract = models.ForeignKey(Contract, on_delete=models.PROTECT, related_name="payments")
    amount = models.DecimalField("Сумма", max_digits=12, decimal_places=2, validators=[MIN_AMOUNT])
    paid_on = models.DateField("Дата оплаты")
    method = models.CharField("Способ оплаты", max_length=10, choices=Method.choices)
    transaction_id = models.CharField(
        "Идентификатор операции",
        max_length=64,
        unique=True,
        help_text="Номер операции из банковской выписки, защищает от повторного проведения",
    )
    status = models.CharField("Статус", max_length=10, choices=Status.choices, default=Status.POSTED)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", verbose_name="Провёл"
    )
    created_at = models.DateTimeField("Проведена в системе", auto_now_add=True)
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        verbose_name="Сторнировал",
    )
    reversed_at = models.DateTimeField("Дата сторнирования", null=True, blank=True)
    reversal_reason = models.CharField("Причина сторнирования", max_length=255, blank=True)

    class Meta:
        ordering = ["paid_on", "id"]
        verbose_name = "оплата"
        verbose_name_plural = "оплаты"

    def __str__(self):
        return f"{self.amount} руб. от {self.paid_on:%d.%m.%Y} ({self.transaction_id})"

    @property
    def is_posted(self):
        return self.status == self.Status.POSTED


class AuditLog(models.Model):
    class Action(models.TextChoices):
        CONTRACT_CREATED = "contract_created", "Создан договор"
        PAYMENT_POSTED = "payment_posted", "Проведена оплата"
        PAYMENT_REVERSED = "payment_reversed", "Сторнирована оплата"
        CONTRACT_TERMINATED = "contract_terminated", "Расторгнут договор"
        DEBTORS_EXPORTED = "debtors_exported", "Выгружен список должников"

    created_at = models.DateTimeField("Время", auto_now_add=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, verbose_name="Пользователь")
    action = models.CharField("Действие", max_length=30, choices=Action.choices)
    # Пусто для действий, которые относятся сразу ко многим договорам (выгрузка отчёта)
    contract = models.ForeignKey(
        Contract, on_delete=models.PROTECT, related_name="audit", verbose_name="Договор", null=True, blank=True
    )
    details = models.TextField("Подробности", blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "запись журнала"
        verbose_name_plural = "журнал действий"

    def __str__(self):
        return f"{self.created_at:%d.%m.%Y %H:%M} {self.get_action_display()}"
