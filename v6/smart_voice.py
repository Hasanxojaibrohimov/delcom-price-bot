"""
Smart Voice — Lightweight, Railway-RAM-Safe Voice-to-Text Engine (UZ / RU / EN / Mixed).

Order of backends:
  1. Groq Free Tier `whisper-large-v3-turbo` (0 MB container RAM, strong multilingual):
     https://api.groq.com/openai/v1/audio/transcriptions
     Free-tier limits (official docs): 10 RPM, 100 RPD, 1.8K audio sec/hour, 7.2K audio sec/day,
     max 25 MB per file. Supported formats: flac, mp3, mp4, mpeg, mpga, m4a, ogg, wav, webm.
  2. Local `faster-whisper` fallback (optional dependency) ONLY when Groq is missing/fails,
     installed, and RSS is below `VOICE_MAX_RAM_MB`. Model is unloaded when idle.

Audio is kept in memory; local fallback uses a temporary file that is always deleted in `finally`.
Transcribed text is sanitized before it reaches Smart Search / PC Builder (no dot-commands).
"""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import threading
import time
from typing import Any, Dict, Optional

from v6.self_healing import get_process_memory_mb
from v6.smart_document import sanitize_document_text

logger = logging.getLogger("aidelcom-smart-voice")

GROQ_TRANSCRIBE_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_WHISPER_MODEL = "whisper-large-v3-turbo"
MAX_AUDIO_BYTES = 10 * 1024 * 1024  # keep uploads small and fast; Groq free tier allows 25 MB

# Short domain prompt only: helps model spell hardware models and understand UZ/RU/EN shop phrases.
WHISPER_DOMAIN_PROMPT = (
    "Kompyuter do'koni ovozli so'rovi. O'zbek, rus, ingliz tillari: mahsulot nomi, brend, model, "
    "miqdori va so'mdagi narx. Masalan: RTX 5060, i5 12400F, TP-Link Archer AX73, 10 dona, qancha turadi."
)

_MIME_BY_EXT = {
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".mpga": "audio/mpeg",
    ".mpeg": "audio/mpeg",
    ".mp4": "audio/mp4",
    ".m4a": "audio/mp4",
    ".wav": "audio/wav",
    ".webm": "audio/webm",
    ".flac": "audio/flac",
}


def _safe_suffix(filename: str) -> str:
    ext = os.path.splitext(str(filename or ""))[1].lower()
    return ext if ext in _MIME_BY_EXT else ".ogg"


