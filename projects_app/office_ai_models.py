import uuid

from django.conf import settings
from django.db import models


class OfficeAiChat(models.Model):
    """One OpenCode session for a staff user, a project workspace, and a document."""

    workspace = models.ForeignKey(
        "checklists_app.ProjectWorkspace",
        on_delete=models.CASCADE,
        related_name="office_ai_chats",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="office_ai_chats",
    )
    file_key = models.CharField(max_length=64)
    opencode_session_id = models.CharField(max_length=128, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "user", "file_key"],
                name="office_ai_chat_workspace_user_file",
            )
        ]


class OfficeAiTurn(models.Model):
    STATUS_RUNNING = "running"
    STATUS_DONE = "done"
    STATUS_ERROR = "error"
    STATUS_CANCELLED = "cancelled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    chat = models.ForeignKey(OfficeAiChat, on_delete=models.CASCADE, related_name="turns")
    status = models.CharField(max_length=16, default=STATUS_RUNNING)
    prompt = models.TextField()
    selection = models.TextField(blank=True, default="")
    answer = models.TextField(blank=True, default="")
    error = models.TextField(blank=True, default="")
    live_chars = models.PositiveIntegerField(default=0)
    prompt_sent = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["chat"],
                condition=models.Q(status="running"),
                name="office_ai_one_running_turn",
            )
        ]
