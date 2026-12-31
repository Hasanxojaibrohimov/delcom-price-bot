"""
Google Cloud Vision Web Detection & OCR Photo Analyzer for AIDelcom.

Uses the official Google Cloud Vision REST API (`images:annotate`) with:
  - WEB_DETECTION: bestGuessLabels, webEntities, pagesWithMatchingImages
  - DOCUMENT_TEXT_DETECTION: high-accuracy multilingual OCR (UZ/RU/EN, stylized holiday cards)
  - LABEL_DETECTION: visual scene classification

Safety & Cost Controls:
  - Strictly opt-in: requires `GOOGLE_CLOUD_VISION_API_KEY` (or `GOOGLE_VISION_API_KEY`).
  - Date-window schedule in Tashkent time (UTC+5): defaults to `2026-12-31,2027-01-01`
    (configurable via `GOOGLE_VISION_DATES`, or `"always"` / `"off"`).
  - Respects `V7_LOCAL_ONLY=1` unless explicitly opted in with `GOOGLE_VISION_ENABLED=1`.
  - In-memory SHA-256 LRU cache (500 images) so viral forwarded postcards cost only 1 lookup.
  - Daily quota safety cap (`GOOGLE_VISION_DAILY_LIMIT`, default 300/day, within 1,000/mo free tier).
"""

from __future__ import annotations

import base64
from collections import OrderedDict
from datetime import datetime
import hashlib
import io
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from catalog import (
    HOLIDAY_HARDWARE_GUARD_RE,
    PRICE_INTENT_RE,
    TASHKENT_TZ,
    _holiday_reply_for_key,
    match_holiday_greeting,
)
from v6.ai_switch import local_only
from v6.smart_document import extract_photo_signals_local, sanitize_document_text

logger = logging.getLogger("aidelcom-v6.google_vision")

GOOGLE_VISION_ENDPOINT = "https://vision.googleapis.com/v1/images:annotate"
DEFAULT_GOOGLE_VISION_DATES = "2026-12-31,2027-01-01"
DEFAULT_GOOGLE_VISION_DAILY_LIMIT = 300

_cache_lock = threading.Lock()
_result_cache: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_daily_usage: Dict[str, int] = {}
_cooldown_until: float = 0.0
_CACHE_MAX_ENTRIES = 500

# Visual entity / web-title patterns for holiday detection
_GV_JUMA_RE = re.compile(
    r"(\bjum['’`]?a\w*|\bжума\w*|пятниц\w*\s+мубарак|благословенн\w*\s+пятниц)",
    re.I,
)
_GV_EID_RE = re.compile(
    r"(\bhayit\w*|\bҳайит\w*|\bramazon\b|\bramadan\b|\bqurbon\b|\bkurban\b|\beid\b|\buraza\b|"
    r"рамазан|рамазон|қурбон|курбан\s+байрам|ураза\s+байрам|eid\s+al[-\s]?(?:fitr|adha)|eid\s+mubarak)",
    re.I,
)
_GV_NEW_YEAR_RE = re.compile(
    r"(new\s*year|yangi\s*yil|новый\s*год|новым\s*годом|новогодн\w*|наступающ\w*|"
    r"christmas|рождеств\w*|santa\s+claus|дед\s+мороз|снеговик|snowman|qor\s*bobo|"
    r"christmas\s+tree|новогодн\w*\s+[её]лк|[её]лка|2027\s*(?:yil|год|new\s*year)?)",
    re.I,
)
_GV_NAVROZ_RE = re.compile(r"(navro['’`]?z|navruz|nowruz|наврўз|навруз)", re.I)
_GV_MARCH8_RE = re.compile(
    r"(8\s*[-\s]?\s*mart\w*|8\s*[-\s]?\s*март\w*|international\s+women'?s\s+day|women'?s\s+day|международный\s+женский\s+день)",
    re.I,
)
_GV_GENERAL_HOLIDAY_RE = re.compile(
    r"(greeting\s+card|holiday\s+card|открытк\w*\s+(?:с\s+праздником|поздрав)|"
    r"с\s+праздником|bayram\w*\s*(?:bilan|muborak)|tabrik\w*|поздравлен\w*|happy\s+holidays)",
    re.I,
)
_GV_FIREWORKS_RE = re.compile(r"(firework|салют|фейерверк|sparkler|champagne|шампанск)", re.I)
_GV_CYR_RU_RE = re.compile(r"[а-яё]{3,}", re.I)
_GV_UZ_CYR_RE = re.compile(r"([ўқғҳ]|янги\s+йил|жума|ҳайит|байрам|муборак|табрик)", re.I)
_GV_PERSONAL_PHOTO_RE = re.compile(r"\b(selfie|portrait|face|person|people|crowd|smile|human)\b", re.I)


