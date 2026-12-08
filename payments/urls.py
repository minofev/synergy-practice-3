from django.urls import path

from . import views

app_name = "payments"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("contracts/", views.contract_list, name="contract_list"),
    path("contracts/new/", views.contract_create, name="contract_create"),
    path("contracts/<int:pk>/", views.contract_detail, name="contract_detail"),
    path("contracts/<int:pk>/payments/", views.payment_add, name="payment_add"),
    path("contracts/<int:pk>/certificate/", views.tax_certificate, name="tax_certificate"),
    path("contracts/<int:pk>/terminate/", views.contract_terminate, name="contract_terminate"),
    path("payments/<int:pk>/reverse/", views.payment_reverse, name="payment_reverse"),
    path("students/new/", views.student_create, name="student_create"),
    path("debtors/", views.debtors_report, name="debtors"),
    path("audit/", views.audit_log, name="audit_log"),
]
