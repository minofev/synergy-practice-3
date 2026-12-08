from django import forms
from django.utils import timezone

from .models import Contract, Payment, Student


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%d", **kwargs)


class StudentForm(forms.ModelForm):
    class Meta:
        model = Student
        fields = ["last_name", "first_name", "middle_name", "record_book", "group", "email"]


class ContractForm(forms.ModelForm):
    first_due_date = forms.DateField(label="Срок первого платежа", widget=DateInput())

    class Meta:
        model = Contract
        fields = ["number", "student", "payer_name", "academic_year", "signed_on", "total_amount", "plan"]
        widgets = {"signed_on": DateInput()}

    def clean(self):
        cleaned = super().clean()
        signed_on = cleaned.get("signed_on")
        first_due_date = cleaned.get("first_due_date")
        if signed_on and first_due_date and first_due_date < signed_on:
            self.add_error("first_due_date", "Первый платёж не может быть раньше даты заключения договора.")
        return cleaned


class PaymentForm(forms.ModelForm):
    class Meta:
        model = Payment
        fields = ["amount", "paid_on", "method", "transaction_id"]
        widgets = {"paid_on": DateInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["paid_on"].initial = timezone.localdate()
        self.fields["amount"].widget.attrs.update(min="0.01", step="0.01")

    def validate_unique(self):
        # Повтор идентификатора операции проверяет services.register_payment
        pass


class ReversalForm(forms.Form):
    reason = forms.CharField(label="Причина сторнирования", max_length=255)


class TerminationForm(forms.Form):
    reason = forms.CharField(label="Основание расторжения", max_length=255)


class ContractFilterForm(forms.Form):
    query = forms.CharField(label="Поиск", required=False)
    status = forms.ChoiceField(
        label="Статус", required=False, choices=[("", "Все")] + list(Contract.Status.choices)
    )


class CertificateForm(forms.Form):
    year = forms.IntegerField(label="Год оплаты", min_value=2000, max_value=2100)
