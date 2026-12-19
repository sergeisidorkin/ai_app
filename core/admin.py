from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

from core.ai_console.service import (
    AiConsoleError,
    allocate_slot,
    console_container_snapshot,
    console_spend_snapshot,
    reissue_console_key,
    restore_console_access,
    stop_console,
    sync_console_budget,
)

from .models import CloudStorageSettings, PersonalAiConsole

User = get_user_model()


@admin.register(CloudStorageSettings)
class CloudStorageSettingsAdmin(admin.ModelAdmin):
    list_display = ("primary_storage", "nextcloud_root_path", "updated_at")
    readonly_fields = ("updated_at",)
    fields = ("primary_storage", "nextcloud_root_path", "updated_at")

    def has_module_permission(self, request):
        return bool(request.user and request.user.is_active and request.user.is_superuser)

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        if not self.has_module_permission(request):
            return False
        return not CloudStorageSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


def _superuser_only(request) -> bool:
    return bool(request.user and request.user.is_active and request.user.is_superuser)


@admin.register(PersonalAiConsole)
class PersonalAiConsoleAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "enabled",
        "slot",
        "monthly_budget_usd",
        "current_spend",
        "container_state",
        "last_active",
    )
    list_filter = ("enabled",)
    search_fields = ("user__username", "user__email", "litellm_key_alias")
    readonly_fields = (
        "slot",
        "litellm_key_alias",
        "key_issued",
        "current_spend",
        "container_state",
        "container_memory",
        "container_uptime",
        "last_active",
        "created_at",
        "updated_at",
    )
    fields = (
        "user",
        "enabled",
        "monthly_budget_usd",
        "slot",
        "litellm_key_alias",
        "key_issued",
        "current_spend",
        "container_state",
        "container_memory",
        "container_uptime",
        "last_active",
        "created_at",
        "updated_at",
    )
    actions = ("stop_selected_consoles", "reissue_selected_keys")
    autocomplete_fields = ()

    def has_module_permission(self, request):
        return _superuser_only(request)

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return self.has_module_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "user":
            kwargs["queryset"] = User.objects.filter(is_staff=True).order_by("username")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None:
            fields.append("user")
        return fields

    def save_model(self, request, obj, form, change):
        previous_budget = None
        if change and obj.pk:
            previous_budget = (
                PersonalAiConsole.objects.filter(pk=obj.pk)
                .values_list("monthly_budget_usd", flat=True)
                .first()
            )
        if not change:
            try:
                obj.slot = allocate_slot()
            except AiConsoleError as exc:
                raise ValidationError(str(exc)) from exc
        super().save_model(request, obj, form, change)
        try:
            if obj.enabled:
                restore_console_access(obj)
            if (
                change
                and previous_budget is not None
                and previous_budget != obj.monthly_budget_usd
            ):
                sync_console_budget(obj)
        except AiConsoleError as exc:
            self.message_user(request, str(exc), level=messages.ERROR)

    @admin.display(description="Ключ LiteLLM")
    def key_issued(self, obj):
        if obj is None:
            return "—"
        return "выпущен" if obj.litellm_virtual_key_encrypted else "нет"

    @admin.display(description="Расход LiteLLM")
    def current_spend(self, obj):
        if obj is None or not obj.pk:
            return "—"
        snapshot = console_spend_snapshot(obj)
        if snapshot.get("error"):
            return snapshot["error"]
        if not snapshot.get("issued"):
            return "ключ не выпущен"
        spend = snapshot.get("spend")
        budget = snapshot.get("max_budget")
        if spend is None and budget is None:
            return "нет данных"
        spend_text = "—" if spend is None else f"{spend}"
        budget_text = "—" if budget is None else f"{budget}"
        blocked = " (заблокирован)" if snapshot.get("blocked") else ""
        return f"{spend_text} / {budget_text} USD{blocked}"

    @admin.display(description="Контейнер")
    def container_state(self, obj):
        if obj is None or not obj.pk:
            return "—"
        snapshot = console_container_snapshot(obj)
        if snapshot.get("error"):
            return snapshot["error"]
        return snapshot.get("state") or "unknown"

    @admin.display(description="Память контейнера, МиБ")
    def container_memory(self, obj):
        if obj is None or not obj.pk:
            return "—"
        snapshot = console_container_snapshot(obj)
        if snapshot.get("error"):
            return snapshot["error"]
        value = snapshot.get("mem_mb")
        return "—" if value is None else value

    @admin.display(description="Аптайм контейнера, с")
    def container_uptime(self, obj):
        if obj is None or not obj.pk:
            return "—"
        snapshot = console_container_snapshot(obj)
        if snapshot.get("error"):
            return snapshot["error"]
        value = snapshot.get("uptime_sec")
        return "—" if value is None else value

    @admin.action(description="Остановить контейнер")
    def stop_selected_consoles(self, request, queryset):
        stopped = 0
        for console in queryset:
            try:
                stop_console(console)
            except AiConsoleError as exc:
                self.message_user(
                    request,
                    f"{console.user}: {exc}",
                    level=messages.ERROR,
                )
            else:
                stopped += 1
        if stopped:
            self.message_user(request, f"Остановлено контейнеров: {stopped}.")

    @admin.action(description="Перевыпустить ключ LiteLLM")
    def reissue_selected_keys(self, request, queryset):
        reissued = 0
        for console in queryset:
            try:
                reissue_console_key(console)
            except AiConsoleError as exc:
                self.message_user(
                    request,
                    f"{console.user}: {exc}",
                    level=messages.ERROR,
                )
            else:
                reissued += 1
        if reissued:
            self.message_user(request, f"Перевыпущено ключей: {reissued}.")
