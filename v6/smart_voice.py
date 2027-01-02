"""
Smart Voice — Local faster-whisper and optional Groq Whisper (UZ / RU / EN).

Capabilities:
  - Cloud STT: Groq Whisper API, only when external routing is enabled,
    configured securely via `GROQ_API_KEY` environment variable (Railway Variables).
  - Automatic Fallback STT: Local `faster-whisper` (int8 CPU) whenever Groq API is rate-limited
    (HTTP 429), fails, times out, or `GROQ_API_KEY` is not configured — ONLY when server memory
    headroom is sufficient (checked against process RSS and Linux cgroup memory limits).
  - Automatic language detection for Uzbek, Russian, and English (`language` omitted / `None`).
  - Native Telegram OGG/OPUS support (plus .oga, .opus, .mp3, .wav, .m4a, .webm) using PyAV
    direct 16 kHz mono float32 decoding (compatible with all PyAV versions, no system ffmpeg needed).
  - Zero-token spoken hardware transcript normalization (models, quantities, PC budgets).
  - Strict automatic deletion of temporary audio files in `try ... finally`.
  - Idle model auto-unload with `gc.collect()` + Linux `malloc_trim(0)` to minimize Railway RAM.
  - Never allows transcribed voice text to execute admin dot-commands.
"""

from __future__ import annotations

import asyncio
import ctypes
import gc
import logging
import os
import re
import tempfile
import threading
import time
from typing import Any, Dict, Optional, Tuple

from v6.ai_switch import local_only

from v6.self_healing import get_process_memory_mb
from v6.smart_document import sanitize_document_text

logger = logging.getLogger("aidelcom-smart-voice")

MAX_VOICE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB

AUDIO_MIME_BY_EXT: Dict[str, str] = {
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".webm": "audio/webm",
    ".flac": "audio/flac",
}

WHISPER_HARDWARE_PROMPT = (
    "DELCOM, Intel Core i3 i5 i7 i9 12400F 13400F 14400F, AMD Ryzen 5 7, "
    "GeForce RTX 4060 5060, DDR4 DDR5, SSD NVMe, TP-Link Archer AX73 AX55 WR840N, "
    "Epson L15160 L3250, monitor, printer, router, gaming kompyuter, "
    "so'm, million, dona, narxi, qancha turadi, parametrlarini yubor."
)

# Spoken number words (UZ / RU / EN) before quantity/budget units
_SPOKEN_NUM_MAP: Dict[str, int] = {
    # Uzbek
    "bir": 1, "bitta": 1,
    "ikki": 2, "ikkita": 2,
    "uch": 3, "uchta": 3,
    "to'rt": 4, "tort": 4, "to‘rt": 4, "to'rtta": 4, "to‘rtta": 4, "tortta": 4,
    "besh": 5, "beshta": 5,
    "olti": 6, "oltita": 6,
    "yetti": 7, "yettita": 7,
    "sakkiz": 8, "sakkizta": 8,
    "to'qqiz": 9, "toqqiz": 9, "to‘qqiz": 9,
    "o'n": 10, "on": 10, "o‘n": 10,
    "o'n bir": 11, "o‘n bir": 11, "on bir": 11,
    "o'n ikki": 12, "o‘n ikki": 12, "on ikki": 12,
    "o'n besh": 15, "o‘n besh": 15, "on besh": 15,
    "yigirma": 20,
    # Russian
    "один": 1, "одна": 1, "одну": 1,
    "два": 2, "две": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
    "десять": 10,
    "двенадцать": 12,
    "пятнадцать": 15,
    "двадцать": 20,
    # English
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "twelve": 12, "fifteen": 15, "twenty": 20,
}

_SPOKEN_NUM_PAT = "|".join(
    re.escape(k) for k in sorted(_SPOKEN_NUM_MAP.keys(), key=len, reverse=True)
)
_SPOKEN_QTY_RE = re.compile(
    rf"\b({_SPOKEN_NUM_PAT})\s+(dona|ta|шт\.?|штук\w*|pcs|komplekt|комплект\w*|million|mln|миллион\w*)\b",
    re.I,
)
_SPOKEN_TA_SUFFIX_RE = re.compile(
    r"\b(bitta|ikkita|uchta|to['’`]?rtta|beshta|oltita|yettita|sakkizta)\b",
    re.I,
)

