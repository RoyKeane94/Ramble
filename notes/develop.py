import json
import logging
import math
import time
import urllib.error
import urllib.request
from uuid import UUID, uuid4

from django.conf import settings

from core.logging import log_model_usage
from notes.ai_providers import (
    AIProviderError,
    GPT_SYSTEM_PROMPT,
    audio_format_from_upload,
    openrouter_transcribe_model,
    tidy_model,
    transcribe_openrouter,
)
from notes.models import Note
from notes.usage import usage_for_user
from notes.webhooks import notify_take_ready

log = logging.getLogger("ramble.develop")

MAX_AUDIO_BYTES = 40 * 1024 * 1024
# Skip GPT tidy for very short takes — not worth the latency, and less room to invent.
MIN_TIDY_DURATION = 5.0
# Conversational speech is ~2.5 wps; 4.5 leaves headroom for fast talkers.
MAX_WORDS_PER_SECOND = 4.5
MIN_WORD_BUDGET = 8
ALLOWED_AUDIO_TYPES = {
    "audio/webm",
    "audio/mp4",
    "audio/mpeg",
    "audio/wav",
    "audio/x-wav",
    "audio/ogg",
    "audio/mp3",
    "audio/aac",
    "audio/x-m4a",
    "video/webm",
    "application/octet-stream",
}


class DevelopError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def develop_note(*, request, audio_bytes, content_type, duration, note_id=None, created_at=None):
    if not getattr(settings, "OPENROUTER_API_KEY", "").strip():
        raise DevelopError("Transcription is not configured.", status=503)

    if not audio_bytes:
        raise DevelopError("Audio is required.")
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        raise DevelopError("That recording is too large to upload.")

    usage = usage_for_user(request.user)
    if usage["is_exhausted"]:
        raise DevelopError(usage["remaining_copy"], status=402)

    remaining_seconds = max(0.0, usage["remaining_minutes"] * 60)
    duration = max(0.0, float(duration or 0))
    if remaining_seconds < 1:
        raise DevelopError(usage["remaining_copy"], status=402)
    if duration > remaining_seconds + 1:
        duration = remaining_seconds

    note = _prepare_note(
        user=request.user,
        note_id=note_id,
        duration=duration,
        created_at=created_at,
    )

    started = time.monotonic()
    transcript_id = ""
    success = False
    try:
        _mark_stage(note, "transcribing", 0.16)
        payload = transcribe_openrouter(
            audio_bytes,
            audio_format=audio_format_from_upload("", content_type),
        )
        raw = str(payload.get("text") or "")
        transcript_id = str(payload.get("model") or openrouter_transcribe_model())
        note.mai_transcript = raw
        note.mai_model = transcript_id
        note.mai_transcription_ms = int(payload.get("latency_ms") or 0)
        note.save(update_fields=["mai_transcript", "mai_model", "mai_transcription_ms", "updated_at"])
        if _is_implausible_transcript(raw, duration):
            log.warning(
                "Rejecting implausible transcript words=%s duration=%.1fs transcript_id=%s",
                _word_count(raw),
                duration,
                transcript_id,
            )
            raw = ""
            note.mai_transcript = ""
            note.save(update_fields=["mai_transcript", "updated_at"])
        if duration < MIN_TIDY_DURATION:
            tidied = raw
        else:
            _mark_stage(note, "tidying", 0.86)
            tidied = _tidy_transcript(raw) or raw
        success = True
        _complete_note(note, raw=raw, tidied=tidied)
        return note
    except AIProviderError as exc:
        _fail_note(note, str(exc))
        raise DevelopError(str(exc), status=exc.status) from exc
    except DevelopError as exc:
        _fail_note(note, str(exc))
        raise
    except Exception as exc:
        message = str(exc) or "Transcription failed."
        _fail_note(note, message)
        raise DevelopError(message, status=502) from exc
    finally:
        log_model_usage(
            request=request,
            operation="mai_transcribe",
            model=openrouter_transcribe_model(),
            success=success,
            frame_id=note.id,
            audio_seconds=duration,
            latency_ms=int((time.monotonic() - started) * 1000),
            app_version="web",
            metadata={"transcript_id": transcript_id, "source": "web"},
        )


def _prepare_note(user, note_id, duration, created_at):
    pk = _parse_uuid(note_id) or uuid4()
    note = Note.objects.filter(user=user, id=pk).first()
    if note is None:
        note = Note(id=pk, user=user)
        if created_at is not None:
            note.created_at = created_at
    note.duration = duration
    note.is_processing = True
    note.processing_failed = False
    note.processing_error = ""
    note.processing_stage = "preparing"
    note.save()
    return note


def _parse_uuid(value):
    if not value:
        return None
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _mark_stage(note, stage, _progress=None):
    note.processing_stage = stage
    note.is_processing = True
    note.save(update_fields=["processing_stage", "is_processing", "updated_at"])