def get_google_vision_api_key() -> str:
    return (
        os.environ.get("GOOGLE_CLOUD_VISION_API_KEY")
        or os.environ.get("GOOGLE_VISION_API_KEY")
        or ""
    ).strip()


def is_google_vision_active_today(now_uzt: Optional[datetime] = None) -> bool:
    """Return True when today's Tashkent date (UTC+5) is inside GOOGLE_VISION_DATES."""
    raw = (os.environ.get("GOOGLE_VISION_DATES") or DEFAULT_GOOGLE_VISION_DATES).strip().lower()
    if raw in {"off", "0", "false", "none", ""}:
        return False
    if raw in {"always", "*", "all"}:
        return True
    dt = now_uzt or datetime.now(TASHKENT_TZ)
    today_str = dt.astimezone(TASHKENT_TZ).strftime("%Y-%m-%d")
    allowed = {tok.strip() for tok in re.split(r"[\s,;]+", raw) if tok.strip()}
    return today_str in allowed


def is_google_vision_enabled(now_uzt: Optional[datetime] = None) -> bool:
    """
    True only when:
      1. GOOGLE_CLOUD_VISION_API_KEY (or GOOGLE_VISION_API_KEY) is configured
      2. Today is within GOOGLE_VISION_DATES (default: 2026-12-31, 2027-01-01 UZT)
      3. Either V7_LOCAL_ONLY=0 OR explicit opt-in GOOGLE_VISION_ENABLED=1
    """
    if not get_google_vision_api_key():
        return False
    explicit = os.environ.get("GOOGLE_VISION_ENABLED", "").strip().lower()
    if explicit in {"0", "false", "off"}:
        return False
    if local_only() and explicit != "1":
        return False
    return is_google_vision_active_today(now_uzt=now_uzt)


def get_google_vision_status(now_uzt: Optional[datetime] = None) -> Dict[str, Any]:
    dt = now_uzt or datetime.now(TASHKENT_TZ)
    today_str = dt.astimezone(TASHKENT_TZ).strftime("%Y-%m-%d")
    limit = _daily_limit()
    with _cache_lock:
        used = int(_daily_usage.get(today_str, 0))
        cached = len(_result_cache)
    return {
        "enabled": is_google_vision_enabled(now_uzt=dt),
        "api_key_configured": bool(get_google_vision_api_key()),
        "active_today": is_google_vision_active_today(now_uzt=dt),
        "today_uzt": today_str,
        "dates": (os.environ.get("GOOGLE_VISION_DATES") or DEFAULT_GOOGLE_VISION_DATES).strip(),
        "daily_used": used,
        "daily_limit": limit,
        "cache_entries": cached,
    }


def _daily_limit() -> int:
    try:
        return max(1, min(1000, int(os.environ.get("GOOGLE_VISION_DAILY_LIMIT", str(DEFAULT_GOOGLE_VISION_DAILY_LIMIT)))))
    except Exception:
        return DEFAULT_GOOGLE_VISION_DAILY_LIMIT


