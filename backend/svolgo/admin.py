from django.contrib import admin

from .models import SyncState


@admin.register(SyncState)
class SyncStateAdmin(admin.ModelAdmin):
    list_display = ("spec_key", "object_id", "svolgo_doctype", "svolgo_name", "synced_at", "has_error")
    list_filter = ("spec_key", ("last_error", admin.EmptyFieldListFilter))
    search_fields = ("object_id", "svolgo_name", "last_error")
    readonly_fields = [f.name for f in SyncState._meta.fields]
    ordering = ("-updated_at",)

    @admin.display(boolean=True, description="Error")
    def has_error(self, obj):
        return bool(obj.last_error)

    def has_add_permission(self, request):
        return False
