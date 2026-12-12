from django.contrib import admin

from .models import Report


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    list_display = ["id", "reported_user", "reason", "status", "reporter", "created_at"]
    list_filter = ["status", "reason", "created_at"]
    list_editable = ["status"]
    list_select_related = ["reported_user", "reporter"]
    search_fields = ["reported_user__phone", "reported_user__full_name", "details"]
    # Reports are evidence: only the status may be changed.
    readonly_fields = [
        "reporter", "reported_user", "message_text", "reason", "details", "created_at",
    ]
    exclude = ["message"]

    def has_add_permission(self, request):
        return False
