import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("checklists_app", "0022_projectworkspace_dsh_mount"),
        ("nextcloud_app", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="OnlyOfficeOpenDocument",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("file_key", models.CharField(max_length=64)),
                ("path", models.CharField(max_length=2048)),
                ("expires_at", models.DateTimeField()),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="onlyoffice_open_documents",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "workspace",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="onlyoffice_open_documents",
                        to="checklists_app.projectworkspace",
                    ),
                ),
            ],
            options={
                "verbose_name": "Документ, открытый в OnlyOffice",
                "verbose_name_plural": "Документы, открытые в OnlyOffice",
            },
        ),
        migrations.CreateModel(
            name="ProjectAiFileAuditLog",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("path", models.CharField(blank=True, default="", max_length=2048)),
                ("tool_name", models.CharField(max_length=128)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("allowed", "Разрешено"),
                            ("blocked_open_in_onlyoffice", "Открыт в OnlyOffice"),
                            ("denied_policy", "Запрещено политикой"),
                            ("error", "Ошибка"),
                        ],
                        max_length=32,
                    ),
                ),
                ("detail", models.CharField(blank=True, default="", max_length=512)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "user",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="project_ai_file_audit_logs",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "workspace",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="project_ai_file_audit_logs",
                        to="checklists_app.projectworkspace",
                    ),
                ),
            ],
            options={
                "verbose_name": "Аудит файлов ИИ",
                "verbose_name_plural": "Аудит файлов ИИ",
                "ordering": ["-created_at"],
            },
        ),
        migrations.AddConstraint(
            model_name="onlyofficeopendocument",
            constraint=models.UniqueConstraint(
                fields=("user", "workspace", "file_key"),
                name="onlyoffice_open_document_user_workspace_file",
            ),
        ),
        migrations.AddIndex(
            model_name="onlyofficeopendocument",
            index=models.Index(fields=["path", "expires_at"], name="onlyoffice_open_path_exp"),
        ),
        migrations.AddIndex(
            model_name="projectaifileauditlog",
            index=models.Index(fields=["created_at"], name="ai_file_audit_created"),
        ),
        migrations.AddIndex(
            model_name="projectaifileauditlog",
            index=models.Index(fields=["status", "created_at"], name="ai_file_audit_status"),
        ),
    ]
