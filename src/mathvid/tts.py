"""Text-to-speech for scene narration.

Providers:
  elevenlabs  production voice (needs ELEVENLABS_API_KEY)
  say         macOS built-in voice; free, offline, good enough for development
  none        silent videos
"""

import shutil
import subprocess
import time
from pathlib import Path

import httpx

from . import config

ELEVENLABS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class TTSError(RuntimeError):
    pass


def provider() -> str:
    p = config.TTS_PROVIDER
    if p != "auto":
        return p
    if config.ELEVENLABS_API_KEY:
        return "elevenlabs"
    if shutil.which("say"):
        return "say"
    return "none"


def synthesize(text: str, out_dir: Path) -> Path | None:
    """Write narration audio into out_dir and return its path (None for provider 'none')."""
    out_dir.mkdir(parents=True, exist_ok=True)
    p = provider()
    if p == "elevenlabs":
        return _elevenlabs(text, out_dir / "narration.mp3")
    if p == "say":
        return _say(text, out_dir / "narration.aiff")
    if p == "none":
        return None
    raise TTSError(f"unknown TTS provider {p!r}")


def _elevenlabs(text: str, out: Path, attempts: int = 4) -> Path:
    url = ELEVENLABS_URL.format(voice_id=config.ELEVENLABS_VOICE_ID)
    for attempt in range(attempts):
        try:
            resp = httpx.post(
                url,
                params={"output_format": "mp3_44100_128"},
                headers={"xi-api-key": config.ELEVENLABS_API_KEY},
                json={"text": text, "model_id": config.ELEVENLABS_MODEL},
                timeout=120,
            )
        except httpx.TransportError as e:
            if attempt == attempts - 1:
                raise TTSError(f"ElevenLabs unreachable: {e}") from e
        else:
            if resp.status_code == 200:
                if not resp.headers.get("content-type", "").startswith("audio/"):
                    raise TTSError(f"ElevenLabs returned {resp.headers.get('content-type')}, not audio")
                out.write_bytes(resp.content)
                return out
            if resp.status_code not in RETRYABLE_STATUS or attempt == attempts - 1:
                raise TTSError(f"ElevenLabs HTTP {resp.status_code}: {resp.text[:300]}")
        time.sleep(2 ** attempt)
    raise TTSError("unreachable")


def _say(text: str, out: Path) -> Path:
    proc = subprocess.run(
        ["say", "-v", config.SAY_VOICE, "-r", str(config.SAY_RATE), "-o", str(out), "--", text],
        capture_output=True, text=True, timeout=120,
    )
    if proc.returncode != 0 or not out.exists():
        raise TTSError(f"say failed: {proc.stderr.strip()}")
    return out