def _parse_google_vision_response(body: Dict[str, Any]) -> Dict[str, Any]:
    responses = body.get("responses") or []
    first = responses[0] if isinstance(responses, list) and responses and isinstance(responses[0], dict) else {}

    full_text_obj = first.get("fullTextAnnotation") or {}
    full_text = sanitize_document_text(str(full_text_obj.get("text") or ""))

    web = first.get("webDetection") or {}
    best_guesses: List[str] = []
    for item in web.get("bestGuessLabels") or []:
        if isinstance(item, dict):
            lbl = sanitize_document_text(str(item.get("label") or ""))
            if lbl:
                best_guesses.append(lbl)

    web_entities: List[Dict[str, Any]] = []
    for ent in web.get("webEntities") or []:
        if isinstance(ent, dict):
            desc = sanitize_document_text(str(ent.get("description") or ""))
            score = float(ent.get("score") or 0.0)
            if desc and score >= 0.35:
                web_entities.append({"description": desc, "score": round(score, 3)})

    page_titles: List[str] = []
    for pg in (web.get("pagesWithMatchingImages") or [])[:8]:
        if isinstance(pg, dict):
            title = sanitize_document_text(re.sub(r"<[^>]+>", " ", str(pg.get("pageTitle") or "")))
            if title:
                page_titles.append(title)

    labels: List[Dict[str, Any]] = []
    for lb in (first.get("labelAnnotations") or [])[:12]:
        if isinstance(lb, dict):
            desc = sanitize_document_text(str(lb.get("description") or ""))
            score = float(lb.get("score") or 0.0)
            if desc and score >= 0.55:
                labels.append({"description": desc, "score": round(score, 3)})

    return {
        "full_text": full_text,
        "best_guess_labels": best_guesses[:5],
        "web_entities": web_entities[:12],
        "page_titles": page_titles[:6],
        "labels": labels[:10],
    }


