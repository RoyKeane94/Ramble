"""Hybrid Apple Speech + Microsoft MAI transcription policy.

Pure functions used by the API and automated tests. No provider names are
required by callers beyond the existing Apple / Microsoft lanes.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Iterable

from django.conf import settings


PROCESSING_STATES = (
    "recording",
    "saved_locally",
    "awaiting_connection",
    "transcription_pending",
    "provisional_transcript",
    "tidying",
    "complete",
    "retry_pending",
    "failed",
)

# Conversational speech is ~2.5 wps; 4.5 leaves headroom for fast talkers.
MAX_WORDS_PER_SECOND = 4.5
MIN_WORD_BUDGET = 8
# Truncation: far fewer words than a normal take of this length.
MIN_WORDS_PER_SECOND = 0.45
MIN_SPARSE_DURATION = 8.0

WORD_RE = re.compile(r"\S+")
TOKEN_RE = re.compile(r"[^\w']+", re.UNICODE)


def _env_bool(name: str, default: bool) -> bool:
    raw = getattr(settings, name, default)
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(getattr(settings, name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(getattr(settings, name, default))
    except (TypeError, ValueError):
        return default


def hybrid_config() -> dict:
    return {
        "enabled": _env_bool("HYBRID_TRANSCRIPTION_ENABLED", True),
        "microsoft_wait_threshold_ms": max(0, _env_int("MICROSOFT_WAIT_THRESHOLD_MS", 3000)),
        "chunk_seconds": max(1.0, _env_float("TRANSCRIPTION_CHUNK_SECONDS", 15.0)),
        "min_chunk_seconds": max(1.0, _env_float("TRANSCRIPTION_MIN_CHUNK_SECONDS", 13.0)),
        "overlap_seconds": max(0.0, _env_float("TRANSCRIPTION_OVERLAP_SECONDS", 2.0)),
        "cost_per_minute": max(0.0, _env_float("TRANSCRIPTION_COST_PER_MINUTE", 0.0)),
    }


def word_count(text: str) -> int:
    return len([part for part in (text or "").split() if part])


def normalize_transcript(text: str) -> str:
    collapsed = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = [line.strip() for line in collapsed.split("\n") if line.strip()]
    return "\n\n".join(paragraphs)


def tokenize(text: str) -> list[str]:
    return WORD_RE.findall(text or "")


def normalize_token(token: str) -> str:
    return TOKEN_RE.sub("", token or "").lower()


def is_implausible_transcript(text: str, duration: float) -> bool:
    words = word_count(text)
    if words <= 0:
        return False
    budget = max(MIN_WORD_BUDGET, math.ceil(max(float(duration or 0), 0.0) * MAX_WORDS_PER_SECOND))
    return words > budget


def is_truncated_transcript(text: str, duration: float) -> bool:
    words = word_count(text)
    if words <= 0:
        return True
    if float(duration or 0) < MIN_SPARSE_DURATION:
        return False
    floor = max(4, int(math.floor(float(duration) * MIN_WORDS_PER_SECOND)))
    return words < floor


def usable_transcript(text: str, duration: float = 0.0) -> bool:
    trimmed = (text or "").strip()
    if not trimmed:
        return False
    if is_implausible_transcript(trimmed, duration):
        return False
    return True


def display_transcript(
    *,
    edited_text: str = "",
    edited_at=None,
    mai_tidied_text: str = "",
    mai_transcript: str = "",
    apple_speech_transcript: str = "",
    gpt_tidied_text: str = "",
    tidied_text: str = "",
) -> str:
    if edited_at is not None and (edited_text or "").strip():
        return edited_text
    for value in (
        mai_tidied_text,
        gpt_tidied_text,
        tidied_text,
        mai_transcript,
        apple_speech_transcript,
    ):
        if (value or "").strip():
            return value
    return ""


def _word_time(word: dict, key: str):
    if not isinstance(word, dict):
        return None
    for candidate in (key, f"{key}_time", f"{key}Time", "timestamp" if key == "start" else None):
        if not candidate:
            continue
        value = word.get(candidate)
        if value is None:
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def _word_text(word) -> str:
    if isinstance(word, str):
        return word
    if isinstance(word, dict):
        return str(word.get("word") or word.get("text") or word.get("token") or "")
    return ""


def stitch_with_timestamps(sections: list[dict], overlap_seconds: float) -> str | None:
    """Drop later-section words that fall inside the previous section's audio window."""
    assembled: list[str] = []
    previous_end = None
    used = False
    for section in sections:
        words = section.get("words") or []
        if not words:
            return None
        start = float(section.get("start_seconds") or 0)
        kept: list[str] = []
        for word in words:
            token = _word_text(word).strip()
            if not token:
                continue
            word_start = _word_time(word, "start")
            absolute = None if word_start is None else start + word_start
            if previous_end is not None and absolute is not None and absolute < previous_end - 0.04:
                used = True
                continue
            kept.append(token)
        if not kept and assembled:
            continue
        assembled.extend(kept)
        previous_end = float(section.get("end_seconds") or previous_end or 0)
    if not used and overlap_seconds > 0:
        return None
    text = " ".join(assembled).strip()
    return text or None


