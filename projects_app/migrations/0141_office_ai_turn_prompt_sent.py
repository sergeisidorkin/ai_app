from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("projects_app", "0140_office_ai_chat"),
    ]

    operations = [
        migrations.AddField(
            model_name="officeaiturn",
            name="prompt_sent",
            field=models.BooleanField(default=False),
        ),
    ]
