from django.utils.dateparse import parse_datetime
from rest_framework import status, viewsets
from rest_framework.decorators import api_view, parser_classes, permission_classes
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import BasePermission, IsAuthenticated

from accounts.entitlements import refresh_account_active
from rest_framework.response import Response

from .ai_providers import (
    AIProviderError,
    audio_format_from_upload,
    mint_streaming_token,
    public_ai_config,
    transcribe_openrouter,
)
from .develop import DevelopError, develop_note
from .hybrid import hybrid_config, stitch_sections
from .hybrid_apply import (
    apply_stitched_sections,
    assemble_microsoft_transcript,
    note_is_deleted,
    record_metrics,
    remember_deleted_note,
)
from .models import Album, Note, TranscriptionSection
from .serializers import AlbumSerializer, NoteSerializer
from .usage import usage_for_user


class RecordingAccess(BasePermission):
    message = "Your subscription has ended. Restart it to record."

    def has_permission(self, request, view):
        user = request.user
        if user.apple_original_transaction_id:
            return refresh_account_active(user)
        return user.account_active


class NoteViewSet(viewsets.ModelViewSet):
    serializer_class = NoteSerializer
    lookup_field = "id"

    def get_queryset(self):
        return Note.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        note_id = serializer.validated_data.get("id")
        if note_is_deleted(self.request.user, note_id):
            from rest_framework.exceptions import ValidationError

            raise ValidationError("This take was deleted.")
        serializer.save(user=self.request.user)

    def update(self, request, *args, **kwargs):
        kwargs["partial"] = True
        instance = self.get_object_or_none()
        if instance is None:
            lookup_id = self.kwargs.get(self.lookup_field)
            if note_is_deleted(request.user, lookup_id):
                return Response({"detail": "This take was deleted."}, status=status.HTTP_410_GONE)
            data = {**request.data}
            data.setdefault("id", str(lookup_id))
            data.setdefault("next_action_text", "")
            serializer = self.get_serializer(data=data)
            serializer.is_valid(raise_exception=True)
            serializer.save(user=request.user)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return super().update(request, *args, **kwargs)

    def perform_destroy(self, instance):
        remember_deleted_note(self.request.user, instance.id)
        instance.delete()

    def get_object_or_none(self):
        queryset = self.filter_queryset(self.get_queryset())
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        filter_kwargs = {self.lookup_field: self.kwargs[lookup_url_kwarg]}
        return queryset.filter(**filter_kwargs).first()


class AlbumViewSet(viewsets.ModelViewSet):
    serializer_class = AlbumSerializer
    lookup_field = "id"

    def get_queryset(self):
        return Album.objects.filter(user=self.request.user).prefetch_related("notes")

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    def update(self, request, *args, **kwargs):
        kwargs["partial"] = True
        instance = self.get_object_or_none()
        if instance is None:
            data = {**request.data}
            data.setdefault("id", str(self.kwargs.get(self.lookup_field)))
            serializer = self.get_serializer(data=data)
            serializer.is_valid(raise_exception=True)
            serializer.save(user=request.user)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return super().update(request, *args, **kwargs)

    def get_object_or_none(self):
        queryset = self.filter_queryset(self.get_queryset())
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        filter_kwargs = {self.lookup_field: self.kwargs[lookup_url_kwarg]}
        return queryset.filter(**filter_kwargs).first()


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def transcription_config(request):
    """Return server-owned model names. Never includes API keys."""
    return Response(public_ai_config())


@api_view(["POST"])
@permission_classes([IsAuthenticated, RecordingAccess])
def transcription_stream_token(request):
    """Mint a short-lived AssemblyAI streaming token for the authenticated client."""
    data = request.data if isinstance(request.data, dict) else {}

    def _optional_int(key):
        value = data.get(key)
        if value is None or value == "":
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    try:
        payload = mint_streaming_token(
            expires_in_seconds=_optional_int("expires_in_seconds"),
            max_session_duration_seconds=_optional_int("max_session_duration_seconds"),
        )
    except AIProviderError as exc:
        return Response({"detail": str(exc)}, status=exc.status)
    return Response(payload)


@api_view(["POST"])
@permission_classes([IsAuthenticated, RecordingAccess])
@parser_classes([MultiPartParser, FormParser])
def transcription_mai(request):
    """Proxy a comparison take to OpenRouter MAI-Transcribe. Audio is not stored."""
    audio = request.FILES.get("audio")
    if audio is None:
        return Response({"detail": "Audio is required."}, status=status.HTTP_400_BAD_REQUEST)

    audio_bytes = audio.read()
    audio_format = audio_format_from_upload(getattr(audio, "name", ""), audio.content_type or "")
    try:
        payload = transcribe_openrouter(audio_bytes, audio_format=audio_format)
    except AIProviderError as exc:
        return Response({"detail": str(exc)}, status=exc.status)
    return Response(payload)