def classify_google_vision_result(
    parsed: Dict[str, Any],
    *,
    caption: str = "",
) -> Dict[str, Any]:
    """
    Turn structured Google Cloud Vision WEB_DETECTION + OCR + LABEL_DETECTION output
    into an actionable AIDelcom decision:
      - kind="hardware": computer/electronics product identified -> pass signals to catalog matcher
      - kind="holiday": holiday postcard/greeting identified -> return warm localized reply
      - kind="unrecognized": personal selfie / unrelated image -> notify owner with Google guess
    """
    full_text = str(parsed.get("full_text") or "").strip()
    best_guesses = [str(x).strip() for x in (parsed.get("best_guess_labels") or []) if str(x).strip()]
    web_entities = parsed.get("web_entities") or []
    page_titles = [str(x).strip() for x in (parsed.get("page_titles") or []) if str(x).strip()]
    labels = parsed.get("labels") or []

    entity_texts = [str(e.get("description") or "").strip() for e in web_entities if isinstance(e, dict) and e.get("description")]
    label_texts = [str(lb.get("description") or "").strip() for lb in labels if isinstance(lb, dict) and lb.get("description")]

    best_guess = best_guesses[0] if best_guesses else (entity_texts[0] if entity_texts else (label_texts[0] if label_texts else ""))

    # Combine OCR lines + Google web guesses/titles/entities for hardware extraction
    combined_lines: List[str] = []
    if full_text:
        combined_lines.extend([ln for ln in full_text.splitlines() if ln.strip()])
    combined_lines.extend(best_guesses)
    combined_lines.extend(entity_texts[:6])
    combined_lines.extend(page_titles[:4])

    hw_sig = extract_photo_signals_local(combined_lines, caption=caption)
    has_hw_codes = bool(hw_sig["clean_codes"] or hw_sig["repaired_codes"] or hw_sig["is_station_midi"])
    has_hw_brand_cat = bool(hw_sig["brand"] and hw_sig["category"])

    # 1) Hardware product takes priority so product boxes/screenshots are NEVER mistaken for holidays
    if has_hw_codes or has_hw_brand_cat:
        return {
            "ok": True,
            "kind": "hardware",
            "signals": hw_sig,
            "best_guess": best_guess,
            "full_text": full_text,
            "web_entities": entity_texts[:8],
            "page_titles": page_titles[:4],
        }

    # If caption explicitly asks about hardware/price, never classify as holiday
    cap = str(caption or "").strip()
    if cap and (PRICE_INTENT_RE.search(cap) or HOLIDAY_HARDWARE_GUARD_RE.search(cap)):
        return {
            "ok": True,
            "kind": "unrecognized",
            "best_guess": best_guess,
            "full_text": full_text,
            "summary": best_guess or ", ".join(label_texts[:3]),
        }

    # 2) High-accuracy Google OCR text -> exact holiday & short/long wish matching
    if full_text:
        ocr_hol = match_holiday_greeting(full_text)
        if ocr_hol is not None:
            h_key, h_reply = ocr_hol
            return {
                "ok": True,
                "kind": "holiday",
                "holiday_key": h_key,
                "reply": h_reply,
                "best_guess": best_guess,
                "full_text": full_text,
                "match_source": "google_vision_ocr",
            }

    # 3) Google Web Detection (bestGuessLabels, pagesWithMatchingImages, webEntities, labels)
    web_blob = " | ".join(best_guesses + page_titles + entity_texts[:8]).strip()
    label_blob = " | ".join(label_texts).strip()
    all_visual_blob = f"{web_blob} | {label_blob}".strip()

    # Determine response language: Russian if Russian Cyrillic appears in OCR or Google page titles/guesses
    ru_evidence = f"{full_text} {' '.join(best_guesses)} {' '.join(page_titles)}"
    lang = "ru" if (_GV_CYR_RU_RE.search(ru_evidence) and not _GV_UZ_CYR_RE.search(ru_evidence)) else "uz"

    # Strict separation: Juma vs Hayit (Eid)
    if _GV_JUMA_RE.search(web_blob):
        return {
            "ok": True,
            "kind": "holiday",
            "holiday_key": "juma",
            "reply": _holiday_reply_for_key("juma", lang, is_long=False),
            "best_guess": best_guess,
            "full_text": full_text,
            "match_source": "google_web_detection",
        }
    if _GV_EID_RE.search(web_blob):
        return {
            "ok": True,
            "kind": "holiday",
            "holiday_key": "eid",
            "reply": _holiday_reply_for_key("eid", lang, is_long=False),
            "best_guess": best_guess,
            "full_text": full_text,
            "match_source": "google_web_detection",
        }
    if _GV_NEW_YEAR_RE.search(all_visual_blob):
        return {
            "ok": True,
            "kind": "holiday",
            "holiday_key": "new_year",
            "reply": _holiday_reply_for_key("new_year", lang, is_long=False),
            "best_guess": best_guess,
            "full_text": full_text,
            "match_source": "google_web_detection",
        }
    if _GV_FIREWORKS_RE.search(all_visual_blob) and not _GV_PERSONAL_PHOTO_RE.search(label_blob):
        return {
            "ok": True,
            "kind": "holiday",
            "holiday_key": "new_year",
            "reply": _holiday_reply_for_key("new_year", lang, is_long=False),
            "best_guess": best_guess,
            "full_text": full_text,
            "match_source": "google_web_detection",
        }
    if _GV_NAVROZ_RE.search(web_blob):
        return {
            "ok": True,
            "kind": "holiday",
            "holiday_key": "navroz",
            "reply": _holiday_reply_for_key("navroz", lang, is_long=False),
            "best_guess": best_guess,
            "full_text": full_text,
            "match_source": "google_web_detection",
        }
    if _GV_MARCH8_RE.search(web_blob):
        return {
            "ok": True,
            "kind": "holiday",
            "holiday_key": "march_8",
            "reply": _holiday_reply_for_key("march_8", lang, is_long=False),
            "best_guess": best_guess,
            "full_text": full_text,
            "match_source": "google_web_detection",
        }
    if _GV_GENERAL_HOLIDAY_RE.search(web_blob):
        return {
            "ok": True,
            "kind": "holiday",
            "holiday_key": "holiday_general",
            "reply": _holiday_reply_for_key("holiday_general", lang, is_long=False),
            "best_guess": best_guess,
            "full_text": full_text,
            "match_source": "google_web_detection",
        }

    # 4) Unrecognized / personal photo -> keep silent to customer & report Google summary to owner
    summary_parts = [p for p in [best_guess, ", ".join(label_texts[:3])] if p]
    summary = " / ".join(dict.fromkeys(summary_parts))[:180]
    return {
        "ok": True,
        "kind": "unrecognized",
        "best_guess": best_guess,
        "full_text": full_text,
        "summary": summary,
    }


