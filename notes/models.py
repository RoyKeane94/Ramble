import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models import Max
from django.utils import timezone


def _format_transcription_ms(ms):
    try:
        value = int(ms or 0)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    return f"{value / 1000:.1f}s"


class Note(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notes")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    tidied_text = models.TextField(blank=True, default="")
    raw_transcript = models.TextField(blank=True, default="")
    original_transcript = models.TextField(blank=True, default="")
    boosted_transcript = models.TextField(blank=True, default="")
    gpt_transcript = models.TextField(blank=True, default="")
    gpt_transcribe_transcript = models.TextField(blank=True, default="")
    whisper_1_transcript = models.TextField(blank=True, default="")
    gpt_transcribe_tidied_text = models.TextField(blank=True, default="")
    whisper_1_tidied_text = models.TextField(blank=True, default="")
    chosen_transcription_model = models.CharField(max_length=120, blank=True, default="")
    transcription_route_summary = models.TextField(blank=True, default="")
    gpt_tidied_text = models.TextField(blank=True, default="")
    next_action_text = models.TextField(blank=True, default="")
    edited_text = models.TextField(blank=True, default="")
    edited_at = models.DateTimeField(null=True, blank=True)
    duration = models.FloatField(default=0)
    is_starred = models.BooleanField(default=False)
    is_processing = models.BooleanField(default=False)
    is_refining = models.BooleanField(default=False)
    is_polishing = models.BooleanField(default=False)
    tidy_pending = models.BooleanField(default=False)
    did_gpt_tidy = models.BooleanField(default=False)
    did_gpt_transcribe_tidy = models.BooleanField(default=False)
    processing_stage = models.CharField(max_length=120, blank=True, default="")
    processing_log = models.TextField(blank=True, default="")
    processing_failed = models.BooleanField(default=False)
    processing_error = models.CharField(max_length=500, blank=True, default="")
    apple_speech_transcript = models.TextField(blank=True, default="")
    apple_speech_tidied_text = models.TextField(blank=True, default="")
    gpt_realtime_transcript = models.TextField(blank=True, default="")
    gpt_realtime_tidied_text = models.TextField(blank=True, default="")
    mai_transcript = models.TextField(blank=True, default="")
    mai_tidied_text = models.TextField(blank=True, default="")
    mai_model = models.CharField(max_length=120, blank=True, default="", db_default="")
    comparison_pending = models.BooleanField(default=False)
    assembly_transcription_ms = models.PositiveIntegerField(default=0)
    apple_speech_transcription_ms = models.PositiveIntegerField(default=0)
    gpt_realtime_transcription_ms = models.PositiveIntegerField(default=0)
    mai_transcription_ms = models.PositiveIntegerField(default=0)
    processing_status = models.CharField(max_length=40, blank=True, default="")
    transcript_source = models.CharField(max_length=20, blank=True, default="")
    transcript_revision = models.PositiveIntegerField(default=0)
    is_provisional = models.BooleanField(default=False)
    sync_status = models.CharField(max_length=20, blank=True, default="")
    recovery_generation = models.PositiveIntegerField(default=0)
    hybrid_metrics = models.JSONField(default=dict, blank=True)
    stopped_at = models.DateTimeField(null=True, blank=True)
    first_transcript_at = models.DateTimeField(null=True, blank=True)
    final_transcript_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.preview_line[:80]

    @property
    def is_developing(self):
        if self.display_text.strip():
            return False
        return self.is_processing

    @property
    def developing_subtitle(self):
        return None

    @property
    def has_tidied(self):
        return self.did_gpt_tidy and bool(self.tidied_text.strip())

    @property
    def has_gpt_transcribe_tidy(self):
        return self.did_gpt_transcribe_tidy and bool(self.gpt_tidied_text.strip())

    @property
    def has_whisper_tidied(self):
        return self.did_gpt_transcribe_tidy and bool(self.gpt_tidied_text.strip())

    @property
    def is_edited(self):
        return self.edited_at is not None

    @property
    def source_text(self):
        for value in (
            self.mai_tidied_text,
            self.gpt_tidied_text,
            self.tidied_text,
            self.mai_transcript,
            self.gpt_transcript,
            self.boosted_transcript,
            self.raw_transcript,
            self.apple_speech_transcript,
        ):
            if value.strip():
                return value
        return ""

    @property
    def transcription_failed(self):
        if self.is_processing or self.is_edited:
            return False
        if self.display_text.strip():
            return False
        if self.processing_failed:
            return True
        return self.duration > 0

    @property
    def failure_message(self):
        error = self.processing_error.strip()
        return error if error else "Transcription failed."

    @property
    def status_label(self):
        if self.is_edited:
            return ""
        if self.processing_status == "awaiting_connection" or (
            self.is_provisional and self.processing_status in {"awaiting_connection", "saved_locally"}
        ):
            return "Saved on device"
        if self.is_provisional or self.processing_status in {
            "provisional_transcript",
            "transcription_pending",
            "retry_pending",
            "tidying",
        }:
            if self.display_text.strip():
                return "Better transcription coming…"
        return ""

    @property
    def list_preview_text(self):
        if self.is_developing:
            return "Developing…"
        if self.transcription_failed:
            return "Transcription failed"
        text = self.display_text.strip()
        return text if text else "Empty take"

    @property
    def has_line_breaks(self):
        if self.transcription_failed:
            return False
        return "\n" in self.list_preview_text

    @property
    def preview_line(self):
        if self.is_developing:
            return "Developing…"
        if self.transcription_failed:
            return "Transcription failed"
        if self.is_edited:
            text = self.edited_text.strip()
            if text:
                return text.replace("\n", " ")
            return "Empty take"
        text = self.display_text.strip()
        if text:
            return text.replace("\n", " ")
        return "Empty take"

    @property
    def display_text(self):
        if self.is_edited:
            return self.edited_text
        return self.source_text

    @property
    def has_comparison(self):
        return bool(
            self.comparison_pending
            or (self.apple_speech_tidied_text or "").strip()
            or (self.gpt_realtime_tidied_text or "").strip()
            or (self.mai_tidied_text or "").strip()
            or (self.apple_speech_transcript or "").strip()
            or (self.gpt_realtime_transcript or "").strip()
            or (self.mai_transcript or "").strip()
        )

    @property
    def mai_lane_title(self):
        from .ai_providers import openrouter_transcribe_label

        return openrouter_transcribe_label(self.mai_model or None)

    @property
    def comparison_lanes(self):
        apple = (self.apple_speech_tidied_text or "").strip() or (self.apple_speech_transcript or "").strip()
        mai = (
            (self.mai_tidied_text or "").strip()
            or (self.mai_transcript or "").strip()
            or (self.gpt_tidied_text or "").strip()
            or (self.display_text or "").strip()
        )
        pending = bool(self.comparison_pending)
        microsoft_time = self.mai_transcription_ms or self.assembly_transcription_ms
        microsoft_title = self.mai_lane_title
        if not (self.mai_transcript or "").strip() and not (self.mai_tidied_text or "").strip():
            if (self.whisper_1_transcript or "").strip() or (self.gpt_transcript or "").strip():
                microsoft_title = "AssemblyAI"
        return [
            {
                "title": microsoft_title,
                "text": mai,
                "pending": pending and not mai,
                "time": _format_transcription_ms(microsoft_time),
            },
            {
                "title": "Apple Speech",
                "text": apple,
                "pending": pending and not apple,
                "time": _format_transcription_ms(self.apple_speech_transcription_ms),
            },
        ]

    @property
    def membership_albums(self):
        albums = list(self.albums.all())
        albums.sort(key=lambda album: (album.sort_index, album.name.casefold(), str(album.id)))
        return albums

    @property
    def membership_names(self):
        return [album.name for album in self.membership_albums]

    @property
    def edited_label(self):
        if not self.is_edited or not self.edited_at:
            return None
        local = timezone.localtime(self.edited_at)
        return local.strftime("%-d %b %Y · %H:%M")

    @property
    def duration_label(self):
        total = int(self.duration)
        return f"{total // 60}:{total % 60:02d}"

    @property
    def time_label(self):
        local = timezone.localtime(self.created_at)
        return local.strftime("%H:%M")

    @property
    def day_header(self):
        local = timezone.localtime(self.created_at)
        today = timezone.localtime(timezone.now()).date()
        date = local.date()
        if date == today:
            return "Today"
        if date == today - timedelta(days=1):
            return "Yesterday"
        return local.strftime("%-d %B %Y")

    @property
    def day_header_compact(self):
        """Today / Yesterday / 2 Sep — for thin rolls."""
        local = timezone.localtime(self.created_at)
        today = timezone.localtime(timezone.now()).date()
        date = local.date()
        if date == today:
            return "Today"
        if date == today - timedelta(days=1):
            return "Yesterday"
        return local.strftime("%-d %b")

    @property
    def row_day_label(self):
        """Day stamp for rows under a month header."""
        local = timezone.localtime(self.created_at)
        return local.strftime("%-d %b")

    @property
    def month_header(self):
        local = timezone.localtime(self.created_at)
        return local.strftime("%B %Y")

    @property
    def list_header(self):
        return self.day_header_compact

    @property
    def chosen_transcription_model_label(self):
        model = self.chosen_transcription_model.strip()
        if not model:
            return ""
        if model == "gpt-transcribe":
            return "gpt-transcribe"
        if model == "whisper-1":
            return "whisper-1"
        if model == "universal-3-pro":
            return "Universal-3 Pro"
        return model

    @property
    def has_transcription_route(self):
        return bool(self.chosen_transcription_model_label)

    def touch(self):
        self.save(update_fields=["updated_at"])


class DeletedNote(models.Model):
    id = models.UUIDField(primary_key=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="deleted_notes")
    deleted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["user", "deleted_at"])]


