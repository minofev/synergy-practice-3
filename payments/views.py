import csv

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import services
from .forms import (
    CertificateForm,
    ContractFilterForm,
    ContractForm,
    PaymentForm,
    ReversalForm,
    StudentForm,
    TerminationForm,
)
from .models import AuditLog, Contract, Payment

CONTRACTS_PER_PAGE = 50


@login_required
@permission_required("payments.view_contract", raise_exception=True)
def dashboard(request):
    today = timezone.localdate()
    active = Contract.objects.filter(status=Contract.Status.ACTIVE)
    debtors = services.debtors(today)
    context = {
        "today": today,
        "contracts_count": Contract.objects.count(),
        "active_count": active.count(),
        "total_amount": Contract.objects.exclude(status=Contract.Status.TERMINATED).aggregate(s=Sum("total_amount"))["s"]
        or services.ZERO,
        "paid_amount": Payment.objects.filter(status=Payment.Status.POSTED).aggregate(s=Sum("amount"))["s"]
        or services.ZERO,
        "debtors_count": len(debtors),
        "debt_amount": sum((summary.debt for _, summary in debtors), services.ZERO),
        "top_debtors": debtors[:5],
        "recent_payments": Payment.objects.select_related("contract__student").order_by("-created_at")[:5],
    }
    return render(request, "payments/dashboard.html", context)


@login_required
@permission_required("payments.view_contract", raise_exception=True)
def contract_list(request):
    form = ContractFilterForm(request.GET or None)
    contracts = Contract.objects.select_related("student")
    if form.is_valid():
        query = form.cleaned_data["query"].strip()
        if query:
            contracts = contracts.filter(
                Q(number__icontains=query)
                | Q(student__last_name__icontains=query)
                | Q(student__group__icontains=query)
                | Q(student__record_book__icontains=query)
            )
        if form.cleaned_data["status"]:
            contracts = contracts.filter(status=form.cleaned_data["status"])
    page = Paginator(contracts, CONTRACTS_PER_PAGE).get_page(request.GET.get("page"))
    return render(request, "payments/contract_list.html", {"form": form, "contracts": page.object_list, "page": page})


@login_required
@permission_required("payments.add_contract", raise_exception=True)
def contract_create(request):
    form = ContractForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        contract = services.create_contract(form.save(commit=False), form.cleaned_data["first_due_date"], request.user)
        messages.success(request, f"{contract} создан, график платежей сформирован.")
        return redirect("payments:contract_detail", pk=contract.pk)
    return render(request, "payments/contract_form.html", {"form": form})


@login_required
@permission_required("payments.add_student", raise_exception=True)
def student_create(request):
    form = StudentForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        student = form.save()
        messages.success(request, f"Студент {student.full_name} добавлен.")
        return redirect("payments:contract_create")
    return render(request, "payments/student_form.html", {"form": form})


@login_required
@permission_required("payments.view_contract", raise_exception=True)
def contract_detail(request, pk, payment_form=None):
    contract = get_object_or_404(Contract.objects.select_related("student"), pk=pk)
    today = timezone.localdate()
    context = {
        "contract": contract,
        "today": today,
        "summary": services.contract_summary(contract, today),
        "schedule": services.schedule_state(contract, today),
        "payments": contract.payments.select_related("created_by", "reversed_by"),
        "payment_form": payment_form or PaymentForm(),
        "reversal_form": ReversalForm(),
        "certificate_form": CertificateForm(initial={"year": today.year}),
        "audit": contract.audit.select_related("user")[:10],
    }
    return render(request, "payments/contract_detail.html", context)


@login_required
@permission_required("payments.add_payment", raise_exception=True)
@require_POST
def payment_add(request, pk):
    contract = get_object_or_404(Contract, pk=pk)
    form = PaymentForm(request.POST)
    if form.is_valid():
        try:
            services.register_payment(contract, user=request.user, **form.cleaned_data)
        except services.PaymentError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"Оплата {form.cleaned_data['amount']} руб. проведена.")
            return redirect("payments:contract_detail", pk=contract.pk)
    return contract_detail(request, pk, payment_form=form)


@login_required
@permission_required("payments.change_payment", raise_exception=True)
@require_POST
def payment_reverse(request, pk):
    payment = get_object_or_404(Payment, pk=pk)
    form = ReversalForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Укажите причину сторнирования.")
    else:
        try:
            services.reverse_payment(payment, reason=form.cleaned_data["reason"], user=request.user)
        except services.PaymentError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"Оплата {payment.transaction_id} сторнирована.")
    return redirect("payments:contract_detail", pk=payment.contract_id)


@login_required
@permission_required("payments.change_contract", raise_exception=True)
@require_POST
def contract_terminate(request, pk):
    contract = get_object_or_404(Contract, pk=pk)
    form = TerminationForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Укажите основание расторжения.")
    else:
        try:
            services.terminate_contract(contract, reason=form.cleaned_data["reason"], user=request.user)
        except services.PaymentError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"{contract} расторгнут.")
    return redirect("payments:contract_detail", pk=pk)


@login_required
@permission_required("payments.view_contract", raise_exception=True)
def debtors_report(request):
    today = timezone.localdate()
    rows = services.debtors(today)
    if request.GET.get("format") == "csv":
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="debtors_{today:%Y%m%d}.csv"'
        response.write("\ufeff")
        writer = csv.writer(response, delimiter=";")
        writer.writerow(["Договор", "Студент", "Группа", "Задолженность", "Просрочка с", "Email"])
        for contract, summary in rows:
            writer.writerow([
                contract.number,
                contract.student.full_name,
                contract.student.group,
                str(summary.debt).replace(".", ","),
                f"{summary.overdue_since:%d.%m.%Y}" if summary.overdue_since else "",
                contract.student.email,
            ])
        AuditLog.objects.create(
            user=request.user,
            action=AuditLog.Action.DEBTORS_EXPORTED,
            details=f"Файл CSV на {today:%d.%m.%Y}, строк: {len(rows)}",
        )
        return response
    return render(request, "payments/debtors.html", {"rows": rows, "today": today})


@login_required
@permission_required("payments.view_contract", raise_exception=True)
def tax_certificate(request, pk):
    contract = get_object_or_404(Contract.objects.select_related("student"), pk=pk)
    form = CertificateForm(request.GET)
    if not form.is_valid():
        messages.error(request, "Укажите год оплаты от 2000 до 2100.")
        return redirect("payments:contract_detail", pk=pk)
    year = form.cleaned_data["year"]
    context = {
        "contract": contract,
        "year": year,
        "amount": services.paid_in_year(contract, year),
        "payments": contract.payments.filter(status=Payment.Status.POSTED, paid_on__year=year),
        "today": timezone.localdate(),
    }
    return render(request, "payments/tax_certificate.html", context)


@login_required
@permission_required("payments.view_auditlog", raise_exception=True)
def audit_log(request):
    entries = AuditLog.objects.select_related("user", "contract")[:200]
    return render(request, "payments/audit_log.html", {"entries": entries})