def analyze_image_google_vision(
    raw_bytes: bytes,
    *,
    caption: str = "",
    timeout_s: float = 12.0,
    now_uzt: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    """
    Search an image via Google Cloud Vision API (WEB_DETECTION + DOCUMENT_TEXT_DETECTION + LABEL_DETECTION)
    and classify it as hardware, holiday greeting, or unrecognized personal photo.
    Returns None when disabled, outside date window, quota-capped, or on transient API error.
    """
    global _cooldown_until

    if not raw_bytes or not is_google_vision_enabled(now_uzt=now_uzt):
        return None

    now_ts = time.time()
    if now_ts < _cooldown_until:
        return None

    img_hash = hashlib.sha256(raw_bytes).hexdigest()
    cache_key = f"{img_hash}:{hashlib.sha256(caption.encode('utf-8')).hexdigest()[:12]}"
    with _cache_lock:
        cached = _result_cache.get(cache_key)
        if cached is not None:
            _result_cache.move_to_end(cache_key)
            return dict(cached, cached=True)

    dt = now_uzt or datetime.now(TASHKENT_TZ)
    today_str = dt.astimezone(TASHKENT_TZ).strftime("%Y-%m-%d")
    limit = _daily_limit()
    with _cache_lock:
        if _daily_usage.get(today_str, 0) >= limit:
            logger.warning("Google Vision daily safety cap reached (%d/%d)", _daily_usage.get(today_str, 0), limit)
            return None

    # Compress image cleanly to JPEG <= 1280px before base64 upload
    try:
        from PIL import Image, ImageOps  # type: ignore

        with Image.open(io.BytesIO(raw_bytes)) as src:
            if src.width * src.height > 24_000_000:
                return None
            img = ImageOps.exif_transpose(src)
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                rgba = img.convert("RGBA")
                bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                img = Image.alpha_composite(bg, rgba).convert("RGB")
            else:
                img = img.convert("RGB")
        img.thumbnail((1280, 1280))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        b64_content = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as exc:
        logger.warning("Google Vision image prep failed: %s", exc)
        return None

    api_key = get_google_vision_api_key()
    payload = {
        "requests": [
            {
                "image": {"content": b64_content},
                "features": [
                    {"type": "WEB_DETECTION", "maxResults": 10},
                    {"type": "DOCUMENT_TEXT_DETECTION"},
                    {"type": "LABEL_DETECTION", "maxResults": 10},
                ],
                "imageContext": {"languageHints": ["uz", "ru", "en"]},
            }
        ]
    }
    req = urllib.request.Request(
        f"{GOOGLE_VISION_ENDPOINT}?key={api_key}",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "AIDelcom-V7/1.0",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code in (429, 403):
            _cooldown_until = time.time() + 120.0
            logger.warning("Google Vision HTTP %s; cooling down 120s", exc.code)
        else:
            logger.warning("Google Vision HTTP %s error", exc.code)
        return None
    except Exception as exc:
        logger.warning("Google Vision request failed: %s", exc)
        return None

    parsed = _parse_google_vision_response(body)
    decision = classify_google_vision_result(parsed, caption=caption)
    decision["provider"] = "google_cloud_vision(web_detection)"
    decision["cached"] = False

    with _cache_lock:
        _daily_usage[today_str] = _daily_usage.get(today_str, 0) + 1
        _result_cache[cache_key] = dict(decision)
        while len(_result_cache) > _CACHE_MAX_ENTRIES:
            _result_cache.popitem(last=False)

    return decision
