"""Apply hybrid transcript selection and Microsoft upgrades to Note rows."""

from __future__ import annotations

import logging

from django.utils import timezone

from notes.develop import MIN_TIDY_DURATION, _normalize_transcript, _tidy_transcript
from notes.hybrid import (
    HybridMetrics,
    UpgradeRequest,
    evaluate_upgrade,
    hybrid_config,
    stitch_sections,
    validate_microsoft_result,
)
from notes.models import DeletedNote, Note, TranscriptionSection
from notes.webhooks import notify_take_ready

log = logging.getLogger("ramble.hybrid")


def note_is_deleted(user, note_id) -> bool:
    if not note_id:
        return False
    return DeletedNote.objects.filter(user=user, id=note_id).exists()


def remember_deleted_note(user, note_id):
    DeletedNote.objects.update_or_create(id=note_id, defaults={"user": user})
    TranscriptionSection.objects.filter(user=user, recording_id=note_id).delete()


def current_generation_sections(user, recording_id, generation: int | None = None):
    qs = TranscriptionSection.objects.filter(user=user, recording_id=recording_id)
    if generation is None:
        latest = qs.order_by("-recovery_generation").values_list("recovery_generation", flat=True).first()
        generation = latest or 0
    return qs.filter(recovery_generation=generation).order_by("section_index")


def assemble_microsoft_transcript(user, recording_id, *, expected_count=None, generation=None) -> dict:
    sections = list(current_generation_sections(user, recording_id, generation))
    payload = [
        {
            "index": section.section_index,
            "text": section.transcript_text,
            "start_seconds": section.start_ms / 1000.0,
            "end_seconds": section.end_ms / 1000.0,
            "words": section.words or [],
        }
        for section in sections
        if section.transcription_status == TranscriptionSection.TRANSCRIBE_COMPLETE
    ]
    expected = expected_count if expected_count is not None else (len(sections) or None)
    stitched = stitch_sections(payload, expected_count=expected)
    billed = sum(section.billed_seconds for section in sections)
    return {
        **stitched,
        "expected_sections": expected,
        "present_sections": len(payload),
        "billed_seconds": billed,
        "generation": sections[0].recovery_generation if sections else (generation or 0),
    }


def apply_microsoft_upgrade(note: Note, raw: str, *, expected_sections=None, present_sections=None, tidied=None):
    if note_is_deleted(note.user, note.id):
        return {"applied": False, "reason": "deleted"}

    request = UpgradeRequest(
        microsoft_text=raw,
        duration=note.duration,
        expected_sections=expected_sections,
        present_sections=present_sections,
        apple_text=note.apple_speech_transcript,
        user_edited=note.is_edited,
        current_revision=note.transcript_revision,
        incoming_revision=note.transcript_revision + 1,
        current_source=note.transcript_source or ("user" if note.is_edited else ""),
    )
    verdict = evaluate_upgrade(request)
    metrics = dict(note.hybrid_metrics or {})
    if not verdict["apply"]:
        metrics["rejected_upgrades"] = int(metrics.get("rejected_upgrades") or 0) + 1
        note.hybrid_metrics = metrics
        if not (note.mai_transcript or "").strip():
            note.mai_transcript = _normalize_transcript(raw)
        note.save(update_fields=["hybrid_metrics", "mai_transcript", "updated_at"])
        return {"applied": False, "reason": verdict["reason"]}

    raw = _normalize_transcript(verdict.get("text") or raw)
    note.mai_transcript = raw
    note.raw_transcript = raw
    note.original_transcript = raw
    previously_ready = bool((note.display_text or "").strip()) and not note.is_processing

    if note.is_edited:
        note.save(update_fields=["mai_transcript", "raw_transcript", "original_transcript", "updated_at"])
        return {"applied": False, "reason": "user_edited"}

    if tidied is None:
        if note.duration < MIN_TIDY_DURATION:
            tidied = raw
        else:
            tidied = _tidy_transcript(raw) or raw
    tidied = _normalize_transcript(tidied) or raw

    used_apple = note.transcript_source == "apple" or note.is_provisional
    note.mai_tidied_text = tidied
    note.gpt_tidied_text = tidied
    note.tidied_text = tidied
    note.gpt_transcript = raw
    note.did_gpt_tidy = True
    note.did_gpt_transcribe_tidy = True
    note.is_processing = False
    note.is_provisional = False
    note.processing_failed = False
    note.processing_error = ""
    note.processing_status = "complete"
    note.transcript_source = "microsoft"
    note.transcript_revision = note.transcript_revision + 1
    note.final_transcript_at = timezone.now()
    note.chosen_transcription_model = note.mai_model or note.chosen_transcription_model
    metrics["upgraded"] = bool(used_apple)
    metrics["final_provider"] = "microsoft"
    if used_apple:
        metrics["apple_fallback"] = True
    note.hybrid_metrics = metrics
    note.save()
    notify_take_ready(note, previously_ready=previously_ready)
    return {"applied": True, "reason": "ok", "deferred": bool(verdict.get("defer"))}


def apply_stitched_sections(note: Note, assembled: dict) -> dict:
    if not assembled.get("reliable"):
        return {"applied": False, "reason": assembled.get("reason") or "unreliable", "recover": True}
    verdict = validate_microsoft_result(
        assembled.get("text") or "",
        duration=note.duration,
        expected_sections=assembled.get("expected_sections"),
        present_sections=assembled.get("present_sections"),
        apple_text=note.apple_speech_transcript,
    )
    if not verdict["ok"]:
        return {"applied": False, "reason": verdict["reason"], "recover": True}
    billed = float(assembled.get("billed_seconds") or 0)
    metrics = dict(note.hybrid_metrics or {})
    metrics["microsoft_billed_seconds"] = billed
    rate = hybrid_config()["cost_per_minute"]
    metrics["estimated_cost"] = round((billed / 60.0) * rate, 6)
    note.hybrid_metrics = metrics
    note.save(update_fields=["hybrid_metrics", "updated_at"])
    return apply_microsoft_upgrade(
        note,
        verdict["text"],
        expected_sections=assembled.get("expected_sections"),
        present_sections=assembled.get("present_sections"),
    )


def record_metrics(note: Note, payload: dict):
    current = dict(note.hybrid_metrics or {})
    allowed = set(HybridMetrics().as_dict().keys())
    for key, value in (payload or {}).items():
        if key in allowed:
            current[key] = value
    note.hybrid_metrics = current
    note.save(update_fields=["hybrid_metrics", "updated_at"])
