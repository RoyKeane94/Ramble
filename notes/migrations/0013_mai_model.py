from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("notes", "0012_mai_comparison"),
    ]

    operations = [
        migrations.AddField(
            model_name="note",
            name="mai_model",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
    ]