def _parse_uuid(value):
    from uuid import UUID

    if not value:
        return None
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _int_field(data, key, default=0):
    try:
        return int(data.get(key) if data.get(key) not in (None, "") else default)
    except (TypeError, ValueError):
        return default


@api_view(["POST"])
@permission_classes([IsAuthenticated, RecordingAccess])
@parser_classes([MultiPartParser, FormParser])
def transcription_mai_section(request):
    """Transcribe one Microsoft section. Idempotent and safe to retry."""
    if not hybrid_config()["enabled"]:
        return transcription_mai(request)

    recording_id = _parse_uuid(request.data.get("recording_id") or request.data.get("id"))
    if recording_id is None:
        return Response({"detail": "Recording id is required."}, status=status.HTTP_400_BAD_REQUEST)
    if note_is_deleted(request.user, recording_id):
        return Response({"detail": "This take was deleted."}, status=status.HTTP_410_GONE)

    audio = request.FILES.get("audio")
    if audio is None:
        return Response({"detail": "Audio is required."}, status=status.HTTP_400_BAD_REQUEST)

    section_index = _int_field(request.data, "section_index", 0)
    generation = _int_field(request.data, "recovery_generation", 0)
    start_ms = _int_field(request.data, "start_ms", 0)
    end_ms = _int_field(request.data, "end_ms", 0)
    overlap_ms = _int_field(request.data, "overlap_ms", 0)
    expected_count = request.data.get("expected_section_count")
    try:
        expected_count = int(expected_count) if expected_count not in (None, "") else None
    except (TypeError, ValueError):
        expected_count = None
    idempotency_key = str(request.data.get("idempotency_key") or "").strip()
    if not idempotency_key:
        idempotency_key = f"{recording_id}:{generation}:{section_index}"

    usage = usage_for_user(request.user)
    if usage["is_exhausted"]:
        return Response({"detail": usage["remaining_copy"]}, status=status.HTTP_402_PAYMENT_REQUIRED)

    section, _created = TranscriptionSection.objects.get_or_create(
        idempotency_key=idempotency_key,
        defaults={
            "user": request.user,
            "recording_id": recording_id,
            "section_index": section_index,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "overlap_ms": overlap_ms,
            "recovery_generation": generation,
            "upload_status": TranscriptionSection.UPLOAD_UPLOADED,
        },
    )
    if section.user_id != request.user.id:
        return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)

    note = Note.objects.filter(user=request.user, id=recording_id).first()
    if note is not None and section.note_id is None:
        section.note = note
        section.save(update_fields=["note", "updated_at"])

    if (
        section.transcription_status == TranscriptionSection.TRANSCRIBE_COMPLETE
        and (section.transcript_text or "").strip()
    ):
        assembled = assemble_microsoft_transcript(
            request.user,
            recording_id,
            expected_count=expected_count,
            generation=generation,
        )
        return Response(_section_response(section, assembled, cached=True))

    audio_bytes = audio.read()
    audio_format = audio_format_from_upload(getattr(audio, "name", ""), audio.content_type or "")
    section.attempts += 1
    section.upload_status = TranscriptionSection.UPLOAD_UPLOADED
    section.transcription_status = TranscriptionSection.TRANSCRIBE_RUNNING
    section.save(update_fields=["attempts", "upload_status", "transcription_status", "updated_at"])
    try:
        payload = transcribe_openrouter(audio_bytes, audio_format=audio_format)
    except AIProviderError as exc:
        section.transcription_status = TranscriptionSection.TRANSCRIBE_FAILED
        section.upload_status = TranscriptionSection.UPLOAD_FAILED
        section.last_error = str(exc)[:300]
        section.save(
            update_fields=["transcription_status", "upload_status", "last_error", "updated_at"]
        )
        return Response({"detail": str(exc)}, status=exc.status)

    duration_seconds = max(0.0, (end_ms - start_ms) / 1000.0)
    section.transcript_text = str(payload.get("text") or "")
    section.words = payload.get("words") or []
    section.billed_seconds = duration_seconds
    section.transcription_status = TranscriptionSection.TRANSCRIBE_COMPLETE
    section.last_error = ""
    section.save(
        update_fields=[
            "transcript_text",
            "words",
            "billed_seconds",
            "transcription_status",
            "last_error",
            "updated_at",
        ]
    )

    assembled = assemble_microsoft_transcript(
        request.user,
        recording_id,
        expected_count=expected_count,
        generation=generation,
    )
    # Live uploads have no final count. Persist the section without
    # publishing a prefix as the recording's complete transcript.
    if (
        expected_count is not None
        and expected_count == assembled.get("present_sections")
        and note is not None
        and assembled.get("reliable")
        and assembled.get("text")
        and not note.is_edited
    ):
        note.mai_transcript = assembled.get("text") or note.mai_transcript
        note.save(update_fields=["mai_transcript", "updated_at"])
    return Response(_section_response(section, assembled, cached=False, payload=payload))