class TranscriptionSection(models.Model):
    UPLOAD_PENDING = "pending"
    UPLOAD_UPLOADING = "uploading"
    UPLOAD_UPLOADED = "uploaded"
    UPLOAD_FAILED = "failed"
    TRANSCRIBE_PENDING = "pending"
    TRANSCRIBE_RUNNING = "running"
    TRANSCRIBE_COMPLETE = "complete"
    TRANSCRIBE_FAILED = "failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="transcription_sections",
    )
    note = models.ForeignKey(
        Note,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="transcription_sections",
    )
    recording_id = models.UUIDField(db_index=True)
    section_index = models.PositiveIntegerField()
    start_ms = models.PositiveIntegerField(default=0)
    end_ms = models.PositiveIntegerField(default=0)
    overlap_ms = models.PositiveIntegerField(default=0)
    upload_status = models.CharField(max_length=20, default=UPLOAD_PENDING)
    transcription_status = models.CharField(max_length=20, default=TRANSCRIBE_PENDING)
    idempotency_key = models.CharField(max_length=80, unique=True)
    recovery_generation = models.PositiveIntegerField(default=0)
    transcript_text = models.TextField(blank=True, default="")
    words = models.JSONField(default=list, blank=True)
    billed_seconds = models.FloatField(default=0)
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["section_index"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "recording_id", "section_index", "recovery_generation"],
                name="unique_recording_section_generation",
            )
        ]


class Album(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="albums",
    )
    name = models.CharField(max_length=200)
    sort_index = models.IntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)
    notes = models.ManyToManyField(Note, related_name="albums", blank=True)

    class Meta:
        ordering = ["sort_index", "created_at"]

    def __str__(self):
        return self.name

    @classmethod
    def create_for_user(cls, user, name):
        next_index = cls.objects.filter(user=user).aggregate(m=Max("sort_index"))["m"]
        return cls.objects.create(
            user=user,
            name=name[:200],
            sort_index=(next_index if next_index is not None else -1) + 1,
        )

    @property
    def take_count(self):
        return self.notes.count()

    @property
    def last_updated(self):
        latest = self.notes.order_by("-created_at").values_list("created_at", flat=True).first()
        return latest or self.created_at

    @property
    def updated_label(self):
        local = timezone.localtime(self.last_updated)
        today = timezone.localtime(timezone.now()).date()
        date = local.date()
        if date == today:
            return f"Updated {local.strftime('%H:%M')}"
        if date == today - timedelta(days=1):
            return "Updated Yesterday"
        return f"Updated {local.strftime('%-d %b %Y')}"
