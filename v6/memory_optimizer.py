"""
AIDelcom V7 — RAM & Token Consumption Optimizer.

Provides zero-dependency, thread-safe bounded LRU collections, prompt/context
compaction helpers, and on-demand runtime memory trimming (`gc.collect()` +
Linux `malloc_trim(0)`) so the 24/7 Railway bot stays well under free/hobby
RAM caps without losing active catalog or database state.
"""

from __future__ import annotations

from collections import OrderedDict
import ctypes
import gc
import json
import re
import threading
import time
from typing import Any, Dict, Iterable, MutableMapping, Optional, Tuple

from v6.self_healing import get_process_memory_mb

_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


class BoundedLRUDict(OrderedDict):
    """Drop-in dict subclass with bounded LRU eviction to prevent 24/7 RAM leaks."""

    def __init__(self, maxsize: int = 256, *args: Any, **kwargs: Any) -> None:
        self.maxsize = max(1, int(maxsize))
        super().__init__(*args, **kwargs)
        self._evict_overflow()

    def _evict_overflow(self) -> int:
        evicted = 0
        while len(self) > self.maxsize:
            self.popitem(last=False)
            evicted += 1
        return evicted

    def __getitem__(self, key: Any) -> Any:
        val = super().__getitem__(key)
        self.move_to_end(key)
        return val

    def get(self, key: Any, default: Any = None) -> Any:
        if key in self:
            self.move_to_end(key)
            return super().__getitem__(key)
        return default

    def __setitem__(self, key: Any, value: Any) -> None:
        if key in self:
            self.move_to_end(key)
        super().__setitem__(key, value)
        self._evict_overflow()

    def setdefault(self, key: Any, default: Any = None) -> Any:
        if key in self:
            self.move_to_end(key)
            return super().__getitem__(key)
        self[key] = default
        return default

    def update(self, *args: Any, **kwargs: Any) -> None:
        super().update(*args, **kwargs)
        self._evict_overflow()


class ThreadSafeTTLMap:
    """Bounded timestamp map with automatic TTL expiration and max-entry cap."""

    def __init__(self, maxsize: int = 2000, ttl_seconds: float = 3600.0) -> None:
        self.maxsize = max(16, int(maxsize))
        self.ttl_seconds = max(10.0, float(ttl_seconds))
        self._lock = threading.Lock()
        self._data: OrderedDict[Any, float] = OrderedDict()

    def get(self, key: Any, default: float = 0.0) -> float:
        now = time.time()
        with self._lock:
            ts = self._data.get(key)
            if ts is None:
                return default
            if now - ts > self.ttl_seconds:
                self._data.pop(key, None)
                return default
            return ts

    def __getitem__(self, key: Any) -> float:
        with self._lock:
            return self._data[key]

    def __setitem__(self, key: Any, value: float) -> None:
        with self._lock:
            if key in self._data:
                self._data.move_to_end(key)
            self._data[key] = float(value)
            if len(self._data) > self.maxsize:
                self._prune_unlocked(time.time())

    def pop(self, key: Any, default: Any = None) -> Any:
        with self._lock:
            return self._data.pop(key, default)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    def __contains__(self, key: Any) -> bool:
        with self._lock:
            return key in self._data

    def items(self) -> Iterable[Tuple[Any, float]]:
        with self._lock:
            return list(self._data.items())

    def prune(self, now: Optional[float] = None) -> int:
        with self._lock:
            return self._prune_unlocked(time.time() if now is None else now)

    def _prune_unlocked(self, now: float) -> int:
        removed = 0
        cutoff = now - self.ttl_seconds
        expired = [k for k, ts in self._data.items() if ts < cutoff]
        for k in expired:
            self._data.pop(k, None)
            removed += 1
        while len(self._data) > self.maxsize:
            self._data.popitem(last=False)
            removed += 1
        return removed


def compact_prompt_text(text: str, max_chars: int = 800) -> str:
    """Trim whitespace and bound prompt size to save tokens before any AI call."""
    s = str(text or "").replace("\x00", " ").strip()
    if not s:
        return ""
    s = _MULTI_SPACE_RE.sub(" ", s)
    s = _MULTI_NEWLINE_RE.sub("\n\n", s)
    cap = max(32, int(max_chars))
    if len(s) <= cap:
        return s
    return s[: cap - 1].rstrip() + "…"


def compact_json_payload(obj: Any, max_chars: int = 1200) -> str:
    """Serialize structured context as minified JSON strictly bounded for token economy."""
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)
    cap = max(64, int(max_chars))
    if len(raw) <= cap:
        return raw
    return raw[: cap - 1] + "…"


def estimate_compact_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, int(round(len(text) / 3.6)))


def prune_expired_monotonic(mapping: MutableMapping[Any, float], max_entries: int = 500) -> int:
    """Remove expired monotonic timestamps (e.g. cooldown maps) to keep RAM bounded."""
    now = time.monotonic()
    removed = 0
    for key in [k for k, until in list(mapping.items()) if until <= now]:
        mapping.pop(key, None)
        removed += 1
    if len(mapping) > max_entries:
        overflow = len(mapping) - max_entries
        for key in list(mapping.keys())[:overflow]:
            mapping.pop(key, None)
            removed += 1
    return removed


def try_malloc_trim() -> bool:
    """Hint glibc on Linux to return freed heap arenas back to the OS."""
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
        return True
    except Exception:
        return False


def get_ram_snapshot() -> Dict[str, Any]:
    """Return lightweight process RAM telemetry without heavy third-party deps."""
    rss_mb = get_process_memory_mb()
    counts = gc.get_count()
    return {
        "rss_mb": rss_mb,
        "gc_counts": list(counts),
        "target_budget_mb": 512.0,
        "healthy": rss_mb == 0.0 or rss_mb < 512.0,
    }


def optimize_runtime_memory(
    *,
    cooldown_map: Optional[MutableMapping[Any, float]] = None,
    ttl_maps: Optional[Iterable[ThreadSafeTTLMap]] = None,
) -> Dict[str, Any]:
    """Run safe memory compaction (expire stale entries + gc.collect + malloc_trim)."""
    before_mb = get_process_memory_mb()
    pruned = 0
    if cooldown_map is not None:
        pruned += prune_expired_monotonic(cooldown_map)
    if ttl_maps is not None:
        for tm in ttl_maps:
            pruned += tm.prune()
    collected = gc.collect()
    trimmed = try_malloc_trim()
    after_mb = get_process_memory_mb()
    return {
        "before_rss_mb": before_mb,
        "after_rss_mb": after_mb,
        "delta_mb": round(after_mb - before_mb, 2),
        "pruned_entries": pruned,
        "gc_collected": collected,
        "malloc_trimmed": trimmed,
    }
