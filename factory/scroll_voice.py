"""Capability-gated STT and TTS voice hooks for Scroll (hidden when unconfigured)."""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from http import HTTPStatus
from pathlib import Path
from typing import Any

from factory.redact import redact_text

VOICE_TIMEOUT_S = 30.0
MAX_TTS_CHARS = 4000


def stt_url() -> str:
    """Return configured CAULDRON_STT_URL, or empty string when disabled."""
    return os.environ.get("CAULDRON_STT_URL", "").strip()


def tts_url() -> str:
    """Return configured CAULDRON_TTS_URL, or empty string when disabled."""
    return os.environ.get("CAULDRON_TTS_URL", "").strip()


def voice_capabilities() -> dict[str, bool]:
    """Return live STT/TTS availability flags for /api/state capabilities."""
    return {"stt": bool(stt_url()), "tts": bool(tts_url())}


def _post_voice_upstream(
    url: str, payload: dict[str, Any], *, urlopen_fn: Any = urllib.request.urlopen
) -> tuple[bytes, str]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen_fn(req, timeout=VOICE_TIMEOUT_S) as resp:
        ctype = str(resp.headers.get("Content-Type") or "application/json").lower()
        return resp.read(), ctype


def post_stt(
    body: dict[str, Any],
    _nb_root: Path | None = None,
    _board_root: Path | None = None,
    *,
    urlopen_fn: Any = urllib.request.urlopen,
) -> tuple[dict[str, Any], HTTPStatus]:
    """Forward base64 audio to configured CAULDRON_STT_URL and return {'text': ...}."""
    url = stt_url()
    if not url:
        return {"error": "STT is not configured (set CAULDRON_STT_URL)"}, HTTPStatus.NOT_IMPLEMENTED
    audio_b64 = str(body.get("audio_b64") or "").strip()
    if not audio_b64:
        return {"error": "audio_b64 is required"}, HTTPStatus.BAD_REQUEST
    payload: dict[str, Any] = {
        "audio_b64": audio_b64,
        "mime": str(body.get("mime") or "audio/webm").strip(),
    }
    if lang := str(body.get("language") or "").strip():
        payload["language"] = lang
    try:
        raw, _ctype = _post_voice_upstream(url, payload, urlopen_fn=urlopen_fn)
        parsed = json.loads(raw.decode("utf-8"))
        text = str(parsed.get("text") or parsed.get("transcript") or "").strip() if isinstance(parsed, dict) else ""
        return {"text": text}, HTTPStatus.OK
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"error": f"STT request failed: {redact_text(str(exc))}"}, HTTPStatus.BAD_GATEWAY


def post_tts(
    body: dict[str, Any],
    _nb_root: Path | None = None,
    _board_root: Path | None = None,
    *,
    urlopen_fn: Any = urllib.request.urlopen,
) -> tuple[dict[str, Any], HTTPStatus]:
    """Forward text to configured CAULDRON_TTS_URL and return {'audio_b64': ..., 'mime': ...}."""
    url = tts_url()
    if not url:
        return {"error": "TTS is not configured (set CAULDRON_TTS_URL)"}, HTTPStatus.NOT_IMPLEMENTED
    text = str(body.get("text") or "").strip()[:MAX_TTS_CHARS]
    if not text:
        return {"error": "text is required"}, HTTPStatus.BAD_REQUEST
    payload: dict[str, Any] = {"text": text}
    if voice := str(body.get("voice") or "").strip():
        payload["voice"] = voice
    try:
        raw, ctype = _post_voice_upstream(url, payload, urlopen_fn=urlopen_fn)
    except (urllib.error.URLError, OSError) as exc:
        return {"error": f"TTS request failed: {redact_text(str(exc))}"}, HTTPStatus.BAD_GATEWAY
    if "application/json" in ctype:
        try:
            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict) and parsed.get("audio_b64"):
                return {
                    "audio_b64": str(parsed["audio_b64"]),
                    "mime": str(parsed.get("mime") or "audio/mpeg"),
                }, HTTPStatus.OK
        except ValueError:
            return {"error": "Invalid JSON from TTS service"}, HTTPStatus.BAD_GATEWAY
    mime = ctype.split(";", 1)[0].strip() if ctype.startswith("audio/") else "audio/mpeg"
    return {"audio_b64": base64.b64encode(raw).decode("ascii"), "mime": mime}, HTTPStatus.OK
