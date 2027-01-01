"""Validated private supplier feeds. Never put wholesale costs into the repository."""
import base64
import gzip
import json
import logging
import math
import os
import re
from datetime import date, datetime
from functools import lru_cache

from catalog import Product, TASHKENT_TZ, parse_fortpro_csv

log = logging.getLogger(__name__)


def decode(encoded):
    return gzip.decompress(base64.b64decode(encoded, validate=True))


_DARIAN_ACCESSORY_RE = re.compile(
    r"\b(кронштейн|kronshteyn|bracket|mount|holder|стойка|подставка|кабель|cable|adapter|переходник|шнур|салфетк|чистящ)\b",
    re.I,
)
_DARIAN_ACCESSORY_PREFIX_RE = re.compile(
    r"^\s*(кронштейн|kronshteyn|bracket|mount|holder|стойка|подставка|кабель|cable|adapter|переходник|шнур|салфетк|чистящ)\b"
    r"|\b(для\s+монитор\w*|for\s+monitor\w*|monitor\s+(?:bracket|arm|holder|cable))\b",
    re.I,
)
_DARIAN_NON_MONITOR_RE = re.compile(
    r"\b(телевизор|smart\s*tv|\btv\b|ноутбук|laptop|notebook|macbook|моноблок|monoblock|all-in-one|"
    r"принтер|printer|мфу|сканер|scanner|картридж|cartridge|проектор|projector|"
    r"клавиатур\w*|keyboard|мышь|мышк\w*|mouse|наушник\w*|headset|гарнитур\w*|микрофон|microphone|"
    r"роутер|router|маршрутизатор|коммутатор|switch|модем|modem|"
    r"ибп|\bups\b|стабилизатор|корпус|\bcase\b|блок\s+питан\w*|\bpsu\b|"
    r"материн\w*|motherboard|процессор|видеокарт\w*|оперативн\w*|\bssd\b|\bhdd\b|\bnvme\b|"
    r"планшет|tablet|смартфон|smartphone|веб-?камер\w*|webcam|видеокамер\w*|холодильник|стиральн\w*|кондиционер)\b",
    re.I,
)
_DARIAN_NON_MONITOR_PREFIX_RE = re.compile(
    r"^\s*(телевизор|smart\s*tv|tv|ноутбук|laptop|notebook|macbook|моноблок|monoblock|all-in-one|"
    r"принтер|printer|мфу|сканер|scanner|картридж|cartridge|проектор|projector|"
    r"клавиатур\w*|keyboard|мышь|мышк\w*|mouse|наушник\w*|headset|гарнитур\w*|микрофон|microphone|"
    r"роутер|router|маршрутизатор|коммутатор|switch|модем|modem|"
    r"ибп|ups|стабилизатор|корпус|case|блок\s+питан\w*|psu|"
    r"материн\w*|motherboard|процессор|видеокарт\w*|оперативн\w*|ssd|hdd|nvme|"
    r"планшет|tablet|смартфон|smartphone|веб-?камер\w*|webcam|видеокамер\w*|холодильник|стиральн\w*|кондиционер)\b",
    re.I,
)
_DARIAN_MONITOR_HINT_RE = re.compile(r"\b(monitor|монитор)\b", re.I)
_DARIAN_DIAGONAL_RE = re.compile(r"(?:^|[\s(/\-])(1[89]|2[0-9]|3[0-9]|4[0-9])(?:\.\d)?\s*(?:[\"”″']|дюйм|inch)", re.I)
_DARIAN_PANEL_SPEC_RE = re.compile(
    r"\b(ips|va|tn|oled|qd-?oled|qled|mini-?led|led|lcd|tft|wled|\d{2,3}\s*hz|\d{2,3}\s*гц|"
    r"fhd|full\s*hd|qhd|wqhd|uhd|4k|2k|1920\s*[xх]\s*1080|2560\s*[xх]\s*1440|3840\s*[xх]\s*2160|"
    r"curved|frameless|ultrawide|vesa|displayport|hdmi|vga|pivot|odyssey|ultragear|proart|ultrasharp|thinkvision|viewfinity|optix)\b",
    re.I,
)


def _darian_reject_reason(name: str, brand: str = "", model: str = "") -> str:
    """Return empty string if record is a valid monitor, or a safe keyword reason if rejected."""
    name_s = str(name or "").strip()
    text = f"{name_s} {brand} {model}".strip()
    if not text:
        return "empty"
    m = _DARIAN_ACCESSORY_PREFIX_RE.search(name_s)
    if m:
        return f"acc_prefix:{m.group(0).strip().lower()[:24]}"
    m = _DARIAN_NON_MONITOR_PREFIX_RE.search(name_s)
    if m:
        return f"nonmon_prefix:{m.group(0).strip().lower()[:24]}"
    if re.search(r"\b(телевизор|smart\s*tv)\b", name_s, re.I) and not _DARIAN_MONITOR_HINT_RE.search(name_s):
        return "nonmon:tv"
    looks_like_monitor = bool(
        _DARIAN_MONITOR_HINT_RE.search(name_s)
        or _DARIAN_DIAGONAL_RE.search(name_s)
        or _DARIAN_PANEL_SPEC_RE.search(name_s)
    )
    if not looks_like_monitor:
        m = _DARIAN_ACCESSORY_RE.search(text)
        if m:
            return f"acc:{m.group(0).strip().lower()[:24]}"
        m = _DARIAN_NON_MONITOR_RE.search(text)
        if m:
            return f"nonmon:{m.group(0).strip().lower()[:24]}"
    return ""


