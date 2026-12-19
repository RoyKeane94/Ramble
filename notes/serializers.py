from rest_framework import serializers

from .models import Album, Note
from .webhooks import note_is_ready, notify_take_ready


class NoteSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField()
    next_action_text = serializers.CharField(required=False, allow_blank=True, default="")

    class Meta:
        model = Note
        fields = (
            "id",
            "created_at",
            "updated_at",
            "tidied_text",
            "raw_transcript",
            "original_transcript",
            "boosted_transcript",
            "gpt_transcript",
            "gpt_transcribe_transcript",
            "whisper_1_transcript",
            "gpt_transcribe_tidied_text",
            "whisper_1_tidied_text",
            "chosen_transcription_model",
            "transcription_route_summary",
            "apple_speech_transcript",
            "apple_speech_tidied_text",
            "gpt_realtime_transcript",
            "gpt_realtime_tidied_text",
            "mai_transcript",
            "mai_tidied_text",
            "mai_model",
            "comparison_pending",
            "assembly_transcription_ms",
            "apple_speech_transcription_ms",
            "gpt_realtime_transcription_ms",
            "mai_transcription_ms",
            "processing_status",
            "transcript_source",
            "transcript_revision",
            "is_provisional",
            "sync_status",
            "recovery_generation",
            "hybrid_metrics",
            "stopped_at",
            "first_transcript_at",
            "final_transcript_at",
            "gpt_tidied_text",
            "next_action_text",
            "edited_text",
            "edited_at",
            "duration",
            "is_starred",
            "is_processing",
            "is_refining",
            "is_polishing",
            "tidy_pending",
            "did_gpt_tidy",
            "did_gpt_transcribe_tidy",
            "processing_stage",
            "processing_log",
            "processing_failed",
            "processing_error",
        )
        read_only_fields = ("updated_at",)

    def validate_hybrid_metrics(self, value):
        if not isinstance(value, dict):
            return {}
        blocked = {"transcript", "text", "apple", "microsoft", "raw"}
        return {key: item for key, item in value.items() if key not in blocked}

    def validate_next_action_text(self, value):
        return "" if value is None else value

    def create(self, validated_data):
        validated_data.setdefault("next_action_text", "")
        self._keep_completed_transcript(None, validated_data)
        note = super().create(validated_data)
        notify_take_ready(note, previously_ready=False)
        return note

    def update(self, instance, validated_data):
        if "next_action_text" in validated_data and validated_data["next_action_text"] is None:
            validated_data["next_action_text"] = ""
        previously_ready = note_is_ready(instance)
        self._protect_user_edits(instance, validated_data)
        self._protect_revision(instance, validated_data)
        self._keep_completed_transcript(instance, validated_data)
        note = super().update(instance, validated_data)
        notify_take_ready(note, previously_ready=previously_ready)
        return note

    def _protect_user_edits(self, instance, validated_data):
        if instance is None or not instance.is_edited:
            incoming_edited_at = validated_data.get("edited_at")
            if incoming_edited_at and instance is not None and instance.edited_at:
                if incoming_edited_at < instance.edited_at:
                    validated_data.pop("edited_text", None)
                    validated_data.pop("edited_at", None)
            return
        incoming_edited_at = validated_data.get("edited_at")
        if incoming_edited_at and instance.edited_at and incoming_edited_at >= instance.edited_at:
            return
        validated_data["edited_text"] = instance.edited_text
        validated_data["edited_at"] = instance.edited_at
        validated_data["transcript_source"] = "user"

    def _protect_revision(self, instance, validated_data):
        if instance is None:
            return
        incoming = validated_data.get("transcript_revision")
        if incoming is None:
            return
        try:
            incoming = int(incoming)
        except (TypeError, ValueError):
            return
        if incoming < instance.transcript_revision:
            for key in (
                "gpt_tidied_text",
                "tidied_text",
                "mai_tidied_text",
                "mai_transcript",
                "gpt_transcript",
                "transcript_source",
                "transcript_revision",
                "is_provisional",
                "processing_status",
            ):
                validated_data.pop(key, None)

    def _keep_completed_transcript(self, instance, validated_data):
        incoming_text = self._completed_text(validated_data, instance)
        existing_text = self._completed_text({}, instance) if instance is not None else ""

        if existing_text and not incoming_text:
            for key in (
                "gpt_tidied_text",
                "tidied_text",
                "gpt_transcript",
                "gpt_transcribe_transcript",
                "whisper_1_transcript",
                "gpt_transcribe_tidied_text",
                "whisper_1_tidied_text",
                "apple_speech_transcript",
                "apple_speech_tidied_text",
                "gpt_realtime_transcript",
                "gpt_realtime_tidied_text",
                "mai_transcript",
                "mai_tidied_text",
                "mai_model",
                "comparison_pending",
                "assembly_transcription_ms",
                "apple_speech_transcription_ms",
                "gpt_realtime_transcription_ms",
                "mai_transcription_ms",
                "did_gpt_transcribe_tidy",
                "did_gpt_tidy",
                "edited_text",
                "edited_at",
                "next_action_text",
            ):
                validated_data.pop(key, None)
            incoming_text = existing_text

        if incoming_text:
            validated_data["processing_failed"] = False
            validated_data["processing_error"] = ""
            if not validated_data.get("is_processing"):
                validated_data["is_processing"] = False

    @staticmethod
    def _completed_text(data, instance):
        def field(name):
            if name in data:
                value = data.get(name)
            elif instance is not None:
                value = getattr(instance, name)
            else:
                value = ""
            return (value or "").strip() if isinstance(value, str) else value

        if field("edited_at"):
            edited = field("edited_text")
            if edited:
                return edited
        for name in ("gpt_tidied_text", "tidied_text"):
            value = field(name)
            if value:
                return value
        return ""


class AlbumSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField()
    note_ids = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        allow_empty=True,
        write_only=False,
    )
    take_count = serializers.SerializerMethodField()
    last_updated = serializers.SerializerMethodField()

    class Meta:
        model = Album
        fields = (
            "id",
            "name",
            "sort_index",
            "created_at",
            "note_ids",
            "take_count",
            "last_updated",
        )

    def get_take_count(self, instance):
        return instance.take_count

    def get_last_updated(self, instance):
        return instance.last_updated

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["note_ids"] = [str(note_id) for note_id in instance.notes.values_list("id", flat=True)]
        return data

    def create(self, validated_data):
        note_ids = validated_data.pop("note_ids", [])
        album = Album.objects.create(**validated_data)
        self._set_notes(album, note_ids)
        return album

    def update(self, instance, validated_data):
        note_ids = validated_data.pop("note_ids", None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if note_ids is not None:
            self._set_notes(instance, note_ids)
        return instance

    def _set_notes(self, album, note_ids):
        notes = Note.objects.filter(user=album.user, id__in=note_ids)
        album.notes.set(notes)
