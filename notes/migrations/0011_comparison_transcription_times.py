from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("notes", "0010_comparison_transcripts"),
    ]

    operations = [
        migrations.AddField(
            model_name="note",
            name="assembly_transcription_ms",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="note",
            name="apple_speech_transcription_ms",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="note",
            name="gpt_realtime_transcription_ms",
            field=models.PositiveIntegerField(default=0),
        ),
    ]
