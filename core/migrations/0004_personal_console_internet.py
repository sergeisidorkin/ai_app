from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0003_console_gateway_model"),
    ]

    operations = [
        migrations.AddField(
            model_name="personalaiconsole",
            name="internet_enabled",
            field=models.BooleanField(
                default=False,
                help_text="По умолчанию модели персональной консоли не выходят в интернет.",
                verbose_name="Выход моделей в интернет",
            ),
        ),
    ]
