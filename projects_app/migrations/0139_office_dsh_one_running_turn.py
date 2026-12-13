from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("projects_app", "0138_office_dsh_chat"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="officedshturn",
            constraint=models.UniqueConstraint(
                condition=models.Q(status="running"),
                fields=("chat",),
                name="office_dsh_one_running_turn",
            ),
        ),
    ]