def _overlap_match_length(left: list[str], right: list[str], overlap_seconds: float) -> int:
    if not left or not right:
        return 0
    max_overlap = min(len(left), len(right), max(6, int(round(overlap_seconds * 5)) + 4))
    left_norm = [normalize_token(token) for token in left]
    right_norm = [normalize_token(token) for token in right]
    for length in range(max_overlap, 0, -1):
        if left_norm[-length:] == right_norm[:length] and any(left_norm[-length:]):
            return length
    return 0


def stitch_sections(
    sections: Iterable[dict],
    *,
    expected_count: int | None = None,
    overlap_seconds: float | None = None,
) -> dict:
    """Combine Microsoft section transcripts in index order.

    Returns ``reliable=False`` when sections are missing, duplicated, or the
    overlap cannot be aligned. Callers should recover from the full recording.
    """
    config = hybrid_config()
    overlap = config["overlap_seconds"] if overlap_seconds is None else float(overlap_seconds)
    items = [dict(section) for section in sections]
    if not items:
        return {"text": "", "reliable": False, "reason": "missing_sections"}

    indexes = [int(section.get("index", section.get("section_index", 0))) for section in items]
    if len(indexes) != len(set(indexes)):
        return {"text": "", "reliable": False, "reason": "duplicated_sections"}

    ordered = sorted(zip(indexes, items), key=lambda pair: pair[0])
    expected = expected_count if expected_count is not None else (ordered[-1][0] + 1)
    present = {index for index, _ in ordered}
    missing = [index for index in range(expected) if index not in present]
    if missing:
        return {"text": "", "reliable": False, "reason": "missing_sections", "missing": missing}

    texts = []
    for index, section in ordered:
        text = normalize_transcript(section.get("text") or "")
        texts.append(text)

    if len(texts) == 1:
        return {"text": texts[0], "reliable": bool(texts[0]), "reason": "single_section"}

    timed = stitch_with_timestamps([section for _, section in ordered], overlap)
    if timed:
        return {"text": timed, "reliable": True, "reason": "timestamps"}

    combined_tokens = tokenize(texts[0])
    reliable = True
    reasons = []
    for previous, current in zip(texts, texts[1:]):
        right_tokens = tokenize(current)
        if not combined_tokens:
            combined_tokens = right_tokens
            continue
        if not right_tokens:
            reasons.append("empty_section")
            reliable = False
            continue
        match = _overlap_match_length(combined_tokens, right_tokens, overlap)
        if match:
            combined_tokens.extend(right_tokens[match:])
        else:
            if overlap > 0 and word_count(previous) >= 4 and word_count(current) >= 4:
                reliable = False
                reasons.append("unaligned_overlap")
            combined_tokens.extend(right_tokens)

    text = " ".join(combined_tokens).strip()
    if not text:
        return {"text": "", "reliable": False, "reason": "empty"}
    return {
        "text": text,
        "reliable": reliable,
        "reason": "stitched" if reliable else (reasons[0] if reasons else "unreliable"),
    }


