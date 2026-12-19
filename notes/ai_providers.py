"""Server-owned AssemblyAI / OpenAI / OpenRouter configuration and token minting.

Permanent API keys never leave the server. Clients get model names and
short-lived AssemblyAI streaming tokens only.
"""

from __future__ import annotations

import base64
import json
import logging
import time
import urllib.error
import urllib.request

from django.conf import settings

log = logging.getLogger("ramble.ai_providers")

OPENROUTER_STT_URL = "https://openrouter.ai/api/v1/audio/transcriptions"
OPENROUTER_MAX_AUDIO_BYTES = 25 * 1024 * 1024
ASSEMBLY_API_BASE = "https://api.assemblyai.com"
ASSEMBLY_TOKEN_URL = "https://token.assemblyai.com/v1/token"
ASSEMBLY_STREAMING_WS = "wss://streaming.assemblyai.com/v3/ws"
ASSEMBLY_PROMPT = (
    "Single speaker. First-person British English voice note, recorded while walking and thinking aloud."
)
GPT_SYSTEM_PROMPT = """
You edit a transcript. Copy the speaker's words exactly. Do not rewrite, paraphrase, or polish into different wording.

You may only:
- Delete filler and hesitation words that add no useful information. Always remove um, uh, er, ah, ahh, and hmm. Also remove discourse fillers such as okay, ok, okay then, alright, all right, yeah, yep, and yeah, right, so, well, you know, I mean, like, basically, actually, literally, kind of, sort of, anyway, and similar when they are padding, sentence starters, or trailing noise. Keep a word only when it carries real meaning, for example answering whether something is okay, saying someone is right, or "I kind of like that".
- If the speaker abandons a phrase and immediately restarts that same phrase, delete the abandoned start and keep the restart. Leave two different attempts as they are.
- Add commas, full stops, question marks, capitals at sentence starts, and paragraph breaks so the result reads as complete, legible sentences. Join spoken fragments into full sentences with punctuation only — never by inventing words. Start a new paragraph only when the subject changes.

Keep the original spelling, contractions, names, and word order for every word that stays. Do not invent missing words, finish incomplete thoughts with new content, summarise, or soften. If the text is already clear and fully punctuated, return it unchanged.

Return only the edited transcript.
""".strip()


class AIProviderError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def assembly_configured() -> bool:
    return bool(getattr(settings, "ASSEMBLYAI_API_KEY", "").strip())


def openai_configured() -> bool:
    return bool(getattr(settings, "OPENAI_API_KEY", "").strip())


def openrouter_configured() -> bool:
    return bool(getattr(settings, "OPENROUTER_API_KEY", "").strip())


def batch_model() -> str:
    return getattr(settings, "ASSEMBLYAI_BATCH_MODEL", "universal-3-pro")


def streaming_model() -> str:
    return getattr(settings, "ASSEMBLYAI_STREAMING_MODEL", "universal-streaming-english")


def tidy_model() -> str:
    return getattr(settings, "OPENAI_TIDY_MODEL", "gpt-4o-mini")


def transcribe_model() -> str:
    return getattr(settings, "OPENAI_TRANSCRIBE_MODEL", "gpt-transcribe")


def openrouter_transcribe_model() -> str:
    return getattr(settings, "OPENROUTER_TRANSCRIBE_MODEL", "microsoft/mai-transcribe-2.5")


def openrouter_transcribe_label(model: str | None = None) -> str:
    custom = getattr(settings, "OPENROUTER_TRANSCRIBE_LABEL", "").strip()
    if custom and (model is None or model == openrouter_transcribe_model()):
        return custom
    value = (model or openrouter_transcribe_model()).strip()
    if value == "microsoft/mai-transcribe-2.5":
        return "MAI-Transcribe 2.5"
    if "/" in value:
        return value.split("/", 1)[1]
    return value or "OpenRouter"


def language_code() -> str:
    return getattr(settings, "ASSEMBLYAI_LANGUAGE_CODE", "en_uk")


def streaming_sample_rate() -> int:
    return int(getattr(settings, "ASSEMBLYAI_STREAMING_SAMPLE_RATE", 16000))


def stream_terminate_timeout_seconds() -> float:
    """Client-side max wait for AssemblyAI Termination after stop."""
    raw = getattr(settings, "ASSEMBLYAI_STREAM_TERMINATE_TIMEOUT_SECONDS", 5)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = 5.0
    return max(0.5, min(30.0, value))


def public_ai_config() -> dict:
    """Safe payload for authenticated clients — no API keys."""
    return {
        "assembly": {
            "configured": assembly_configured(),
            "batch_model": batch_model(),
            "streaming_model": streaming_model(),
            "language_code": language_code(),
            "streaming_websocket_url": ASSEMBLY_STREAMING_WS,
            "sample_rate": streaming_sample_rate(),
            "terminate_timeout_seconds": stream_terminate_timeout_seconds(),
            "prompt": ASSEMBLY_PROMPT,
        },
        "openai": {
            "configured": openai_configured(),
            "tidy_model": tidy_model(),
            "transcribe_model": transcribe_model(),
            "system_prompt": GPT_SYSTEM_PROMPT,
        },
        "openrouter": {
            "configured": openrouter_configured(),
            "transcribe_model": openrouter_transcribe_model(),
            "transcribe_label": openrouter_transcribe_label(),
        },
        "hybrid": hybrid_public_config(),
    }