def _is_darian_monitor_record(name: str, brand: str = "", model: str = "") -> bool:
    """Return True only when a Darian E153 row represents an actual monitor (never accessories or other goods)."""
    return not _darian_reject_reason(name, brand, model)


def load_darian(store, timestamp):
    payload = os.getenv("DARIAN_E153_GZ", "")
    if not payload:
        return
    try:
        data = json.loads(decode(payload))
        dt = date.fromisoformat(data["date"])
        confirmed = date.fromisoformat(data["confirmed"])
        today = datetime.now(TASHKENT_TZ).date()
        if not dt <= confirmed <= today:
            raise ValueError("dates")
        if (today - dt).days > store.stale_max_days:
            if store.by_source.get("darian"):
                store.set_source_products("darian", [], timestamp)
            return
        status = "Bor" if (today-confirmed).days <= 3 else "Aniqlashtiriladi"
        if (store.by_source.get("darian") and len(store.by_source["darian"]) == 74
                and store.by_source["darian"][0].date == dt.isoformat()
                and store.by_source["darian"][0].stock == status):
            return
        products, seen = [], set()
        skipped_reasons = []
        for row in data["items"]:
            if not isinstance(row, (list, tuple)) or len(row) < 5:
                raise ValueError("invalid monitor record")
            sku, name, brand, model, usd = row[:5]
            if not isinstance(sku, str) or not isinstance(name, str) or not isinstance(brand, str) or not isinstance(model, str):
                raise ValueError("invalid monitor record")
            reason = _darian_reject_reason(name, brand, model)
            if reason:
                skipped_reasons.append(reason)
                continue
            if (not sku.startswith("E153-") or sku in seen or not name.strip() or not model.strip()
                    or not isinstance(usd, (int, float)) or not math.isfinite(usd) or usd <= 0):
                raise ValueError("invalid monitor record")
            seen.add(sku)
            products.append(Product(sku, name, brand, model, "Monitor", float(usd), "USD",
                                    status,
                                    "Darian E153", "Opt", dt.isoformat(), ""))
        if len(products) != 74:
            tags = ",".join(skipped_reasons[:8])
            raise ValueError(f"incomplete monitor feed: loaded={len(products)} skipped={len(skipped_reasons)} tags=[{tags}]")
        store.set_source_products("darian", products, timestamp)
        log.info("Darian E153 loaded %d monitors (skipped_non_monitors=%d), price date %s, stock confirmation %s",
                 len(products), len(skipped_reasons), dt, confirmed)
    except (ValueError, KeyError, OSError, TypeError, EOFError) as exc:
        log.error("Darian feed rejected: %s (%s)", type(exc).__name__, str(exc)[:160])


@lru_cache(maxsize=1)
def fortpro_private():
    if not os.getenv("FORTPRO_DEC30_0_0"):
        return ()
    blobs = []
    for i in range(2):
        blob = decode("".join(os.environ[f"FORTPRO_DEC30_{i}_{j}"] for j in range(3)))
        if not parse_fortpro_csv(blob) or b'2026-12-30' not in blob[:220]:
            raise ValueError("incomplete FortPro feed")
        blobs.append(blob)
    return tuple(blobs)


def newest_fortpro(blobs):
    """Choose the newest valid file for each warehouse group. Prefer disk on ties."""
    try:
        private = fortpro_private()
    except (KeyError, ValueError, OSError, EOFError):
        log.error("Invalid FortPro private feed, retaining disk sources")
        private = ()
    best = {}
    today = datetime.now(TASHKENT_TZ).date()
    for blob in (*private, *blobs):
        header = blob[:400].decode("cp1251", errors="replace")
        if "Наименование" not in header or "Цена" not in header:
            continue
        group = "retail" if re.search("Витрина|Янгиюль", header, re.I) else "trade"
        match = re.search(r"\d{4}-\d{2}-\d{2}", header)
        try:
            when = date.fromisoformat(match[0]) if match else date.min
        except ValueError:
            continue
        if when <= today and (group not in best or when >= best[group][0]) and parse_fortpro_csv(blob):
            best[group] = (when, blob)
    return [b for _, b in best.values()]
