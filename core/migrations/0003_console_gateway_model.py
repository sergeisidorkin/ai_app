from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0002_personal_ai_console"),
    ]

    operations = [
        migrations.CreateModel(
            name="ConsoleGatewayModel",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("alias", models.CharField(max_length=255, unique=True, verbose_name="Алиас консоли")),
                ("provider", models.CharField(max_length=32, verbose_name="Провайдер")),
                ("upstream_id", models.CharField(max_length=255, verbose_name="Идентификатор провайдера")),
                ("enabled", models.BooleanField(default=False, verbose_name="Включена для консолей")),
                ("present", models.BooleanField(default=True, verbose_name="Есть у провайдера")),
                (
                    "input_cost_per_token",
                    models.FloatField(blank=True, null=True, verbose_name="Цена входа за токен"),
                ),
                (
                    "output_cost_per_token",
                    models.FloatField(blank=True, null=True, verbose_name="Цена выхода за токен"),
                ),
                (
                    "cache_read_input_token_cost",
                    models.FloatField(blank=True, null=True, verbose_name="Цена чтения кэша за токен"),
                ),
                (
                    "last_seen_at",
                    models.DateTimeField(blank=True, null=True, verbose_name="Последний раз в каталоге"),
                ),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="Обновлено")),
            ],
            options={
                "verbose_name": "Модель консоли ИИ",
                "verbose_name_plural": "Модели консоли ИИ",
                "ordering": ("provider", "alias"),
            },
        ),
    ]