# Phonetic Whisper transcription normalizations for UZ/RU/EN IT hardware queries (0 AI tokens)
_VOICE_PHONETIC_RULES: Tuple[Tuple[re.Pattern[str], str], ...] = (
    # Intel Core series spoken in RU/UZ/EN: "ай 5 14400 ф", "i 5 14 400 f", "коре ай5"
    (re.compile(r"\b(?:core\s+|кор\s+|коре\s+)?(?:ай|ay|i)\s*([3579])\b", re.I), r"i\1"),
    (re.compile(r"\b(i[3579])\s*(\d{2})\s+(\d{3})\s*([fksuh]{0,2})\b", re.I), r"\1 \2\3\4"),
    (re.compile(r"\b(\d{4,5})\s*(?:ф|эф)\b", re.I), r"\1F"),
    (re.compile(r"\b(\d{4,5})\s*(?:к|кей)\b", re.I), r"\1K"),
    (re.compile(r"\b(\d{4,5})\s+([fk]|kf)\b", re.I), r"\1\2"),
    # TP-Link & Archer AX/WR models
    (re.compile(r"\b(?:тп|типи|ти\s*пи|tp)[\s\-]*(?:линк|link)\b", re.I), "TP-Link"),
    (re.compile(r"\b(?:а\s*икс|ах|экс|ax)\s*[-]?\s*(\d{2,4})\b", re.I), r"AX\1"),
    (re.compile(r"\b(?:арчер|arher|arhcer)\b", re.I), "Archer"),
    # Epson L-series printers: "эпсон эл 15 160", "epson l 15160"
    (re.compile(r"\b(?:эпсон|епсон|ипсон|эпсан|epson)\b", re.I), "Epson"),
    (re.compile(r"\b(?:эл|л|l)\s*[-]?\s*(\d{2})\s+(\d{3})\b", re.I), r"L\1\2"),
    (re.compile(r"\b(?:эл|л|l)\s*[-]?\s*(\d{4,5})\b", re.I), r"L\1"),
    # GPUs & AMD
    (re.compile(r"\b(?:эр\s*ти\s*икс|ртх|rtx)\s*[-]?\s*(\d{4})\b", re.I), r"RTX \1"),
    (re.compile(r"\b(?:гтх|gtx)\s*[-]?\s*(\d{4})\b", re.I), r"GTX \1"),
    (re.compile(r"\b(?:райзен|райзэн|rayzen)\b", re.I), "Ryzen"),
    # Budget / Uzbek currency & gaming PC phrasing
    (re.compile(r"\bмиллион\w*\b", re.I), "million"),
    (re.compile(r"\bсўмга\b", re.I), "so'mga"),
    (re.compile(r"\bсўм\b", re.I), "so'm"),
    (re.compile(r"\b(?:гейминг|игров\w*)\s+(?:компьютер\w*|комpyuter\w*|kompyuter\w*|пк)\b", re.I), "gaming kompyuter"),
    (re.compile(r"\bкомпьютер\b", re.I), "kompyuter"),
    (re.compile(r"\bпараметр\w*\b", re.I), "parametrlarini"),
    (re.compile(r"\bхарактеристик\w*\b", re.I), "xarakteristikasi"),
)


