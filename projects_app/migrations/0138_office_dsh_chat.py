import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("checklists_app", "0022_projectworkspace_dsh_mount"),
        ("projects_app", "0137_performer_service_block"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="OfficeDshChat",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("file_key", models.CharField(max_length=64)),
                ("dsh_session_id", models.CharField(blank=True, default="", max_length=128)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="office_dsh_chats",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "workspace",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="office_dsh_chats",
                        to="checklists_app.projectworkspace",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="OfficeDshTurn",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("status", models.CharField(default="running", max_length=16)),
                ("prompt", models.TextField()),
                ("selection", models.TextField(blank=True, default="")),
                ("answer", models.TextField(blank=True, default="")),
                ("error", models.TextField(blank=True, default="")),
                ("baseline_seq", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "chat",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="turns",
                        to="projects_app.officedshchat",
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="officedshchat",
            constraint=models.UniqueConstraint(
                fields=("workspace", "user", "file_key"),
                name="office_dsh_chat_workspace_user_file",
            ),
        ),
    ]
