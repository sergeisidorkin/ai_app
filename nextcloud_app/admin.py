from django.contrib import admin

from .models import NextcloudUserLink, OnlyOfficeOpenDocument, ProjectAiFileAuditLog


@admin.register(NextcloudUserLink)
class NextcloudUserLinkAdmin(admin.ModelAdmin):
    list_display = ("user", "nextcloud_user_id", "nextcloud_email", "last_synced_at")
    search_fields = ("user__username", "user__email", "nextcloud_username", "nextcloud_email")


@admin.register(OnlyOfficeOpenDocument)
class OnlyOfficeOpenDocumentAdmin(admin.ModelAdmin):
    list_display = ("path", "user", "workspace", "expires_at", "updated_at")
    search_fields = ("path", "user__username", "file_key")
    readonly_fields = ("user", "workspace", "file_key", "path", "expires_at", "updated_at", "created_at")


@admin.register(ProjectAiFileAuditLog)
class ProjectAiFileAuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "user", "tool_name", "status", "path")
    list_filter = ("status", "tool_name")
    search_fields = ("path", "tool_name", "user__username", "detail")
    readonly_fields = ("user", "workspace", "path", "tool_name", "status", "detail", "created_at")
