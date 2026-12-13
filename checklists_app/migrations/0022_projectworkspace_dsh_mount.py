from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("checklists_app", "0021_expand_cloud_public_url"),
    ]

    operations = [
        migrations.AddField(
            model_name="projectworkspace",
            name="dsh_ready",
            field=models.BooleanField(
                default=False,
                help_text="Ставится только после успешного WebDAV-mount нового пространства. Старые записи остаются ложью.",
                verbose_name="Корень DSH готов",
            ),
        ),
        migrations.AddField(
            model_name="projectworkspace",
            name="dsh_cwd",
            field=models.CharField(
                blank=True,
                default="",
                max_length=2048,
                verbose_name="Каталог сессии DSH",
            ),
        ),
        migrations.AddField(
            model_name="projectworkspace",
            name="dsh_mount_token",
            field=models.CharField(
                blank=True,
                default="",
                max_length=32,
                verbose_name="Имя mount-каталога",
            ),
        ),
    ]