def normalize_voice_transcript(raw_text: str) -> str:
    """
    Sanitize and normalize Whisper voice transcript for AIDelcom Smart Search (0 AI tokens).
      - Removes prompt injections & leading admin dot-commands.
      - Converts spoken UZ/RU/EN numbers before units (e.g. 'besh dona' -> '5 dona', 'o'n ikki million' -> '12 million').
      - Normalizes phonetic IT hardware models ('ай 5 14400 ф' -> 'i5 14400F', 'тп линк ах 73' -> 'TP-Link AX73').
    """
    clean = sanitize_document_text(raw_text)
    if not clean:
        return ""
    s = " ".join(clean.splitlines()).strip()

    # Replace spoken numbers before units (quantity / million)
    def _repl_num_unit(m: re.Match[str]) -> str:
        word = m.group(1).lower().replace("’", "'").replace("‘", "'")
        unit = m.group(2)
        num = _SPOKEN_NUM_MAP.get(word)
        if num is None:
            return m.group(0)
        return f"{num} {unit}"

    s = _SPOKEN_QTY_RE.sub(_repl_num_unit, s)

    # Replace standalone Uzbek -ta numerals like "beshta" -> "5 ta"
    def _repl_ta(m: re.Match[str]) -> str:
        w = m.group(1).lower().replace("’", "'").replace("‘", "'")
        num = _SPOKEN_NUM_MAP.get(w)
        return f"{num} ta" if num is not None else m.group(0)

    s = _SPOKEN_TA_SUFFIX_RE.sub(_repl_ta, s)

    for pat, repl in _VOICE_PHONETIC_RULES:
        s = pat.sub(repl, s)

    s = re.sub(r"\s+", " ", s).strip()
    # Final security guarantee: voice text can NEVER start with "."
    s = s.lstrip(". ")
    return s


def get_container_memory_info_mb() -> Tuple[Optional[float], Optional[float]]:
    """
    Read Linux container cgroup memory (limit_mb, current_mb) when running inside Docker/Railway.
    Returns (None, None) if unlimited or unavailable.
    """
    # cgroup v2
    try:
        if os.path.exists("/sys/fs/cgroup/memory.max") and os.path.exists("/sys/fs/cgroup/memory.current"):
            with open("/sys/fs/cgroup/memory.max", "r", encoding="utf-8") as f:
                raw_max = f.read().strip()
            with open("/sys/fs/cgroup/memory.current", "r", encoding="utf-8") as f:
                raw_cur = f.read().strip()
            if raw_max.isdigit() and raw_cur.isdigit():
                lim = int(raw_max) / (1024.0 * 1024.0)
                cur = int(raw_cur) / (1024.0 * 1024.0)
                if 64.0 <= lim <= 1024.0 * 1024.0:
                    return round(lim, 1), round(cur, 1)
    except Exception:
        pass
    # cgroup v1 fallback
    try:
        p_lim = "/sys/fs/cgroup/memory/memory.limit_in_bytes"
        p_cur = "/sys/fs/cgroup/memory/memory.usage_in_bytes"
        if os.path.exists(p_lim) and os.path.exists(p_cur):
            with open(p_lim, "r", encoding="utf-8") as f:
                raw_max = f.read().strip()
            with open(p_cur, "r", encoding="utf-8") as f:
                raw_cur = f.read().strip()
            if raw_max.isdigit() and raw_cur.isdigit():
                lim = int(raw_max) / (1024.0 * 1024.0)
                cur = int(raw_cur) / (1024.0 * 1024.0)
                if 64.0 <= lim <= 1024.0 * 1024.0:
                    return round(lim, 1), round(cur, 1)
    except Exception:
        pass
    return None, None


def decode_audio_file_to_16k_f32(path: str) -> Any:
    """
    Decode OGG/OPUS (Telegram voice notes), MP3, WAV, M4A, WEBM into a 16 kHz mono float32
    NumPy array using PyAV directly — avoids faster-whisper's `metadata_errors` incompatibility
    with PyAV >= 17 and needs zero external ffmpeg binary.
    """
    import av  # type: ignore
    import numpy as np  # type: ignore

    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
    chunks = []
    with av.open(path, mode="r") as container:
        audio_stream = next((s for s in container.streams if s.type == "audio"), None)
        if audio_stream is None:
            return np.zeros(0, dtype=np.float32)
        for frame in container.decode(audio_stream):
            for rframe in resampler.resample(frame):
                chunks.append(rframe.to_ndarray().reshape(-1))
        for rframe in resampler.resample(None):
            chunks.append(rframe.to_ndarray().reshape(-1))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32) / 32768.0


