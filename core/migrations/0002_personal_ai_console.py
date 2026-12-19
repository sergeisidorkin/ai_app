import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("core", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="PersonalAiConsole",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("slot", models.PositiveSmallIntegerField(unique=True, verbose_name="Слот порта")),
                ("enabled", models.BooleanField(default=False, verbose_name="Доступ включён")),
                (
                    "monthly_budget_usd",
                    models.DecimalField(
                        decimal_places=2,
                        default=25,
                        max_digits=8,
                        verbose_name="Месячный бюджет, USD",
                    ),
                ),
                ("opencode_password_encrypted", models.TextField(blank=True, default="", verbose_name="Пароль OpenCode")),
                (
                    "litellm_virtual_key_encrypted",
                    models.TextField(blank=True, default="", verbose_name="Виртуальный ключ LiteLLM"),
                ),
                (
                    "litellm_key_alias",
                    models.CharField(blank=True, default="", max_length=255, verbose_name="Алиас ключа LiteLLM"),
                ),
                ("last_active", models.DateTimeField(blank=True, null=True, verbose_name="Последняя активность")),
                ("handoff_nonce", models.CharField(blank=True, default="", max_length=64, verbose_name="Одноразовый вход")),
                (
                    "handoff_expires_at",
                    models.DateTimeField(blank=True, null=True, verbose_name="Срок одноразового входа"),
                ),
                (
                    "mounted_projects_digest",
                    models.CharField(
                        blank=True,
                        default="",
                        max_length=64,
                        verbose_name="Отпечаток смонтированных проектов",
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="Создано")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="Обновлено")),
                (
                    "user",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="personal_ai_console",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="Пользователь",
                    ),
                ),
            ],
            options={
                "verbose_name": "Персональная консоль ИИ",
                "verbose_name_plural": "Персональные консоли ИИ",
            },
        ),
        migrations.AddConstraint(
            model_name="personalaiconsole",
            constraint=models.CheckConstraint(
                condition=models.Q(("slot__gte", 0), ("slot__lte", 99)),
                name="personal_ai_console_slot_range",
            ),
        ),
    ]
