from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("notes", "0011_comparison_transcription_times"),
    ]

    operations = [
        migrations.AddField(
            model_name="note",
            name="mai_transcript",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="note",
            name="mai_tidied_text",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="note",
            name="mai_transcription_ms",
            field=models.PositiveIntegerField(default=0),
        ),
    ]