def _section_response(section, assembled, *, cached, payload=None):
    payload = payload or {}
    return {
        "text": section.transcript_text,
        "model": payload.get("model") or "",
        "label": payload.get("label") or "",
        "latency_ms": payload.get("latency_ms") or 0,
        "words": section.words or [],
        "section_index": section.section_index,
        "idempotency_key": section.idempotency_key,
        "cached": cached,
        "stitched_text": assembled.get("text") or "",
        "stitched_reliable": bool(assembled.get("reliable")),
        "stitch_reason": assembled.get("reason") or "",
        "present_sections": assembled.get("present_sections") or 0,
        "expected_sections": assembled.get("expected_sections"),
        "billed_seconds": assembled.get("billed_seconds") or 0,
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def transcription_mai_session(request, recording_id):
    parsed = _parse_uuid(recording_id)
    if parsed is None:
        return Response({"detail": "Recording id is required."}, status=status.HTTP_400_BAD_REQUEST)
    if note_is_deleted(request.user, parsed):
        return Response({"detail": "This take was deleted."}, status=status.HTTP_410_GONE)
    expected = request.query_params.get("expected_section_count")
    try:
        expected = int(expected) if expected not in (None, "") else None
    except (TypeError, ValueError):
        expected = None
    assembled = assemble_microsoft_transcript(request.user, parsed, expected_count=expected)
    sections = [
        {
            "section_index": section.section_index,
            "start_ms": section.start_ms,
            "end_ms": section.end_ms,
            "overlap_ms": section.overlap_ms,
            "upload_status": section.upload_status,
            "transcription_status": section.transcription_status,
            "idempotency_key": section.idempotency_key,
            "text": section.transcript_text,
        }
        for section in TranscriptionSection.objects.filter(user=request.user, recording_id=parsed)
    ]
    return Response({**assembled, "sections": sections})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def transcription_mai_combine(request):
    data = request.data if isinstance(request.data, dict) else {}
    sections = data.get("sections") or []
    expected = data.get("expected_section_count")
    try:
        expected = int(expected) if expected not in (None, "") else None
    except (TypeError, ValueError):
        expected = None
    assembled = stitch_sections(sections, expected_count=expected)
    recording_id = _parse_uuid(data.get("recording_id"))
    if recording_id and note_is_deleted(request.user, recording_id):
        return Response({"detail": "This take was deleted."}, status=status.HTTP_410_GONE)
    note = Note.objects.filter(user=request.user, id=recording_id).first() if recording_id else None
    applied = None
    if note is not None:
        applied = apply_stitched_sections(note, assembled)
        metrics = data.get("metrics")
        if isinstance(metrics, dict):
            record_metrics(note, metrics)
    return Response({**assembled, "upgrade": applied})


@api_view(["POST"])
@parser_classes([MultiPartParser, FormParser])
def develop_take(request):
    audio = request.FILES.get("audio")
    if audio is None:
        return Response({"detail": "Audio is required."}, status=status.HTTP_400_BAD_REQUEST)

    try:
        duration = float(request.data.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0

    created_raw = str(request.data.get("created_at") or "").strip()
    if created_raw.endswith("Z"):
        created_raw = created_raw[:-1] + "+00:00"
    created_at = parse_datetime(created_raw) if created_raw else None
    audio_bytes = audio.read()
    try:
        note = develop_note(
            request=request,
            audio_bytes=audio_bytes,
            content_type=audio.content_type,
            duration=duration,
            note_id=request.data.get("id"),
            created_at=created_at,
        )
    except DevelopError as exc:
        return Response({"detail": str(exc)}, status=exc.status)

    return Response(NoteSerializer(note).data, status=status.HTTP_200_OK)