def validate_microsoft_result(
    text: str,
    *,
    duration: float,
    expected_sections: int | None = None,
    present_sections: int | None = None,
    apple_text: str = "",
) -> dict:
    trimmed = normalize_transcript(text)
    if not trimmed:
        return {"ok": False, "reason": "empty"}
    if expected_sections is not None and present_sections is not None and present_sections < expected_sections:
        return {"ok": False, "reason": "missing_sections"}
    if is_implausible_transcript(trimmed, duration):
        return {"ok": False, "reason": "implausible"}
    if is_truncated_transcript(trimmed, duration):
        apple_words = word_count(apple_text)
        microsoft_words = word_count(trimmed)
        if apple_words >= 8 and microsoft_words < max(4, int(apple_words * 0.45)):
            return {"ok": False, "reason": "truncated"}
        if duration >= MIN_SPARSE_DURATION and microsoft_words < 4:
            return {"ok": False, "reason": "truncated"}
    return {"ok": True, "reason": "ok", "text": trimmed}


@dataclass
class StopSnapshot:
    elapsed_ms: int
    online: bool
    microsoft_text: str = ""
    microsoft_complete: bool = False
    microsoft_sections_expected: int | None = None
    microsoft_sections_present: int | None = None
    apple_text: str = ""
    apple_available: bool = True
    duration: float = 0.0
    user_edited: bool = False


@dataclass
class StopDecision:
    scenario: str
    source: str
    text: str
    provisional: bool
    wait_for_microsoft: bool
    tidy: bool
    processing_status: str
    status_label: str
    keep_microsoft_running: bool = True


def select_transcript_on_stop(snapshot: StopSnapshot, *, threshold_ms: int | None = None) -> StopDecision:
    """Choose the transcript shown after Stop. Threshold is a selection deadline."""
    config = hybrid_config()
    deadline = config["microsoft_wait_threshold_ms"] if threshold_ms is None else int(threshold_ms)
    microsoft = validate_microsoft_result(
        snapshot.microsoft_text,
        duration=snapshot.duration,
        expected_sections=snapshot.microsoft_sections_expected,
        present_sections=snapshot.microsoft_sections_present,
        apple_text=snapshot.apple_text,
    )
    apple_ok = snapshot.apple_available and usable_transcript(snapshot.apple_text, snapshot.duration)

    if snapshot.user_edited:
        return StopDecision(
            scenario="edited",
            source="user",
            text="",
            provisional=False,
            wait_for_microsoft=False,
            tidy=False,
            processing_status="complete",
            status_label="",
        )

    microsoft_ready = snapshot.microsoft_complete and microsoft["ok"]
    if snapshot.online and microsoft_ready and snapshot.elapsed_ms <= deadline:
        return StopDecision(
            scenario="A",
            source="microsoft",
            text=microsoft["text"],
            provisional=False,
            wait_for_microsoft=False,
            tidy=True,
            processing_status="tidying",
            status_label="",
        )

    if not snapshot.online:
        if apple_ok:
            return StopDecision(
                scenario="C",
                source="apple",
                text=normalize_transcript(snapshot.apple_text),
                provisional=True,
                wait_for_microsoft=False,
                tidy=False,
                processing_status="awaiting_connection",
                status_label="Saved on device",
            )
        return StopDecision(
            scenario="D",
            source="pending",
            text="",
            provisional=False,
            wait_for_microsoft=False,
            tidy=False,
            processing_status="awaiting_connection",
            status_label="Saved on device",
        )

    if snapshot.elapsed_ms < deadline and not microsoft_ready:
        return StopDecision(
            scenario="waiting",
            source="pending",
            text="",
            provisional=False,
            wait_for_microsoft=True,
            tidy=False,
            processing_status="transcription_pending",
            status_label="",
        )

    if apple_ok:
        return StopDecision(
            scenario="B",
            source="apple",
            text=normalize_transcript(snapshot.apple_text),
            provisional=True,
            wait_for_microsoft=False,
            tidy=False,
            processing_status="provisional_transcript",
            status_label="Better transcription coming…",
        )

    if microsoft_ready:
        return StopDecision(
            scenario="A",
            source="microsoft",
            text=microsoft["text"],
            provisional=False,
            wait_for_microsoft=False,
            tidy=True,
            processing_status="tidying",
            status_label="",
        )

    return StopDecision(
        scenario="D",
        source="pending",
        text="",
        provisional=False,
        wait_for_microsoft=False,
        tidy=False,
        processing_status="transcription_pending",
        status_label="",
        keep_microsoft_running=True,
    )


