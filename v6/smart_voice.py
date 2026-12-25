"""
Smart Voice — Lightweight, Railway-RAM-Safe Voice-to-Text Engine (UZ / RU / Mixed).

Section 4 requirements:
  - Transcribes Telegram voice messages (.ogg/.oga/.mp3/.wav) in Uzbek, Russian, and mixed speech.
  - Extracts hardware configurations & calculates prices directly via Zero Token Engine.
  - Respects Railway's 1 GB RAM / CPU limits:
      * Checks current RSS memory before ever loading a local Whisper model.
      * Runs STT off the asyncio event loop (ThreadPoolExecutor) so main bot stays responsive.
      * Supports:
          1. Local `faster-whisper` (int8 tiny/base) when installed + RSS headroom available,
             with idle auto-unload so steady-state RAM stays ~100 MB.
          2. Zero-RAM Groq Free Tier `whisper-large-v3-turbo` when `GROQ_API_KEY` is configured
             (high accuracy for Uzbek + Russian + mixed tech terms, 0 MB container RAM).
      * Never allows transcribed text to execute admin dot-commands!
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import tempfile
import time
from typing import Any, Dict, Optional

from v6.self_healing import get_process_memory_mb
from v6.smart_document import sanitize_document_text

logger = logging.getLogger("aidelcom-smart-voice")


class SmartVoiceEngine:
    def __init__(self) -> None:
        self.groq_key = (os.environ.get("GROQ_API_KEY") or "").strip()
        self.local_model_name = (os.environ.get("WHISPER_MODEL") or "tiny").strip()
        self.max_ram_mb_for_local = int(os.environ.get("VOICE_MAX_RAM_MB", "550"))
        self.idle_unload_seconds = int(os.environ.get("VOICE_IDLE_UNLOAD_S", "180"))
        self._local_model: Any = None
        self._last_used_ts: float = 0.0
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
        if self._has_faster_whisper:
            backends.append(f"local_faster_whisper({self.local_model_name}, int8)")
        if self.groq_key:
            backends.append("groq_whisper_v3_turbo (free, 0MB RAM)")
        return {
            "ready": bool(backends),
            "backends": backends,
            "local_loaded": self._local_model is not None,
            "process_ram_mb": get_process_memory_mb(),
            "ram_guard_mb": self.max_ram_mb_for_local,
        }

    def maybe_unload_idle(self) -> None:
        """Free local Whisper memory when idle to keep Railway RAM footprint minimal."""
        if self._local_model is not None and (time.time() - self._last_used_ts) > self.idle_unload_seconds:
            self._local_model = None
            logger.info("Unloaded idle local Whisper model to reclaim RAM")

    def _transcribe_local_sync(self, audio_bytes: bytes, suffix: str = ".ogg") -> Optional[str]:
        if not self._has_faster_whisper:
            return None
        ram_now = get_process_memory_mb()
        if ram_now > self.max_ram_mb_for_local:
            logger.warning("Skipping local Whisper: RAM %.1f MB exceeds guard %d MB", ram_now, self.max_ram_mb_for_local)
            return None

        from faster_whisper import WhisperModel  # type: ignore

        if self._local_model is None:
            self._local_model = WhisperModel(
                self.local_model_name,
                device="cpu",
                compute_type="int8",
                cpu_threads=2,
            )
        self._last_used_ts = time.time()

        with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as tmp:
            tmp.write(audio_bytes)
            tmp.flush()
            segments, _info = self._local_model.transcribe(
                tmp.name,
                beam_size=1,
                vad_filter=True,
            )
            text = " ".join(seg.text.strip() for seg in segments if seg.text.strip())
            return text.strip() or None

    async def _transcribe_groq_whisper(self, audio_bytes: bytes, filename: str = "voice.ogg") -> Optional[str]:
        if not self.groq_key:
            return None
        try:
            import aiohttp

            form = aiohttp.FormData()
            form.add_field("file", audio_bytes, filename=filename, content_type="audio/ogg")
            form.add_field("model", "whisper-large-v3-turbo")
            form.add_field(
                "prompt",
                "Kompyuter, protsessor Intel Core i5 i7 Ryzen, videokarta RTX 5060, RAM DDR4 DDR5, SSD NVMe, monitor, printer, router, narxi so'm, DELCOM.",
            )
            timeout = aiohttp.ClientTimeout(total=15)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    "https://api.groq.com/openai/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {self.groq_key}"},
                    data=form,
                ) as resp:
                    if resp.status != 200:
                        logger.warning("Groq Whisper returned HTTP %s", resp.status)
                        return None
                    data = await resp.json()
                    return str(data.get("text") or "").strip() or None
        except Exception as exc:
            logger.warning("Groq Whisper error: %s", exc)
            return None

    async def transcribe_bytes(self, audio_bytes: bytes, filename: str = "voice.ogg") -> Dict[str, Any]:
        """
        Transcribe voice bytes cleanly without blocking the event loop.
        Prefers local faster-whisper if installed & within RAM guard, then Groq Whisper free tier.
        """
        if not audio_bytes or len(audio_bytes) > 10 * 1024 * 1024:
            return {"ok": False, "error": "Ovozli xabar hajmi noto'g'ri (max 10 MB).", "text": "", "backend": "none"}

        suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ".ogg"
        # 1) Local faster-whisper (0 API tokens, RAM-guarded)
        if self._has_faster_whisper:
            try:
                txt = await asyncio.to_thread(self._transcribe_local_sync, audio_bytes, suffix)
                if txt:
                    clean = sanitize_document_text(txt)
                    return {"ok": True, "text": clean, "backend": f"local_whisper_{self.local_model_name}", "used_ai": False}
            except Exception as exc:
                logger.warning("Local Whisper transcription failed: %s", exc)

        # 2) Groq Whisper free tier (zero RAM impact, strong UZ/RU multilingual)
        if self.groq_key:
            txt = await self._transcribe_groq_whisper(audio_bytes, filename=filename)
            if txt:
                clean = sanitize_document_text(txt)
                return {"ok": True, "text": clean, "backend": "groq_whisper_v3_turbo", "used_ai": True}

        return {
            "ok": False,
            "error": (
                "Ovozli xabarni matnga o'girish moduli hali sozlanmagan "
                "(lokal faster-whisper yoki bepul GROQ_API_KEY ulanganida avtomatik ishlaydi). "
                "Iltimos, so'rovingizni matn shaklida yuboring."
            ),
            "text": "",
            "backend": "unavailable",
            "used_ai": False,
        }
