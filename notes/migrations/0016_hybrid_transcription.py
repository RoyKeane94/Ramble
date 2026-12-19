from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone
import uuid


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("notes", "0015_mai_model_db_default"),
    ]

    operations = [
        migrations.AddField(
            model_name="note",
            name="processing_status",
            field=models.CharField(blank=True, default="", max_length=40),
        ),
        migrations.AddField(
            model_name="note",
            name="transcript_source",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.AddField(
            model_name="note",
            name="transcript_revision",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="note",
            name="is_provisional",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="note",
            name="sync_status",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.AddField(
            model_name="note",
            name="recovery_generation",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="note",
            name="hybrid_metrics",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="note",
            name="stopped_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="note",
            name="first_transcript_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="note",
            name="final_transcript_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.CreateModel(
            name="DeletedNote",
            fields=[
                ("id", models.UUIDField(primary_key=True, serialize=False)),
                ("deleted_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="deleted_notes",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="TranscriptionSection",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("recording_id", models.UUIDField(db_index=True)),
                ("section_index", models.PositiveIntegerField()),
                ("start_ms", models.PositiveIntegerField(default=0)),
                ("end_ms", models.PositiveIntegerField(default=0)),
                ("overlap_ms", models.PositiveIntegerField(default=0)),
                ("upload_status", models.CharField(default="pending", max_length=20)),
                ("transcription_status", models.CharField(default="pending", max_length=20)),
                ("idempotency_key", models.CharField(max_length=80, unique=True)),
                ("recovery_generation", models.PositiveIntegerField(default=0)),
                ("transcript_text", models.TextField(blank=True, default="")),
                ("words", models.JSONField(blank=True, default=list)),
                ("billed_seconds", models.FloatField(default=0)),
                ("attempts", models.PositiveIntegerField(default=0)),
                ("last_error", models.CharField(blank=True, default="", max_length=300)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "note",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="transcription_sections",
                        to="notes.note",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="transcription_sections",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["section_index"],
            },
        ),
        migrations.AddIndex(
            model_name="deletednote",
            index=models.Index(fields=["user", "deleted_at"], name="notes_delet_user_id_7c0c4c_idx"),
        ),
        migrations.AddConstraint(
            model_name="transcriptionsection",
            constraint=models.UniqueConstraint(
                fields=("user", "recording_id", "section_index", "recovery_generation"),
                name="unique_recording_section_generation",
            ),
        ),
    ]