@dataclass
class UpgradeRequest:
    microsoft_text: str
    duration: float
    expected_sections: int | None = None
    present_sections: int | None = None
    apple_text: str = ""
    user_edited: bool = False
    user_viewing: bool = False
    user_editing: bool = False
    deleted: bool = False
    current_revision: int = 0
    incoming_revision: int = 0
    current_source: str = "apple"


def evaluate_upgrade(request: UpgradeRequest) -> dict:
    if request.deleted:
        return {"apply": False, "reason": "deleted", "defer": False}
    if request.user_edited or request.current_source == "user":
        return {"apply": False, "reason": "user_edited", "defer": False}
    if request.incoming_revision and request.incoming_revision < request.current_revision:
        return {"apply": False, "reason": "stale_revision", "defer": False}
    verdict = validate_microsoft_result(
        request.microsoft_text,
        duration=request.duration,
        expected_sections=request.expected_sections,
        present_sections=request.present_sections,
        apple_text=request.apple_text,
    )
    if not verdict["ok"]:
        return {"apply": False, "reason": verdict["reason"], "defer": False}
    if request.user_editing or request.user_viewing:
        return {"apply": True, "reason": "deferred_visible", "defer": True, "text": verdict["text"]}
    return {"apply": True, "reason": "ok", "defer": False, "text": verdict["text"]}


@dataclass
class HybridMetrics:
    recording_duration: float = 0.0
    apple_completion_ms: int = 0
    microsoft_completion_ms: int = 0
    stop_to_first_transcript_ms: int = 0
    stop_to_final_transcript_ms: int = 0
    initial_provider: str = ""
    final_provider: str = ""
    apple_fallback: bool = False
    upgraded: bool = False
    outstanding_sections_at_stop: int = 0
    failed_uploads: int = 0
    retries: int = 0
    microsoft_billed_seconds: float = 0.0
    estimated_cost: float = 0.0
    tidy_duration_ms: int = 0
    rejected_upgrades: int = 0

    def as_dict(self) -> dict:
        cost = self.estimated_cost
        if cost <= 0 and self.microsoft_billed_seconds > 0:
            rate = hybrid_config()["cost_per_minute"]
            cost = (self.microsoft_billed_seconds / 60.0) * rate
        return {
            "recording_duration": self.recording_duration,
            "apple_completion_ms": self.apple_completion_ms,
            "microsoft_completion_ms": self.microsoft_completion_ms,
            "stop_to_first_transcript_ms": self.stop_to_first_transcript_ms,
            "stop_to_final_transcript_ms": self.stop_to_final_transcript_ms,
            "initial_provider": self.initial_provider,
            "final_provider": self.final_provider,
            "apple_fallback": self.apple_fallback,
            "upgraded": self.upgraded,
            "outstanding_sections_at_stop": self.outstanding_sections_at_stop,
            "failed_uploads": self.failed_uploads,
            "retries": self.retries,
            "microsoft_billed_seconds": self.microsoft_billed_seconds,
            "estimated_cost": round(cost, 6),
            "tidy_duration_ms": self.tidy_duration_ms,
            "rejected_upgrades": self.rejected_upgrades,
        }


@dataclass
class SimulatedSection:
    index: int
    text: str
    complete_at_ms: int
    start_seconds: float = 0.0
    end_seconds: float = 0.0
    words: list = field(default_factory=list)
    upload_ok: bool = True


