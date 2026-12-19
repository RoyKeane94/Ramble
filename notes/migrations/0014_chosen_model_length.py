from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("notes", "0013_mai_model"),
    ]

    operations = [
        migrations.AlterField(
            model_name="note",
            name="chosen_transcription_model",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
    ]
