from django.contrib import admin

from .models import AuditLog, Contract, Installment, Payment, Student


@admin.register(Student)
class StudentAdmin(admin.ModelAdmin):
    list_display = ("full_name", "record_book", "group", "email")
    search_fields = ("last_name", "first_name", "record_book", "group")


class InstallmentInline(admin.TabularInline):
    model = Installment
    extra = 0


@admin.register(Contract)
class ContractAdmin(admin.ModelAdmin):
    list_display = ("number", "student", "academic_year", "total_amount", "plan", "status")
    list_filter = ("status", "plan", "academic_year")
    search_fields = ("number", "student__last_name", "student__record_book")
    inlines = [InstallmentInline]


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("transaction_id", "contract", "amount", "paid_on", "method", "status", "created_by")
    list_filter = ("status", "method")
    search_fields = ("transaction_id", "contract__number")

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "user", "action", "contract", "details")
    list_filter = ("action",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