class SmartVoiceEngine:
    def __init__(self) -> None:
        self.groq_key = (os.environ.get("GROQ_API_KEY") or "").strip()
        self.groq_model = (os.environ.get("GROQ_WHISPER_MODEL") or GROQ_WHISPER_MODEL).strip() or GROQ_WHISPER_MODEL
        self.language = (os.environ.get("VOICE_LANGUAGE") or "").strip().lower() or ""
        self.local_model_name = (os.environ.get("WHISPER_MODEL") or "tiny").strip()
        self.max_ram_mb_for_local = int(os.environ.get("VOICE_MAX_RAM_MB", "550"))
        self.idle_unload_seconds = int(os.environ.get("VOICE_IDLE_UNLOAD_S", "180"))
        self._local_model: Any = None
        self._last_used_ts: float = 0.0
        self._local_lock = threading.Lock()
        self._has_faster_whisper = self._check_faster_whisper()

    @staticmethod
    def _check_faster_whisper() -> bool:
        try:
            import faster_whisper  # type: ignore  # noqa: F401
            return True
        except ImportError:
            return False

    def status(self) -> Dict[str, Any]:
        backends = []
        if self.groq_key:
            backends.append(f"groq_{self.groq_model} (free, 0MB RAM)")
        if self._has_faster_whisper:
            backends.append(f"local_faster_whisper({self.local_model_name}, int8)")
        return {
            "ready": bool(backends),
            "backends": backends,
            "groq_configured": bool(self.groq_key),
            "groq_model": self.groq_model if self.groq_key else None,
            "local_installed": self._has_faster_whisper,
            "local_model": self.local_model_name,
            "local_loaded": self._local_model is not None,
            "process_ram_mb": get_process_memory_mb(),
            "ram_guard_mb": self.max_ram_mb_for_local,
        }

    def maybe_unload_idle(self) -> None:
        """Free local Whisper memory when idle to keep Railway RAM footprint minimal."""
        if self._local_model is not None and (time.time() - self._last_used_ts) > self.idle_unload_seconds:
            self._local_model = None
            logger.info("Unloaded idle local Whisper model to reclaim RAM")

    def _local_ram_allows(self) -> bool:
        ram_now = get_process_memory_mb()
        if ram_now > self.max_ram_mb_for_local:
            logger.warning("Skipping local Whisper: RAM %.1f MB exceeds guard %d MB", ram_now, self.max_ram_mb_for_local)
            return False
        return True

    def _transcribe_local_sync(self, audio_bytes: bytes, suffix: str = ".ogg") -> Optional[str]:
        if not self._has_faster_whisper or not self._local_ram_allows():
            return None

        from faster_whisper import WhisperModel  # type: ignore

        # One local transcription at a time keeps Railway RAM usage predictable.
        with self._local_lock:
            model = self._local_model
            if model is None:
                model = WhisperModel(
                    self.local_model_name,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=2,
                )
                self._local_model = model
            self._last_used_ts = time.time()

            fd, tmp_path = tempfile.mkstemp(prefix="aidelcom_voice_", suffix=suffix)
            try:
                with os.fdopen(fd, "wb") as tmp:
                    tmp.write(audio_bytes)
                kwargs: Dict[str, Any] = {
                    "beam_size": 1,
                    "vad_filter": True,
                    "condition_on_previous_text": False,
                    "initial_prompt": WHISPER_DOMAIN_PROMPT,
                }
                if self.language:
                    kwargs["language"] = self.language
                segments, _info = model.transcribe(tmp_path, **kwargs)
                text = " ".join(seg.text.strip() for seg in segments if seg.text.strip())
                return text.strip() or None
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    async def _transcribe_groq_whisper(self, audio_bytes: bytes, filename: str = "voice.ogg") -> Optional[str]:
        if not self.groq_key:
            return None
        try:
            import aiohttp

            suffix = _safe_suffix(filename)
            form = aiohttp.FormData()
            form.add_field(
                "file",
                audio_bytes,
                filename=f"voice{suffix}",
                content_type=_MIME_BY_EXT.get(suffix, "audio/ogg"),
            )
            form.add_field("model", self.groq_model)
            form.add_field("prompt", WHISPER_DOMAIN_PROMPT)
            form.add_field("temperature", "0")
            form.add_field("response_format", "json")
            if self.language:
                form.add_field("language", self.language)
            timeout = aiohttp.ClientTimeout(total=25)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    GROQ_TRANSCRIBE_URL,
                    headers={"Authorization": f"Bearer {self.groq_key}"},
                    data=form,
                ) as resp:
                    if resp.status != 200:
                        # Never log the key or response headers; status is enough for diagnostics.
                        logger.warning("Groq Whisper returned HTTP %s", resp.status)
                        return None
                    data = await resp.json()
                    return str(data.get("text") or "").strip() or None
        except Exception as exc:
            logger.warning("Groq Whisper error: %s", type(exc).__name__)
            return None

    async def transcribe_bytes(self, audio_bytes: bytes, filename: str = "voice.ogg") -> Dict[str, Any]:
        """
        Transcribe voice bytes cleanly without blocking the event loop.
        Groq `whisper-large-v3-turbo` first (free, 0 RAM); local faster-whisper is the RAM-guarded fallback.
        """
        if not audio_bytes or len(audio_bytes) > MAX_AUDIO_BYTES:
            return {
                "ok": False,
                "error": "Ovozli xabar hajmi noto'g'ri (max 10 MB).",
                "text": "",
                "backend": "none",
                "used_ai": False,
            }

        suffix = _safe_suffix(filename)

        # 1) Groq Whisper free tier (zero RAM, UZ/RU/EN multilingual)
        if self.groq_key:
            txt = await self._transcribe_groq_whisper(audio_bytes, filename=filename)
            if txt:
                clean = sanitize_document_text(txt)
                if clean:
                    return {
                        "ok": True,
                        "text": clean,
                        "backend": f"groq_{self.groq_model}",
                        "used_ai": True,
                    }

        # 2) Local faster-whisper fallback (0 API tokens, RAM-guarded, optional install)
        if self._has_faster_whisper:
            try:
                txt = await asyncio.to_thread(self._transcribe_local_sync, audio_bytes, suffix)
                if txt:
                    clean = sanitize_document_text(txt)
                    if clean:
                        return {
                            "ok": True,
                            "text": clean,
                            "backend": f"local_whisper_{self.local_model_name}",
                            "used_ai": False,
                        }
            except Exception as exc:
                logger.warning("Local Whisper transcription failed: %s", type(exc).__name__)

        return {
            "ok": False,
            "error": (
                "Ovozli xabarni matnga o'girish moduli hozircha ishlamadi "
                "(Groq kaliti yoki lokal faster-whisper mavjud emas). "
                "Iltimos, so'rovingizni matn shaklida yuboring."
            ),
            "text": "",
            "backend": "unavailable",
            "used_ai": False,
        }