def _complete_note(note, raw, tidied):
    raw = _normalize_transcript(raw)
    tidied = _normalize_transcript(tidied) or raw
    note.raw_transcript = raw
    note.original_transcript = raw
    note.gpt_transcript = raw
    note.gpt_transcribe_transcript = raw
    note.tidied_text = tidied
    note.gpt_tidied_text = tidied
    note.gpt_transcribe_tidied_text = tidied
    note.did_gpt_tidy = True
    note.did_gpt_transcribe_tidy = True
    note.chosen_transcription_model = note.mai_model or openrouter_transcribe_model()
    note.mai_tidied_text = tidied
    note.is_processing = False
    note.processing_failed = False
    note.processing_error = ""
    note.processing_stage = "finishing"
    note.save()
    notify_take_ready(note, previously_ready=False)


def _fail_note(note, message):
    note.is_processing = False
    note.processing_failed = True
    note.processing_error = (message or "Transcription failed.")[:500]
    note.processing_stage = ""
    note.save(
        update_fields=[
            "is_processing",
            "processing_failed",
            "processing_error",
            "processing_stage",
            "updated_at",
        ]
    )


def _word_count(text):
    return len([part for part in (text or "").split() if part])


def _is_implausible_transcript(text, duration):
    """True when ASR returned far more words than the recording length can support."""
    words = _word_count(text)
    if words <= 0:
        return False
    budget = max(MIN_WORD_BUDGET, math.ceil(max(float(duration or 0), 0.0) * MAX_WORDS_PER_SECOND))
    return words > budget


def _normalize_transcript(text):
    collapsed = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = [line.strip() for line in collapsed.split("\n") if line.strip()]
    return "\n\n".join(paragraphs)


def _assembly_headers():
    return {"authorization": settings.ASSEMBLYAI_API_KEY}


def _http_json(method, url, *, headers=None, data=None, timeout=60):
    request = urllib.request.Request(url, data=data, method=method)
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            if not body:
                return {}
            return json.loads(body.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        log.error("HTTP %s %s failed: %s", method, url, detail[:400])
        raise DevelopError(f"Transcription request failed ({exc.code}).", status=502) from exc
    except urllib.error.URLError as exc:
        raise DevelopError("Could not reach the transcription service.", status=503) from exc


def _assembly_upload(audio_bytes, content_type):
    mime = (content_type or "application/octet-stream").split(";")[0].strip()
    if mime not in ALLOWED_AUDIO_TYPES:
        mime = "application/octet-stream"
    payload = _http_json(
        "POST",
        f"{ASSEMBLY_API_BASE}/v2/upload",
        headers={**_assembly_headers(), "Content-Type": mime},
        data=audio_bytes,
        timeout=120,
    )
    url = str(payload.get("upload_url") or "").strip()
    if not url:
        raise DevelopError("Invalid transcription response.", status=502)
    return url


def _assembly_submit(audio_url):
    body = json.dumps(
        {
            "audio_url": audio_url,
            "speech_models": [batch_model()],
            "language_code": language_code(),
            "prompt": ASSEMBLY_PROMPT,
        }
    ).encode("utf-8")
    payload = _http_json(
        "POST",
        f"{ASSEMBLY_API_BASE}/v2/transcript",
        headers={**_assembly_headers(), "Content-Type": "application/json"},
        data=body,
        timeout=60,
    )
    transcript_id = str(payload.get("id") or "").strip()
    if not transcript_id:
        raise DevelopError("Invalid transcription response.", status=502)
    return transcript_id


def _assembly_poll(transcript_id):
    url = f"{ASSEMBLY_API_BASE}/v2/transcript/{transcript_id}"
    for _ in range(90):
        payload = _http_json("GET", url, headers=_assembly_headers(), timeout=30)
        status = str(payload.get("status") or "")
        if status == "completed":
            text = _normalize_transcript(payload.get("text") or "")
            if not text:
                log.info(
                    "AssemblyAI completed with no speech transcript_id=%s duration=%s confidence=%s",
                    transcript_id,
                    payload.get("audio_duration"),
                    payload.get("confidence"),
                )
            return text
        if status == "error":
            message = str(payload.get("error") or "Transcription failed.").strip()
            raise DevelopError(message, status=502)
        time.sleep(2)
    raise DevelopError("Transcription timed out.", status=504)


def _tidy_transcript(raw):
    key = getattr(settings, "OPENAI_API_KEY", "") or ""
    if not key:
        return raw
    trimmed = (raw or "").strip()
    if not trimmed:
        return raw
    body = json.dumps(
        {
            "model": tidy_model(),
            "temperature": 0,
            "messages": [
                {"role": "system", "content": GPT_SYSTEM_PROMPT},
                {"role": "user", "content": trimmed},
            ],
        }
    ).encode("utf-8")
    try:
        payload = _http_json(
            "POST",
            "https://api.openai.com/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            data=body,
            timeout=120,
        )
    except DevelopError:
        log.exception("GPT tidy failed; using Microsoft transcript")
        return raw
    choices = payload.get("choices") or []
    if not choices:
        return raw
    content = ((choices[0].get("message") or {}).get("content") or "").strip()
    return content or raw