class HybridSessionSimulator:
    """Deterministic stand-in for mocked providers and connectivity."""

    def __init__(
        self,
        *,
        duration: float,
        apple_text: str = "",
        apple_available: bool = True,
        apple_complete_at_ms: int = 0,
        microsoft_sections: list[SimulatedSection] | None = None,
        microsoft_full_text: str = "",
        microsoft_complete_at_ms: int = 400,
        online_at_stop: bool = True,
        online_during_recording: bool = True,
        reconnect_before_stop: bool = False,
        reconnect_after_stop_ms: int | None = None,
        microsoft_timeout: bool = False,
        tidy_ok: bool = True,
        backend_ok: bool = True,
    ):
        self.duration = duration
        self.apple_text = apple_text
        self.apple_available = apple_available
        self.apple_complete_at_ms = apple_complete_at_ms
        self.microsoft_sections = microsoft_sections or []
        self.microsoft_full_text = microsoft_full_text
        self.microsoft_complete_at_ms = microsoft_complete_at_ms
        self.online_at_stop = online_at_stop
        self.online_during_recording = online_during_recording
        self.reconnect_before_stop = reconnect_before_stop
        self.reconnect_after_stop_ms = reconnect_after_stop_ms
        self.microsoft_timeout = microsoft_timeout
        self.tidy_ok = tidy_ok
        self.backend_ok = backend_ok
        self.audio_retained = True
        self.deleted = False
        self.user_edited = False
        self.edited_text = ""
        self.viewing = False
        self.editing = False
        self.revision = 1
        self.metrics = HybridMetrics(recording_duration=duration)
        self.microsoft_cancelled = False
        self.displayed = ""
        self.source = ""
        self.provisional = False
        self.status = "recording"
        self.raw_microsoft = ""
        self.tidied = ""
        self.apple_saved = apple_text if apple_available else ""
        self.pending_visible_upgrade = ""

    def _microsoft_text_at(self, elapsed_ms: int, online: bool) -> tuple[str, bool, int, int]:
        expected = len(self.microsoft_sections) or 1
        if self.microsoft_timeout or not online or not self.backend_ok:
            return "", False, expected, 0
        if self.microsoft_sections:
            ready = [
                section
                for section in self.microsoft_sections
                if section.upload_ok and section.complete_at_ms <= elapsed_ms
            ]
            if len(ready) < expected:
                return "", False, expected, len(ready)
            stitched = stitch_sections(
                [
                    {
                        "index": section.index,
                        "text": section.text,
                        "start_seconds": section.start_seconds,
                        "end_seconds": section.end_seconds,
                        "words": section.words,
                    }
                    for section in ready
                ],
                expected_count=expected,
            )
            if not stitched["reliable"]:
                recovered = self.microsoft_full_text
                complete_at = max(section.complete_at_ms for section in self.microsoft_sections)
                recovered_ready = bool(recovered) and elapsed_ms >= complete_at
                return recovered, recovered_ready, expected, expected
            return stitched["text"], True, expected, expected
        if elapsed_ms >= self.microsoft_complete_at_ms and self.microsoft_full_text:
            return self.microsoft_full_text, True, 1, 1
        return "", False, 1, 0

    def _online_at(self, elapsed_ms: int) -> bool:
        if self.online_at_stop or self.reconnect_before_stop:
            return True
        if self.reconnect_after_stop_ms is not None and elapsed_ms >= self.reconnect_after_stop_ms:
            return True
        return False

    def _apple_text_at(self, elapsed_ms: int) -> str:
        if not self.apple_available:
            return ""
        if self.apple_complete_at_ms <= elapsed_ms:
            return self.apple_text
        return ""

    def _snapshot(self, elapsed_ms: int, online: bool) -> StopSnapshot:
        text, complete, expected, present = self._microsoft_text_at(elapsed_ms, online)
        return StopSnapshot(
            elapsed_ms=elapsed_ms,
            online=online,
            microsoft_text=text,
            microsoft_complete=complete,
            microsoft_sections_expected=expected,
            microsoft_sections_present=present,
            apple_text=self._apple_text_at(elapsed_ms),
            apple_available=self.apple_available,
            duration=self.duration,
        )

    def press_stop(self) -> StopDecision:
        threshold = hybrid_config()["microsoft_wait_threshold_ms"]
        online = self._online_at(0)
        snapshot = self._snapshot(0, online)
        decision = select_transcript_on_stop(snapshot)
        chosen_ms = 0

        if decision.scenario == "waiting":
            # Selection deadline, not a request timeout. Microsoft keeps running.
            chosen_ms = threshold
            if snapshot.microsoft_complete is False:
                ready_at = self.microsoft_complete_at_ms
                if self.microsoft_sections:
                    ready_at = max(section.complete_at_ms for section in self.microsoft_sections)
                if online and not self.microsoft_timeout and self.backend_ok and ready_at <= threshold:
                    chosen_ms = ready_at
            decision = select_transcript_on_stop(self._snapshot(chosen_ms, online))
            if decision.scenario == "waiting":
                decision = select_transcript_on_stop(self._snapshot(threshold, online))
                chosen_ms = threshold

        _, _, expected0, present0 = self._microsoft_text_at(0, online)
        self.metrics.outstanding_sections_at_stop = max(0, expected0 - present0)
        self.metrics.stop_to_first_transcript_ms = chosen_ms if decision.text else 0
        self.metrics.apple_completion_ms = self.apple_complete_at_ms
        self.metrics.apple_fallback = decision.source == "apple"
        self.metrics.initial_provider = decision.source if decision.source in {"apple", "microsoft"} else ""
        self.status = decision.processing_status
        self.provisional = decision.provisional
        self.source = decision.source
        self.displayed = decision.text
        if decision.source == "apple":
            self.apple_saved = decision.text
        if decision.source == "microsoft":
            self.raw_microsoft = decision.text
            self.metrics.microsoft_completion_ms = chosen_ms
            self._tidy_microsoft()
        return decision

    def _tidy_microsoft(self):
        if not self.raw_microsoft:
            return
        self.status = "tidying"
        if self.tidy_ok:
            self.tidied = self.raw_microsoft
            self.displayed = self.tidied if not self.user_edited else self.edited_text
            self.status = "complete"
            self.metrics.final_provider = "microsoft"
            self.metrics.tidy_duration_ms = 40
            self.metrics.stop_to_final_transcript_ms = max(
                self.metrics.stop_to_first_transcript_ms,
                self.microsoft_complete_at_ms + self.metrics.tidy_duration_ms,
            )
        else:
            self.tidied = ""
            self.displayed = self.raw_microsoft if not self.user_edited else self.edited_text
            self.status = "complete"
            self.metrics.final_provider = "microsoft"

    def edit(self, text: str):
        self.user_edited = True
        self.edited_text = text
        self.displayed = text
        self.source = "user"
        self.revision += 1
        self.provisional = False

    def delete(self):
        self.deleted = True
        self.microsoft_cancelled = True
        self.audio_retained = False
        self.displayed = ""

    def finish_microsoft(self, elapsed_ms: int) -> dict:
        if self.deleted:
            return {"applied": False, "reason": "deleted"}
        online = self._online_at(elapsed_ms) or self.online_at_stop or self.reconnect_before_stop
        if not online or not self.backend_ok or self.microsoft_timeout:
            self.status = "retry_pending" if not self.displayed else self.status
            self.metrics.failed_uploads += 1
            self.metrics.retries += 1
            return {"applied": False, "reason": "unavailable"}
        text, complete, expected, present = self._microsoft_text_at(elapsed_ms, True)
        self.metrics.microsoft_completion_ms = elapsed_ms
        self.metrics.microsoft_billed_seconds = self.duration
        if not complete:
            return {"applied": False, "reason": "incomplete"}
        upgrade = evaluate_upgrade(
            UpgradeRequest(
                microsoft_text=text,
                duration=self.duration,
                expected_sections=expected,
                present_sections=present,
                apple_text=self.apple_saved,
                user_edited=self.user_edited,
                user_viewing=self.viewing,
                user_editing=self.editing,
                deleted=self.deleted,
                current_revision=self.revision,
                incoming_revision=self.revision + 1,
                current_source=self.source,
            )
        )
        if not upgrade["apply"]:
            self.metrics.rejected_upgrades += 1
            if not self.displayed and self.apple_saved:
                self.displayed = self.apple_saved
                self.source = "apple"
            return {"applied": False, "reason": upgrade["reason"]}
        self.raw_microsoft = upgrade["text"]
        if upgrade.get("defer"):
            self.metrics.upgraded = True
            return {"applied": False, "reason": "deferred_visible", "pending_text": upgrade["text"]}
        if self.source == "apple":
            self.metrics.upgraded = True
            self.metrics.apple_fallback = True
        self._tidy_microsoft()
        self.provisional = False
        self.source = "microsoft"
        self.revision += 1
        return {"applied": True, "reason": "ok"}

    def leave_screen(self):
        self.viewing = False
        self.editing = False
        if self.raw_microsoft and not self.user_edited and self.source != "microsoft":
            self._tidy_microsoft()
            self.source = "microsoft"
            self.provisional = False