def _try_malloc_trim() -> None:
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def _normalize_lang_code(raw: Any) -> str:
    val = str(raw or "").strip().lower()
    mapping = {
        "uzbek": "uz",
        "uz": "uz",
        "russian": "ru",
        "ru": "ru",
        "english": "en",
        "en": "en",
    }
    return mapping.get(val, val[:8])


class SmartVoiceEngine:
    def __init__(self, groq_api_key: Optional[str] = None, *, ai_switch=None) -> None:
        self.ai_switch = ai_switch
        self._explicit_groq_key = groq_api_key.strip() if groq_api_key is not None else None
        self.groq_model = (os.environ.get("GROQ_WHISPER_MODEL") or "whisper-large-v3-turbo").strip()
        self.groq_timeout_s = float(os.environ.get("GROQ_WHISPER_TIMEOUT_S", "20"))
        self.local_model_name = (os.environ.get("WHISPER_MODEL") or "tiny").strip()
        self.local_cache_dir = (
            os.environ.get("WHISPER_CACHE_DIR")
            or os.path.join(tempfile.gettempdir(), "aidelcom_whisper_cache")
        ).strip()
        self.max_ram_mb_for_local = int(os.environ.get("VOICE_MAX_RAM_MB", "650"))
        self.min_free_ram_mb_for_local = int(os.environ.get("VOICE_MIN_FREE_RAM_MB", "240"))
        self.idle_unload_seconds = int(os.environ.get("VOICE_IDLE_UNLOAD_S", "180"))

        self._local_model: Any = None
        self._local_lock = threading.Lock()
        self._last_used_ts: float = 0.0
        self._groq_cooldown_until: float = 0.0
        self._groq_last_error: str = ""
        self._has_faster_whisper = self._check_faster_whisper()
        self._temp_files_cleaned: int = 0
        self._stats: Dict[str, int] = {
            "total_requests": 0,
            "groq_success": 0,
            "groq_rate_limited": 0,
            "groq_errors": 0,
            "local_success": 0,
            "local_fallbacks": 0,
            "local_skipped_low_ram": 0,
            "failed": 0,
        }

    @property
    def groq_key(self) -> str:
        if local_only():
            return ""
        if self._explicit_groq_key is not None:
            return self._explicit_groq_key
        return (os.environ.get("GROQ_API_KEY") or "").strip()

    @groq_key.setter
    def groq_key(self, value: str) -> None:
        self._explicit_groq_key = str(value or "").strip()

    @staticmethod
    def _check_faster_whisper() -> bool:
        if os.environ.get("LOW_MEMORY_MODE", "0").strip() == "1":
            return False
        import importlib.util
        try:
            return importlib.util.find_spec("faster_whisper") is not None
        except Exception:
            return False

    def _has_local_ram_headroom(self) -> Tuple[bool, Dict[str, Optional[float]]]:
        rss_mb = get_process_memory_mb()
        lim_mb, cur_mb = get_container_memory_info_mb()
        free_mb = round(lim_mb - cur_mb, 1) if (lim_mb is not None and cur_mb is not None) else None

        if os.environ.get("LOW_MEMORY_MODE", "0").strip() == "1":
            return False, {
                "process_ram_mb": rss_mb,
                "container_limit_mb": lim_mb,
                "container_used_mb": cur_mb,
                "container_free_mb": free_mb,
            }

        # If local model is already loaded in RAM, allow reuse unless container is critically tight (<120 MB free)
        if self._local_model is not None:
            ok = (free_mb is None or free_mb >= 120.0) and rss_mb <= (self.max_ram_mb_for_local + 180)
        else:
            ok = rss_mb <= self.max_ram_mb_for_local and (free_mb is None or free_mb >= self.min_free_ram_mb_for_local)
        return ok, {
            "process_ram_mb": rss_mb,
            "container_limit_mb": lim_mb,
            "container_used_mb": cur_mb,
            "container_free_mb": free_mb,
        }

    def _local_ram_allows(self) -> bool:
        return self._has_local_ram_headroom()[0]

    def status(self) -> Dict[str, Any]:
        now = time.time()
        in_cooldown = now < self._groq_cooldown_until
        cooldown_rem = max(0, int(self._groq_cooldown_until - now)) if in_cooldown else 0
        ram_ok, ram_info = self._has_local_ram_headroom()

        backends = []
        groq_ready = self.groq_key and (not self.ai_switch or self.ai_switch.media_allowed("groq_voice"))
        if groq_ready:
            tag = f"groq/{self.groq_model} (primary)"
            if in_cooldown:
                tag += f" [cooldown {cooldown_rem}s]"
            backends.append(tag)
        if self._has_faster_whisper:
            backends.append(
                f"local/faster-whisper:{self.local_model_name} (fallback, int8"
                + (", ram_ok" if ram_ok else ", low_ram_paused")
                + ")"
            )

        return {
            "ready": bool(groq_ready or (self._has_faster_whisper and ram_ok)),
            "primary_backend": f"groq/{self.groq_model}" if groq_ready else (
                f"local/faster-whisper:{self.local_model_name}" if self._has_faster_whisper else "none"
            ),
            "fallback_backend": f"local/faster-whisper:{self.local_model_name}" if self._has_faster_whisper else "none",
            "backends": backends,
            "groq_configured": bool(self.groq_key),
            "groq_model": self.groq_model,
            "groq_in_cooldown": in_cooldown,
            "groq_cooldown_remaining_s": cooldown_rem,
            "groq_last_error": self._groq_last_error,
            "local_available": self._has_faster_whisper,
            "local_installed": self._has_faster_whisper,
            "local_loaded": self._local_model is not None,
            "local_model": self.local_model_name,
            "local_resources_ok": ram_ok,
            "process_ram_mb": ram_info["process_ram_mb"],
            "ram_guard_mb": self.max_ram_mb_for_local,
            "min_free_ram_mb": self.min_free_ram_mb_for_local,
            "container_memory_limit_mb": ram_info["container_limit_mb"],
            "container_memory_free_mb": ram_info["container_free_mb"],
            "temp_files_cleaned": self._temp_files_cleaned,
            "stats": dict(self._stats),
        }

    def maybe_unload_idle(self) -> None:
        """Free local Whisper memory when idle to keep Railway RAM footprint minimal."""
        with self._local_lock:
            if self._local_model is not None and (time.time() - self._last_used_ts) > self.idle_unload_seconds:
                self._local_model = None
                gc.collect()
                _try_malloc_trim()
                logger.info("Unloaded idle local faster-whisper model to reclaim RAM")

    def _transcribe_local_sync(self, audio_bytes: bytes, suffix: str = ".ogg") -> Optional[str]:
        self._last_local_meta: Dict[str, Any] = {"ok": False, "reason": "unknown", "language": ""}
        if not self._has_faster_whisper:
            self._last_local_meta = {"ok": False, "reason": "faster_whisper_not_installed", "language": ""}
            return None

        ram_ok, ram_info = self._has_local_ram_headroom()
        if not ram_ok:
            self._stats["local_skipped_low_ram"] += 1
            logger.warning(
                "Skipping local faster-whisper: insufficient RAM headroom (rss=%.1f MB, guard=%d MB, free=%s MB)",
                ram_info["process_ram_mb"] or 0.0,
                self.max_ram_mb_for_local,
                ram_info["container_free_mb"],
            )
            self._last_local_meta = {"ok": False, "reason": "insufficient_ram", "language": ""}
            return None

        tmp_path = ""
        try:
            with tempfile.NamedTemporaryFile(
                prefix="aidelcom_voice_",
                suffix=suffix if suffix.startswith(".") else f".{suffix}",
                delete=False,
            ) as tmp:
                tmp.write(audio_bytes)
                tmp.flush()
                tmp_path = tmp.name

            from faster_whisper import WhisperModel  # type: ignore

            # Use PyAV direct 16 kHz decoding for real faster-whisper models (avoids PyAV>=17 metadata_errors bug);
            # pass tmp_path directly if WhisperModel is a lightweight test fake.
            is_real_whisper = getattr(WhisperModel, "__module__", "").startswith("faster_whisper")
            audio_input: Any = tmp_path
            if is_real_whisper:
                pcm = decode_audio_file_to_16k_f32(tmp_path)
                if pcm is None or len(pcm) == 0:
                    self._last_local_meta = {"ok": False, "reason": "empty_audio", "language": ""}
                    return None
                audio_input = pcm

            with self._local_lock:
                if self._local_model is None:
                    os.makedirs(self.local_cache_dir, exist_ok=True)
                    self._local_model = WhisperModel(
                        self.local_model_name,
                        device="cpu",
                        compute_type="int8",
                        cpu_threads=2,
                        download_root=self.local_cache_dir,
                    )
                self._last_used_ts = time.time()

                # Auto-detect UZ/RU/EN (`language=None`), try VAD first, fallback without VAD for short clips
                segments, info = self._local_model.transcribe(
                    audio_input,
                    language=None,
                    beam_size=1,
                    vad_filter=True,
                    vad_parameters={"min_silence_duration_ms": 300},
                    condition_on_previous_text=False,
                    initial_prompt=WHISPER_HARDWARE_PROMPT,
                )
                text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
                lang = _normalize_lang_code(getattr(info, "language", ""))

                if not text:
                    segments2, info2 = self._local_model.transcribe(
                        audio_input,
                        language=None,
                        beam_size=1,
                        vad_filter=False,
                        condition_on_previous_text=False,
                        initial_prompt=WHISPER_HARDWARE_PROMPT,
                    )
                    text = " ".join(seg.text.strip() for seg in segments2 if seg.text.strip()).strip()
                    lang = _normalize_lang_code(getattr(info2, "language", "") or lang)

                self._last_used_ts = time.time()

            if not text:
                self._last_local_meta = {"ok": False, "reason": "empty_transcript", "language": lang}
                return None
            self._last_local_meta = {"ok": True, "reason": "ok", "language": lang}
            return text
        finally:
            if tmp_path:
                try:
                    if os.path.exists(tmp_path):
                        os.unlink(tmp_path)
                    self._temp_files_cleaned += 1
                except Exception as exc:
                    logger.warning("Failed deleting temporary voice file %s: %s", tmp_path, exc)

    async def _transcribe_groq_whisper(
        self,
        audio_bytes: bytes,
        filename: str = "voice.ogg",
    ) -> Dict[str, Any]:
        key = self.groq_key
        if not key:
            return {"ok": False, "reason": "missing_api_key", "text": "", "language": ""}

        now = time.time()
        if now < self._groq_cooldown_until:
            return {
                "ok": False,
                "reason": "rate_limited_cooldown",
                "retry_after_s": max(1, int(self._groq_cooldown_until - now)),
                "text": "",
                "language": "",
            }

        ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ".ogg"
        if ext == ".oga" or ext == ".opus":
            upload_name = filename.rsplit(".", 1)[0] + ".ogg"
            content_type = "audio/ogg"
        else:
            upload_name = filename if ext in AUDIO_MIME_BY_EXT else "voice.ogg"
            content_type = AUDIO_MIME_BY_EXT.get(ext, "audio/ogg")

        try:
            import aiohttp

            form = aiohttp.FormData()
            form.add_field("file", audio_bytes, filename=upload_name, content_type=content_type)
            form.add_field("model", self.groq_model)
            form.add_field("response_format", "verbose_json")
            form.add_field("temperature", "0")
            form.add_field("prompt", WHISPER_HARDWARE_PROMPT)
            # Deliberately omit `language` so Groq Whisper auto-detects UZ / RU / EN

            timeout = aiohttp.ClientTimeout(total=self.groq_timeout_s)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    "https://api.groq.com/openai/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {key}"},
                    data=form,
                ) as resp:
                    if resp.status == 429:
                        self._stats["groq_rate_limited"] += 1
                        retry_hdr = resp.headers.get("Retry-After", "")
                        try:
                            retry_s = max(15, min(600, int(float(retry_hdr))))
                        except Exception:
                            retry_s = 60
                        self._groq_cooldown_until = time.time() + retry_s
                        self._groq_last_error = f"HTTP 429 rate limit (cooldown {retry_s}s)"
                        logger.warning("Groq Whisper rate-limited (HTTP 429); cooling down %ds and falling back", retry_s)
                        return {"ok": False, "reason": "rate_limited", "status": 429, "text": "", "language": ""}

                    if resp.status != 200:
                        self._stats["groq_errors"] += 1
                        err_body = ""
                        try:
                            err_body = (await resp.text())[:160]
                        except Exception:
                            pass
                        self._groq_last_error = f"HTTP {resp.status}"
                        logger.warning("Groq Whisper returned HTTP %s: %s", resp.status, err_body)
                        return {"ok": False, "reason": f"http_{resp.status}", "status": resp.status, "text": "", "language": ""}

                    data = await resp.json()
                    raw_text = str(data.get("text") or "").strip()
                    lang = _normalize_lang_code(data.get("language") or "")
                    duration = float(data.get("duration") or 0.0)
                    if not raw_text:
                        return {"ok": False, "reason": "empty_transcript", "text": "", "language": lang}
                    self._groq_last_error = ""
                    return {
                        "ok": True,
                        "text": raw_text,
                        "language": lang,
                        "duration_s": round(duration, 2),
                        "reason": "ok",
                    }
        except Exception as exc:
            self._stats["groq_errors"] += 1
            self._groq_last_error = type(exc).__name__
            logger.warning("Groq Whisper error (%s): %s", type(exc).__name__, exc)
            return {"ok": False, "reason": "network_error", "text": "", "language": ""}

    async def transcribe_bytes(self, audio_bytes: bytes, filename: str = "voice.ogg") -> Dict[str, Any]:
        """
        Transcribe Telegram OGG/OPUS or audio bytes without blocking the asyncio loop:
          1. Optional: Groq Whisper API when external calls are permitted.
          2. Automatic Fallback: Local `faster-whisper` (int8 CPU) if Groq limit/error/missing key
             AND server memory headroom is sufficient.
          3. Always cleans up temporary audio files and normalizes spoken hardware terms (0 AI tokens).
        """
        t0 = time.perf_counter()
        self._stats["total_requests"] += 1

        if not audio_bytes or len(audio_bytes) > MAX_VOICE_SIZE_BYTES:
            self._stats["failed"] += 1
            return {
                "ok": False,
                "error": "Ovozli xabar hajmi noto'g'ri (bo'sh yoki 10 MB dan katta).",
                "text": "",
                "raw_text": "",
                "language": "",
                "backend": "none",
                "used_ai": False,
                "fallback_used": False,
            }

        suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ".ogg"
        if suffix not in AUDIO_MIME_BY_EXT:
            suffix = ".ogg"

        groq_attempted = False
        groq_reason = ""

        # 1) Optional: Groq Whisper (0 MB server RAM, highest UZ/RU/EN accuracy)
        if self.groq_key and (not self.ai_switch or self.ai_switch.media_allowed("groq_voice")):
            groq_attempted = True
            try:
                g_raw = await self._transcribe_groq_whisper(audio_bytes, filename=filename)
            except Exception:
                g_raw = None
            if isinstance(g_raw, str):
                g_res: Dict[str, Any] = {"ok": bool(g_raw.strip()), "text": g_raw.strip(), "language": "", "reason": "ok" if g_raw.strip() else "empty"}
            elif isinstance(g_raw, dict):
                g_res = g_raw
            else:
                g_res = {"ok": False, "text": "", "language": "", "reason": "groq_failed"}
            if g_res.get("ok") and g_res.get("text"):
                raw_txt = str(g_res["text"]).strip()
                clean = normalize_voice_transcript(raw_txt)
                if clean:
                    if self.ai_switch:
                        self.ai_switch.media_result("groq_voice", True)
                    self._stats["groq_success"] += 1
                    return {
                        "ok": True,
                        "text": clean,
                        "raw_text": raw_txt,
                        "language": g_res.get("language") or "",
                        "duration_s": g_res.get("duration_s", 0.0),
                        "backend": f"groq_{self.groq_model}",
                        "used_ai": True,
                        "fallback_used": False,
                        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    }
            groq_reason = str(g_res.get("reason") or "groq_failed")
            if self.ai_switch:
                self.ai_switch.media_result("groq_voice", False)

        # 2) Automatic Fallback: Local faster-whisper (0 API tokens, RAM-guarded, OGG/OPUS via PyAV)
        local_reason = ""
        if self._has_faster_whisper:
            try:
                if self.ai_switch:
                    l_raw = await asyncio.to_thread(self.ai_switch.run_local, "local_whisper",
                                                    self._transcribe_local_sync, audio_bytes, suffix)
                else:
                    l_raw = await asyncio.to_thread(self._transcribe_local_sync, audio_bytes, suffix)
                try:
                    asyncio.get_running_loop().call_later(
                        max(5, self.idle_unload_seconds) + 2,
                        self.maybe_unload_idle,
                    )
                except RuntimeError:
                    pass
                if isinstance(l_raw, dict):
                    l_res = l_raw
                elif isinstance(l_raw, str) and l_raw.strip():
                    meta = getattr(self, "_last_local_meta", {}) or {}
                    l_res = {"ok": True, "text": l_raw.strip(), "language": meta.get("language", ""), "reason": "ok"}
                else:
                    meta = getattr(self, "_last_local_meta", {}) or {}
                    l_res = {"ok": False, "text": "", "language": meta.get("language", ""), "reason": meta.get("reason", "local_empty")}

                if l_res.get("ok") and l_res.get("text"):
                    raw_txt = str(l_res["text"]).strip()
                    clean = normalize_voice_transcript(raw_txt)
                    if clean:
                        self._stats["local_success"] += 1
                        if groq_attempted:
                            self._stats["local_fallbacks"] += 1
                        return {
                            "ok": True,
                            "text": clean,
                            "raw_text": raw_txt,
                            "language": l_res.get("language") or "",
                            "backend": f"local_whisper_{self.local_model_name}",
                            "used_ai": False,
                            "fallback_used": groq_attempted,
                            "fallback_reason": groq_reason if groq_attempted else "no_groq_api_key",
                            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                        }
                local_reason = str(l_res.get("reason") or "local_empty")
            except Exception as exc:
                local_reason = type(exc).__name__
                logger.warning("Local faster-whisper transcription failed: %s", exc)
        else:
            local_reason = "faster_whisper_not_installed"

        self._stats["failed"] += 1
        if local_reason in ("empty_transcript", "empty_audio") or groq_reason == "empty_transcript":
            err_msg = (
                "Ovozli xabardagi nutqni aniqlab bo'lmadi. "
                "Iltimos, aniqroq gapirib qayta yuboring yoki matn shaklida yozing."
            )
        elif not self.groq_key and not self._has_faster_whisper:
            err_msg = (
                "Ovozli xabarni matnga o'girish moduli hali sozlanmagan "
                "(Railway Variables ichida GROQ_API_KEY yoki lokal faster-whisper kerak). "
                "Iltimos, so'rovingizni matn shaklida yuboring."
            )
        else:
            err_msg = (
                "Ovozli xabarni qayta ishlashda vaqtinchalik xatolik yuz berdi. "
                "Iltimos, bir ozdan so'ng qayta urinib ko'ring yoki matn shaklida yuboring."
            )

        return {
            "ok": False,
            "error": err_msg,
            "text": "",
            "raw_text": "",
            "language": "",
            "backend": "unavailable",
            "used_ai": False,
            "fallback_used": groq_attempted,
            "groq_reason": groq_reason,
            "local_reason": local_reason,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