def hybrid_public_config() -> dict:
    from notes.hybrid import hybrid_config

    config = hybrid_config()
    return {
        "enabled": config["enabled"],
        "microsoft_wait_threshold_ms": config["microsoft_wait_threshold_ms"],
        "chunk_seconds": config["chunk_seconds"],
        "min_chunk_seconds": config["min_chunk_seconds"],
        "overlap_seconds": config["overlap_seconds"],
    }


def audio_format_from_upload(filename: str, content_type: str) -> str:
    name = (filename or "").lower()
    ctype = (content_type or "").lower()
    for ext in ("m4a", "mp4", "aac", "wav", "mp3", "flac", "ogg", "webm"):
        if name.endswith("." + ext) or ext in ctype:
            return "m4a" if ext == "mp4" else ext
    return "m4a"


def transcribe_openrouter(audio_bytes: bytes, *, audio_format: str = "m4a") -> dict:
    """Transcribe audio with the server OpenRouter key. Audio is not stored."""
    api_key = getattr(settings, "OPENROUTER_API_KEY", "").strip()
    if not api_key:
        raise AIProviderError("MAI transcription is not configured.", status=503)
    if not audio_bytes:
        raise AIProviderError("Audio is required.", status=400)
    if len(audio_bytes) > OPENROUTER_MAX_AUDIO_BYTES:
        raise AIProviderError("Audio is too large to transcribe.", status=400)

    model = openrouter_transcribe_model()
    body = json.dumps(
        {
            "model": model,
            "input_audio": {
                "data": base64.b64encode(audio_bytes).decode("ascii"),
                "format": audio_format or "m4a",
            },
            "language": "en",
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        OPENROUTER_STT_URL,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": getattr(settings, "PUBLIC_BASE_URL", "https://yourramble.com"),
            "X-OpenRouter-Title": "Ramble",
        },
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        log.error("OpenRouter transcription failed: %s", detail[:400])
        raise AIProviderError(
            f"MAI transcription failed ({exc.code}).",
            status=502,
        ) from exc
    except urllib.error.URLError as exc:
        raise AIProviderError(
            "Could not reach the MAI transcription service.",
            status=503,
        ) from exc

    text = str(payload.get("text") or "").strip()
    latency_ms = max(0, int(round((time.monotonic() - started) * 1000)))
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    words = payload.get("words") if isinstance(payload.get("words"), list) else []
    if not words and isinstance(payload.get("segments"), list):
        words = payload.get("segments")
    return {
        "text": text,
        "model": model,
        "label": openrouter_transcribe_label(model),
        "latency_ms": latency_ms,
        "usage": usage,
        "words": words,
    }


def mint_streaming_token(
    *,
    expires_in_seconds: int | None = None,
    max_session_duration_seconds: int | None = None,
) -> dict:
    """Mint a short-lived AssemblyAI streaming token with the server API key."""
    api_key = getattr(settings, "ASSEMBLYAI_API_KEY", "").strip()
    if not api_key:
        raise AIProviderError("Transcription is not configured.", status=503)

    ttl = expires_in_seconds
    if ttl is None:
        ttl = int(getattr(settings, "ASSEMBLYAI_STREAM_TOKEN_TTL_SECONDS", 60))
    ttl = max(1, min(600, int(ttl)))

    max_session = max_session_duration_seconds
    if max_session is None:
        max_session = int(getattr(settings, "ASSEMBLYAI_STREAM_MAX_SESSION_SECONDS", 360))
    max_session = max(60, int(max_session))

    body = json.dumps(
        {
            "product": "streaming",
            "expires_in_seconds": ttl,
            "max_session_duration_seconds": max_session,
            "access": {
                "tts": {"enabled": False},
                "speech_to_speech": {"enabled": False},
                "llm_gateway": {"enabled": False},
            },
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        ASSEMBLY_TOKEN_URL,
        data=body,
        method="POST",
        headers={
            "Authorization": api_key,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        log.error("AssemblyAI token mint failed: %s", detail[:400])
        raise AIProviderError(
            f"Could not mint a streaming token ({exc.code}).",
            status=502,
        ) from exc
    except urllib.error.URLError as exc:
        raise AIProviderError(
            "Could not reach the transcription service.",
            status=503,
        ) from exc

    token = str(payload.get("token") or "").strip()
    if not token:
        raise AIProviderError("Invalid streaming token response.", status=502)

    expires = int(payload.get("expires_in_seconds") or ttl)
    return {
        "token": token,
        "expires_in_seconds": expires,
        "max_session_duration_seconds": max_session,
        "speech_model": streaming_model(),
        "websocket_url": ASSEMBLY_STREAMING_WS,
        "sample_rate": streaming_sample_rate(),
        "language_code": language_code(),
        "terminate_timeout_seconds": stream_terminate_timeout_seconds(),
    }
