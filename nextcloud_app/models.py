from django.conf import settings
from django.db import models
from django.utils import timezone


class NextcloudUserLink(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="nextcloud_link",
    )
    nextcloud_user_id = models.CharField("ID пользователя в Nextcloud", max_length=255, unique=True)
    nextcloud_username = models.CharField("Логин в Nextcloud", max_length=255, blank=True, default="")
    nextcloud_email = models.EmailField("Email в Nextcloud", blank=True, default="")
    last_synced_at = models.DateTimeField("Последняя синхронизация", null=True, blank=True)
    source_payload = models.JSONField("Сырые данные Nextcloud", default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Связка пользователя с Nextcloud"
        verbose_name_plural = "Связки пользователей с Nextcloud"

    def __str__(self):
        return self.user.get_username()


class OnlyOfficeOpenDocument(models.Model):
    """A Nextcloud file currently treated as open in OnlyOffice."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="onlyoffice_open_documents",
    )
    workspace = models.ForeignKey(
        "checklists_app.ProjectWorkspace",
        on_delete=models.CASCADE,
        related_name="onlyoffice_open_documents",
    )
    file_key = models.CharField(max_length=64)
    path = models.CharField(max_length=2048)
    expires_at = models.DateTimeField()
    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Документ, открытый в OnlyOffice"
        verbose_name_plural = "Документы, открытые в OnlyOffice"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "workspace", "file_key"],
                name="onlyoffice_open_document_user_workspace_file",
            )
        ]
        indexes = [
            models.Index(fields=["path", "expires_at"], name="onlyoffice_open_path_exp"),
        ]

    def __str__(self):
        return self.path

    @property
    def is_active(self):
        return self.expires_at > timezone.now()


class ProjectAiFileAuditLog(models.Model):
    """One mutating Nextcloud MCP call that passed through nextcloud-mcp-guard."""

    STATUS_ALLOWED = "allowed"
    STATUS_BLOCKED_OPEN = "blocked_open_in_onlyoffice"
    STATUS_DENIED_POLICY = "denied_policy"
    STATUS_ERROR = "error"
    STATUS_CHOICES = (
        (STATUS_ALLOWED, "Разрешено"),
        (STATUS_BLOCKED_OPEN, "Открыт в OnlyOffice"),
        (STATUS_DENIED_POLICY, "Запрещено политикой"),
        (STATUS_ERROR, "Ошибка"),
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="project_ai_file_audit_logs",
    )
    workspace = models.ForeignKey(
        "checklists_app.ProjectWorkspace",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="project_ai_file_audit_logs",
    )
    path = models.CharField(max_length=2048, blank=True, default="")
    tool_name = models.CharField(max_length=128)
    status = models.CharField(max_length=32, choices=STATUS_CHOICES)
    detail = models.CharField(max_length=512, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Аудит файлов ИИ"
        verbose_name_plural = "Аудит файлов ИИ"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["created_at"], name="ai_file_audit_created"),
            models.Index(fields=["status", "created_at"], name="ai_file_audit_status"),
        ]

    def __str__(self):
        return f"{self.tool_name}:{self.status}:{self.path}"
