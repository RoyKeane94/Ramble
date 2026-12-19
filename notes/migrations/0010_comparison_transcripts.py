from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("notes", "0009_transcription_route_meta"),
    ]

    operations = [
        migrations.AddField(
            model_name="note",
            name="apple_speech_transcript",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="note",
            name="apple_speech_tidied_text",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="note",
            name="gpt_realtime_transcript",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="note",
            name="gpt_realtime_tidied_text",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="note",
            name="comparison_pending",
            field=models.BooleanField(default=False),
        ),
    ]
