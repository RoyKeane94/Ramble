from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("notes", "0014_chosen_model_length"),
    ]

    operations = [
        migrations.AlterField(
            model_name="note",
            name="mai_model",
            field=models.CharField(blank=True, db_default="", default="", max_length=120),
        ),
    ]
