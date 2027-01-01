"""
Smart Document — Safe Multi-Format Document & Image Extractor (0 AI Tokens First).

Section 5 requirements:
  - Supported formats: JPG, PNG, PDF, DOCX, XLS, XLSX, CSV, TXT
  - Programmatic library reading for Excel (openpyxl/xlrd), Word (python-docx), PDF (pypdf), CSV/TXT.
  - Local OCR (pytesseract + Pillow) for JPG/PNG images.
  - Strict security validation:
      * Allowlisted extensions & max size (10 MB)
      * Magic byte verification & zip-bomb guard for OOXML (.docx, .xlsx)
      * Prompt-injection & dot-command neutralization (document text is NEVER executed as commands!)
  - Feeds extracted hardware items directly into Smart Tender / Catalog pricing engine (prices ONLY in so'm).
"""

from __future__ import annotations

import base64
import csv
import io
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
import zipfile
from typing import Any, Dict, List, Optional, Tuple

from collections import OrderedDict
from datetime import datetime
import hashlib
import threading

from catalog import HOLIDAY_HARDWARE_GUARD_RE, PRICE_INTENT_RE, TASHKENT_TZ, match_holiday_sticker_or_media
from v6.ai_switch import local_only

logger = logging.getLogger("aidelcom-v6.smart_document")

ALLOWED_DOC_EXTENSIONS = {"jpg", "jpeg", "png", "pdf", "docx", "xls", "xlsx", "csv", "txt"}
MAX_DOC_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_ZIP_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB zip-bomb limit

GROQ_VISION_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_GROQ_VISION_MODEL = "qwen/qwen3.8-27b"
DEFAULT_PHOTO_VISION_DATES = "2026-12-31,2027-01-01"
_groq_vision_cooldown_until: float = 0.0
_photo_vision_api_key: str = ""
_groq_vision_lock = threading.Lock()
_groq_vision_cache: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_GROQ_VISION_CACHE_MAX = 300


def set_photo_vision_api_key(api_key: str) -> None:
    """Store Groq API key strictly for date-scoped photo vision when V7_LOCAL_ONLY pops env key."""
    global _photo_vision_api_key
    _photo_vision_api_key = str(api_key or "").strip()


def _get_groq_vision_api_key() -> str:
    return (os.environ.get("GROQ_API_KEY") or _photo_vision_api_key or "").strip()


def is_photo_vision_active_today(now_uzt: Optional[datetime] = None) -> bool:
    """True when today's Tashkent date (UTC+5) is inside PHOTO_VISION_DATES (default: Dec 31 - Jan 1)."""
    raw = (os.environ.get("PHOTO_VISION_DATES") or DEFAULT_PHOTO_VISION_DATES).strip().lower()
    if raw in {"off", "0", "false", "none", ""}:
        return False
    if raw in {"always", "*", "all"}:
        return True
    dt = now_uzt or datetime.now(TASHKENT_TZ)
    today_str = dt.astimezone(TASHKENT_TZ).strftime("%Y-%m-%d")
    allowed = {tok.strip() for tok in re.split(r"[\s,;]+", raw) if tok.strip()}
    return today_str in allowed


def is_photo_vision_override_active(now_uzt: Optional[datetime] = None) -> bool:
    """Explicit opt-in gate for photo-only Groq Vision on configured holiday dates under V7_LOCAL_ONLY=1."""
    if os.environ.get("PHOTO_VISION_FALLBACK", "0").strip() != "1":
        return False
    if not _get_groq_vision_api_key():
        return False
    return is_photo_vision_active_today(now_uzt=now_uzt)


def get_photo_vision_status(now_uzt: Optional[datetime] = None) -> Dict[str, Any]:
    dt = now_uzt or datetime.now(TASHKENT_TZ)
    with _groq_vision_lock:
        cached = len(_groq_vision_cache)
    return {
        "override_enabled": is_photo_vision_override_active(now_uzt=dt),
        "api_key_configured": bool(_get_groq_vision_api_key()),
        "active_today": is_photo_vision_active_today(now_uzt=dt),
        "dates": (os.environ.get("PHOTO_VISION_DATES") or DEFAULT_PHOTO_VISION_DATES).strip(),
        "model": (os.environ.get("GROQ_VISION_MODEL") or DEFAULT_GROQ_VISION_MODEL).strip(),
        "cache_entries": cached,
    }

# Neutralize prompt injection & bot admin command attempts inside uploaded documents!
INJECTION_PATTERNS = [
    re.compile(r"(ignore\s+previous\s+instructions|system\s*prompt|you\s+are\s+now|disregard\s+all|jailbreak)", re.I),
    re.compile(r"^\s*\.(bot|rate|margin|profit|sync|admin|ustama|kurs|valyuta)\b.*$", re.I | re.M),
]


def sanitize_document_text(raw_text: str) -> str:
    """Strip prompt-injection attempts and dot-commands so doc text is pure data, never instructions."""
    text = str(raw_text or "").replace("\x00", " ")
    for pat in INJECTION_PATTERNS:
        text = pat.sub("[filtered]", text)
    # Remove any leading dots on lines so nothing looks like an admin dot-command
    lines = []
    for ln in text.splitlines():
        s = ln.strip()
        if not s:
            continue
        if s.startswith("."):
            s = s.lstrip(". ")
        if s:
            lines.append(s)
    return "\n".join(lines)


def validate_document_security(filename: str, raw_bytes: bytes) -> Tuple[bool, str, str]:
    """
    Verify extension, size, magic bytes, and zip-bomb safety.
    Returns: (is_safe, ext, error_message)
    """
    if not raw_bytes:
        return False, "", "Fayl bo'sh."
    if len(raw_bytes) > MAX_DOC_SIZE_BYTES:
        return False, "", "Fayl hajmi 10 MB dan oshmasligi kerak."

    ext = filename.rsplit(".", 1)[-1].lower().strip() if "." in filename else ""
    if ext not in ALLOWED_DOC_EXTENSIONS:
        return False, ext, f"Qo'llab-quvvatlanmaydigan format: .{ext}. Ruxsat etilgan: JPG, PNG, PDF, DOCX, XLS, XLSX, CSV, TXT."

    head = raw_bytes[:8]
    if ext in ("jpg", "jpeg") and not head.startswith(b"\xff\xd8\xff"):
        return False, ext, "JPG fayl sarlavhasi noto'g'ri."
    if ext == "png" and not head.startswith(b"\x89PNG\r\n\x1a\n"):
        return False, ext, "PNG fayl sarlavhasi noto'g'ri."
    if ext == "pdf" and not head.startswith(b"%PDF"):
        return False, ext, "PDF fayl sarlavhasi noto'g'ri."
    if ext in ("docx", "xlsx"):
        if not head.startswith(b"PK\x03\x04"):
            return False, ext, f"{ext.upper()} arxivi noto'g'ri."
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                total_uncomp = sum(info.file_size for info in zf.infolist())
                if total_uncomp > MAX_ZIP_UNCOMPRESSED_BYTES:
                    return False, ext, "Fayl xavfsizlik tekshiruvidan o'tmadi (haddan tashqari katta arxiv)."
        except Exception:
            return False, ext, f"{ext.upper()} fayli shikastlangan."
    if ext == "xls" and not (head.startswith(b"\xd0\xcf\x11\xe0") or b"<html" in raw_bytes[:200].lower()):
        return False, ext, "XLS fayl sarlavhasi noto'g'ri."

    return True, ext, ""


def extract_text_local(filename: str, raw_bytes: bytes) -> Dict[str, Any]:
    """
    Extract structured text lines from JPG/PNG/PDF/DOCX/XLS/XLSX/CSV/TXT using local libraries (0 AI tokens).
    """
    ok, ext, err = validate_document_security(filename, raw_bytes)
    if not ok:
        return {"ok": False, "error": err, "ext": ext, "method": "rejected", "text": "", "lines": []}

    extracted = ""
    method = "local"

    try:
        if ext in ("txt", "csv"):
            for enc in ("utf-8-sig", "cp1251", "latin-1"):
                try:
                    decoded = raw_bytes.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            else:
                decoded = raw_bytes.decode("utf-8", errors="replace")
            if ext == "csv":
                delim = ";" if decoded.count(";") > decoded.count(",") else ","
                rows = [" ".join(c.strip() for c in r if c.strip()) for r in csv.reader(io.StringIO(decoded), delimiter=delim)]
                extracted = "\n".join(r for r in rows if r)
                method = "local_csv"
            else:
                extracted = decoded
                method = "local_txt"

        elif ext == "xlsx":
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
            lines: List[str] = []
            for ws in wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    cells = [str(v).strip() for v in row if v is not None and str(v).strip()]
                    if cells:
                        lines.append(" | ".join(cells))
            wb.close()
            extracted = "\n".join(lines)
            method = "local_openpyxl"

        elif ext == "xls":
            import xlrd  # type: ignore

            wb = xlrd.open_workbook(file_contents=raw_bytes)
            lines = []
            for sh in wb.sheets():
                for r in range(sh.nrows):
                    cells = [str(sh.cell_value(r, c)).strip() for c in range(sh.ncols) if str(sh.cell_value(r, c)).strip()]
                    if cells:
                        lines.append(" | ".join(cells))
            extracted = "\n".join(lines)
            method = "local_xlrd"

        elif ext == "docx":
            from docx import Document  # type: ignore

            doc = Document(io.BytesIO(raw_bytes))
            lines = []
            for p in doc.paragraphs:
                if p.text.strip():
                    lines.append(p.text.strip())
            for tbl in doc.tables:
                for row in tbl.rows:
                    cells = [c.text.strip().replace("\n", " ") for c in row.cells if c.text.strip()]
                    if cells:
                        lines.append(" | ".join(cells))
            extracted = "\n".join(lines)
            method = "local_python_docx"

        elif ext == "pdf":
            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(io.BytesIO(raw_bytes))
            parts = []
            for page in reader.pages[:40]:
                txt = page.extract_text() or ""
                if txt.strip():
                    parts.append(txt.strip())
            extracted = "\n".join(parts)
            method = "local_pypdf"

        elif ext in ("jpg", "jpeg", "png"):
            from PIL import Image, ImageOps  # type: ignore
            import pytesseract  # type: ignore

            with Image.open(io.BytesIO(raw_bytes)) as src:
                if src.width * src.height > 16000000:
                    raise ValueError("Rasm juda katta")
                img = ImageOps.exif_transpose(src).convert("L")
            img.thumbnail((2200, 2200))
            scale = min(3, 2000 / max(img.size))
            if scale > 1:
                img = img.resize(tuple(max(1, round(d * scale)) for d in img.size), Image.Resampling.LANCZOS)
            img = ImageOps.autocontrast(img)
            # Try rus+eng first (covers Uzbek Latin + Russian Cyrillic hardware specs cleanly)
            try:
                extracted = pytesseract.image_to_string(img, lang="rus+eng", config="--psm 11", timeout=12)
                method = "local_tesseract_ocr(eng+rus)"
            except Exception:
                extracted = pytesseract.image_to_string(img, lang="eng", config="--psm 11", timeout=12)
                method = "local_tesseract_ocr(eng)"

    except Exception as exc:
        return {
            "ok": False,
            "error": f"Faylni o'qishda xatolik ({ext}): {exc}",
            "ext": ext,
            "method": method,
            "text": "",
            "lines": [],
        }

    safe_text = sanitize_document_text(extracted)
    safe_lines = [ln for ln in safe_text.splitlines() if len(ln) >= 3]
    return {
        "ok": True,
        "ext": ext,
        "method": method,
        "text": safe_text,
        "lines": safe_lines,
        "used_ai": False,
    }


def extract_holiday_ocr_text(raw_bytes: bytes, filename: str = "photo.jpg", *, is_sticker: bool = False) -> str:
    """
    Lightweight local OCR helper for greeting card photos (JPG/PNG) and static Telegram
    stickers (WEBP). Handles transparent WEBP backgrounds and inverted dark-background
    holiday cards (e.g. gold/white text on dark blue/red New Year backgrounds) with 0 AI tokens.
    """
    if not raw_bytes or len(raw_bytes) > MAX_DOC_SIZE_BYTES:
        return ""
    try:
        from PIL import Image, ImageOps, ImageStat  # type: ignore
        import pytesseract  # type: ignore

        with Image.open(io.BytesIO(raw_bytes)) as src:
            if src.width * src.height > 16_000_000:
                return ""
            img = ImageOps.exif_transpose(src)
            # Composite transparent stickers (RGBA/LA/P) onto a clean white background
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                rgba = img.convert("RGBA")
                bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                img = Image.alpha_composite(bg, rgba).convert("RGB")
            gray = img.convert("L")

        gray.thumbnail((1800, 1800))
        if max(gray.size) < 900:
            scale = min(2.5, 1200 / max(1, max(gray.size)))
            gray = gray.resize(
                tuple(max(1, round(d * scale)) for d in gray.size),
                Image.Resampling.LANCZOS,
            )

        norm = ImageOps.autocontrast(gray)

        def _ocr_pass(im: Any, psm: int) -> str:
            try:
                return pytesseract.image_to_string(im, lang="rus+eng", config=f"--psm {psm}", timeout=10) or ""
            except Exception:
                try:
                    return pytesseract.image_to_string(im, lang="eng", config=f"--psm {psm}", timeout=10) or ""
                except Exception:
                    return ""

        mean_luma = float(ImageStat.Stat(gray).mean[0]) if gray.size[0] and gray.size[1] else 128.0
        # Dark holiday cards often have light/gold text on dark blue/red backgrounds -> invert first
        candidates = [ImageOps.autocontrast(ImageOps.invert(gray)), norm] if mean_luma < 120 else [norm, ImageOps.autocontrast(ImageOps.invert(gray))]

        best_text = ""
        for idx, cand in enumerate(candidates):
            # Sticker lettering often sits in separate banners around an illustration.
            # Read sparse text first and keep the usual block mode for the fallback.
            psm = 11 if is_sticker and idx == 0 else 6
            txt = sanitize_document_text(_ocr_pass(cand, psm))
            if is_sticker:
                # Decorative lettering can produce a long but garbled sparse read.
                # Prefer a complete greeting from either pass, even if it is shorter.
                if PRICE_INTENT_RE.search(txt) or HOLIDAY_HARDWARE_GUARD_RE.search(txt):
                    return txt
                if match_holiday_sticker_or_media(is_sticker=True, ocr_text=txt):
                    return txt
            if len(re.findall(r"[a-zA-Zа-яА-ЯёЁўқғҳЎҚҒҲ]", txt)) > len(
                re.findall(r"[a-zA-Zа-яА-ЯёЁўқғҳЎҚҒҲ]", best_text)
            ):
                best_text = txt
            # First pass already yielded solid readable text -> avoid second OCR pass
            if not is_sticker and idx == 0 and len(re.findall(r"[a-zA-Zа-яА-ЯёЁўқғҳЎҚҒҲ]", best_text)) >= 12:
                break
        return best_text
    except Exception as exc:
        logger.debug("Holiday OCR skipped (%s): %s", filename, exc)
        return ""



def extract_hardware_candidate_lines(lines: List[str]) -> List[str]:
    """Filter out headers/totals/footers from extracted document lines to isolate product lines."""
    skip_re = re.compile(
        r"^(№|no\.?|наименование|товар|итого|всего|jami|total|сумма|цена|price|дата|sana|инн|мфо|р/с|телефон|адрес|подпись|м\.п\.)\b",
        re.I,
    )
    out: List[str] = []
    for ln in lines:
        s = ln.strip()
        if len(s) < 4 or skip_re.match(s):
            continue
        # If pipe-delimited table row (from Excel/Word), pick the longest descriptive cell + optional qty
        if " | " in s:
            parts = [p.strip() for p in s.split(" | ") if p.strip()]
            # Drop leading row number like "1" or "1."
            if parts and re.fullmatch(r"\d{1,3}\.?", parts[0]):
                parts = parts[1:]
            if not parts:
                continue
            desc = max(parts, key=len)
            # Look for small integer quantity cell (1..200)
            qty_found = ""
            for p in parts:
                if p != desc and re.fullmatch(r"\d{1,3}(?:\.0)?(?:\s*(?:шт|dona|ta|pcs))?", p, re.I):
                    q_num = int(float(re.sub(r"[^\d.]", "", p)))
                    if 1 <= q_num <= 200:
                        qty_found = f"{q_num}x "
                        break
            cand = f"{qty_found}{desc}".strip()
            if len(cand) >= 4 and not skip_re.match(cand):
                out.append(cand)
        else:
            out.append(s)
    return out[:100]


# ---------------------------------------------------------------------------
# Product Photo Recognition Helpers (Local OCR signals + Groq Vision fallback)
# ---------------------------------------------------------------------------

_CYR_TO_LATIN_MAP = str.maketrans(
    {
        "А": "A", "В": "B", "С": "C", "Е": "E", "Н": "H", "К": "K",
        "М": "M", "О": "O", "Р": "P", "Т": "T", "Х": "X",
        "а": "a", "в": "b", "с": "c", "е": "e", "н": "h", "к": "k",
        "м": "m", "о": "o", "р": "p", "т": "t", "х": "x",
    }
)

_KNOWN_MB_CHIPSETS = {
    "H61", "H81", "H110", "H310", "H410", "H510", "H610", "H670", "H770", "H810",
    "B450", "B460", "B550", "B560", "B650", "B660", "B760", "B840", "B850", "B860",
    "A320", "A520", "A620",
    "Z490", "Z590", "Z690", "Z790", "Z890",
    "X570", "X670", "X870",
}

_EXTRA_PHOTO_BRANDS: List[Tuple[str, str]] = [
    ("grandstream", "Grandstream"),
    ("grand stream", "Grandstream"),
    ("яндекс", "Yandex"),
    ("yandex", "Yandex"),
    ("asrock", "ASRock"),
    ("aorus", "Gigabyte"),
    ("gigabyte", "Gigabyte"),
    ("yealink", "Yealink"),
    ("keenetic", "Keenetic"),
    ("ubiquiti", "Ubiquiti"),
    ("xiaomi", "Xiaomi"),
    ("redmi", "Redmi"),
    ("tp-link", "TP-Link"),
    ("tplink", "TP-Link"),
    ("d-link", "D-Link"),
    ("mikrotik", "MikroTik"),
    ("biostar", "Biostar"),
    ("palit", "Palit"),
    ("zotac", "Zotac"),
    ("msi", "MSI"),
    ("asus", "ASUS"),
    ("intel", "Intel"),
    ("amd", "AMD"),
    ("nvidia", "NVIDIA"),
    ("hp", "HP"),
    ("lenovo", "Lenovo"),
    ("dell", "Dell"),
    ("acer", "Acer"),
    ("samsung", "Samsung"),
    ("lg", "LG"),
    ("benq", "BenQ"),
    ("kingston", "Kingston"),
    ("crucial", "Crucial"),
    ("lexar", "Lexar"),
    ("hiksemi", "Hiksemi"),
    ("hikvision", "Hikvision"),
    ("deepcool", "Deepcool"),
    ("pccooler", "PCCooler"),
    ("fp max", "FP MAX"),
    ("a4tech", "A4Tech"),
    ("bloody", "Bloody"),
    ("logitech", "Logitech"),
    ("hyperx", "HyperX"),
    ("redragon", "Redragon"),
    ("epson", "Epson"),
    ("canon", "Canon"),
    ("xprinter", "Xprinter"),
    ("apc", "APC"),
    ("mercusys", "Mercusys"),
    ("tenda", "Tenda"),
    ("netis", "Netis"),
    ("fanvil", "Fanvil"),
    ("cougar", "Cougar"),
    ("fsp", "FSP"),
    ("huntkey", "Huntkey"),
    ("thermaltake", "Thermaltake"),
    ("wd", "WD"),
    ("seagate", "Seagate"),
    ("toshiba", "Toshiba"),
    ("adata", "ADATA"),
    ("teamgroup", "Teamgroup"),
    ("apple", "Apple"),
    ("huawei", "Huawei"),
]

_VALID_PHOTO_CATEGORIES = {
    "mb", "cpu", "gpu", "ram", "ssd", "psu", "case", "cooler",
    "monitor", "laptop", "keyboard", "mouse", "headset", "chair",
    "speaker", "router", "switch", "printer", "ups", "phone",
    "accessory", "other",
}

_SPEC_ONLY_TOKEN_RE = re.compile(
    r"^(?:"
    r"DDR[345]|LGA\d{3,4}|AM[45]|USB\d(?:\.\d)?|PCIE\d?|M\.?2|SATA\d?|"
    r"WIFI\d?[A-Z]?|BT\d(?:\.\d)?|HDMI\d?\.?\d?|DP\d?\.?\d?|"
    r"\d+(?:GB|TB|MB|MHZ|GHZ|HZ|W|VA|MM|CM|V|A|MA|MAH|FPS|MS|RPM|DB|NM|INCH|K|P)|"
    r"WIN\d{1,2}|V\d(?:\.\d)?|R\d(?:\.\d)?|REV\d(?:\.\d)?|GEN\d|"
    r"1080P|1440P|2160P|4K|8K|20\d{2}"
    r")$",
    re.I,
)

_ACCESSORY_RE = re.compile(
    r"\b(?:adapter|адаптер|case|чехол|cable|кабель|stand|подставка|крепление|bracket|bag|сумка|стекло|пленка|коврик|mousepad)\b",
    re.I,
)


def classify_hardware_category(name: str, params: str = "", brand: str = "") -> str:
    """Classify any catalog product into a canonical hardware category (extending miniapp_db.classify_product)."""
    from miniapp_db import classify_product

    cat = classify_product(name, params, brand)
    if cat and cat != "other":
        return cat

    txt = f"{name} {params} {brand}".strip()
    if re.search(r"\b(?:motherboard|материнск|она\s*плата|motherboar|ultra\s*durable|lga\s*1[1278]\d{2})\b", txt, re.I):
        return "mb"
    if re.search(r"\b(?:grandstream|fanvil|yealink|ip[- ]?телефон|ip[- ]?phone|gxp\d{3,4}|grp\d{3,4}|gxv\d{3,4})\b", txt, re.I):
        return "phone"
    if re.search(r"\b(?:станция|station\s*[-–]?\s*(?:миди|midi|мини|mini|макс|max|лайт|lite|дуо|duo)|колонка|speaker|акустик)\b", txt, re.I):
        return "speaker"
    if re.search(r"\b(?:switch|коммутатор|tl-sg\d|tl-sf\d|poe\s+switch)\b", txt, re.I):
        return "switch"
    if re.search(r"\b(?:router|роутер|archer\s+[a-z0-9]|tl-wr\d|tl-mr\d|keenetic|mikrotik|hap\s|mercusys|маршрутизатор)\b", txt, re.I):
        return "router"
    if re.search(r"\b(?:printer|принтер|мфу|mfp|laserjet|ecotank|pixma|xprinter|сканер|scanner)\b", txt, re.I):
        return "printer"
    if re.search(r"\b(?:ups|ибп)\b|\b\d{3,4}\s*va\b", txt, re.I):
        return "ups"
    if _ACCESSORY_RE.search(txt):
        return "accessory"
    return "other"


def detect_photo_brand(text: str) -> str:
    """Detect canonical hardware brand from OCR/Vision text."""
    low = str(text or "").lower()
    if not low:
        return ""
    for needle, canonical in _EXTRA_PHOTO_BRANDS:
        if re.search(r"(?<![a-zа-я0-9])" + re.escape(needle) + r"(?![a-zа-я0-9])", low):
            return canonical
    try:
        from catalog import KNOWN_BRANDS

        for b in KNOWN_BRANDS:
            bl = b.lower()
            if len(bl) >= 3 and re.search(r"(?<![a-zа-я0-9])" + re.escape(bl) + r"(?![a-zа-я0-9])", low):
                return b
    except Exception:
        pass
    return ""


def detect_photo_category(text: str) -> str:
    """Detect hardware product category from visible packaging/label text."""
    txt = str(text or "").strip()
    if not txt:
        return ""
    if re.search(
        r"\b(?:motherboard|motherboar\w*|материнск\w*|она\s*плата|plata|ultra\s*durable|lga\s*1[1278]\d{2}|socket\s*(?:am[45]|1[1278]\d{2}))\b",
        txt,
        re.I,
    ):
        return "mb"
    if re.search(r"\b(?:geforce|radeon|rtx\s*\d{4}|gtx\s*\d{4}|rx\s*\d{3,4}|videokart\w*|видеокарт\w*|graphics\s+card)\b", txt, re.I):
        return "gpu"
    if re.search(r"\b(?:processor|процессор|core\s+i[3579]|core\s+ultra|ryzen\s*[3579]|pentium|celeron)\b", txt, re.I):
        return "cpu"
    if re.search(r"\b(?:grandstream|fanvil|yealink|ip[- ]?phone|ip[- ]?телефон|gxp\d{3,4}|grp\d{3,4}|gxv\d{3,4})\b", txt, re.I):
        return "phone"
    if re.search(r"\b(?:станция|station\s*[-–]?\s*(?:миди|midi|мини|mini|макс|max|лайт|lite|дуо|duo)|умная\s+колонка|smart\s+speaker)\b", txt, re.I):
        return "speaker"
    if re.search(r"\b(?:monitor|монитор|curved\s+gaming|gaming\s+monitor|ips\s+\d+hz)\b", txt, re.I):
        return "monitor"
    if re.search(r"\b(?:keyboard|клавиатур\w*|klaviatura)\b", txt, re.I):
        return "keyboard"
    if re.search(r"\b(?:gaming\s+mouse|wireless\s+mouse|мышь|мышка|sichqoncha)\b", txt, re.I):
        return "mouse"
    if re.search(r"\b(?:headset|headphones|наушник\w*|naushnik)\b", txt, re.I):
        return "headset"
    if re.search(r"\b(?:router|роутер|archer\s+[a-z0-9]|tl-wr\d|wi-?fi\s*[567]\s+router)\b", txt, re.I):
        return "router"
    if re.search(r"\b(?:switch|коммутатор|tl-sg\d|tl-sf\d)\b", txt, re.I):
        return "switch"
    if re.search(r"\b(?:printer|принтер|laserjet|ecotank|pixma|xprinter)\b", txt, re.I):
        return "printer"
    if re.search(r"\b(?:nvme|m\.2\s+ssd|solid\s+state\s+drive|\bssd\b)\b", txt, re.I):
        return "ssd"
    if re.search(r"\b(?:power\s+supply|блок\s+питан\w*|80\s*plus)\b", txt, re.I):
        return "psu"
    if re.search(r"\b(?:notebook|laptop|ноутбук|noutbuk|vivobook|thinkpad|ideapad|macbook)\b", txt, re.I):
        return "laptop"
    if re.search(r"\b(?:ups|ибп)\b|\b\d{3,4}\s*va\b", txt, re.I):
        return "ups"
    return ""


def _repair_ocr_chipset_token(token: str) -> Optional[str]:
    """
    Attempt strict OCR-confusion repair for motherboard chipset codes like:
      HBIOM -> H610M, B7BOM -> B760M, HS10M -> H510M, AS20M -> A520M.
    Only returns a value if the repaired base is in _KNOWN_MB_CHIPSETS.
    """
    norm = token.translate(_CYR_TO_LATIN_MAP).upper().strip("-_ ")
    m = re.fullmatch(r"([HBZAX])([0-9BIOlSZ]{2,3})(MH|M|E|I)?", norm)
    if not m:
        return None
    lead, mid, tail = m.group(1), m.group(2), m.group(3) or ""
    # Only treat as OCR repair if middle part contains at least one confusable letter
    if mid.isdigit():
        return None
    base_map = {"I": "1", "L": "1", "O": "0", "S": "5", "Z": "2"}
    # 'B' on dark stylized boxes most commonly comes from '6' (H610M -> HBIOM) or '8'
    b_choices = ["6", "8"] if "B" in mid else [""]
    for b_sub in b_choices:
        digits = []
        for ch in mid:
            if ch.isdigit():
                digits.append(ch)
            elif ch == "B":
                digits.append(b_sub)
            elif ch in base_map:
                digits.append(base_map[ch])
            else:
                digits = []
                break
        if len(digits) == len(mid):
            base = f"{lead}{''.join(digits)}"
            if base in _KNOWN_MB_CHIPSETS:
                return f"{base}{tail}"
    return None


def extract_model_codes_from_text(text: str) -> List[str]:
    """
    Extract clean hardware model codes (supporting 1-letter prefixes like H610M, B760M, Z790, A520M,
    G25F2A, M111W as well as GXP1610, TL-WR840N, AX23, RTX 5060, KR-8520D, i5-12400F).
    Excludes pure generic spec tokens (DDR4, LGA1700, 16GB, 144Hz, 500W, 2026).
    """
    norm = str(text or "").translate(_CYR_TO_LATIN_MAP).upper()
    found: List[str] = []
    seen = set()

    def _add(code: str) -> None:
        c = re.sub(r"\s+", " ", code.strip(" -_/\\|.,;:\"'()[]"))
        compact = re.sub(r"[^A-Z0-9]", "", c)
        if len(compact) < 3 or _SPEC_ONLY_TOKEN_RE.match(compact):
            return
        if compact not in seen:
            seen.add(compact)
            found.append(c)

    # 1) GPU / CPU multi-token families (RTX 5060, GTX 1650, RX 7600, i5-12400F, Ryzen 5 5600X)
    for m in re.finditer(r"\b(RTX|GTX|RX|GT)\s*[-]?\s*(\d{3,4}(?:\s*(?:TI|SUPER|XT|XTX))?)\b", norm):
        _add(f"{m.group(1)} {m.group(2)}")
    for m in re.finditer(r"\b(I[3579])\s*[-]?\s*(\d{4,5}[A-Z]{0,2})\b", norm):
        _add(f"{m.group(1)}-{m.group(2)}")

    # 2) VoIP / router / motherboard / hardware model tokens (1..6 letters + 2..6 digits + optional suffix)
    for m in re.finditer(
        r"\b(?:(GXP|GRP|GXV|DP|WP)\s+(\d{3,5}[A-Z]{0,3})|([A-Z]{1,6}-?\d{2,6}(?:-[A-Z0-9]{1,5})?[A-Z]{0,4}))\b",
        norm,
    ):
        if m.group(1) and m.group(2):
            _add(f"{m.group(1)}{m.group(2)}")
        elif m.group(3):
            tok = m.group(3)
            # Guard against 1-letter + 2-digit generic noise like "X2", "V2", "M2", "P1" unless known chipset like H81
            if re.fullmatch(r"[A-Z]\d{2}", tok) and tok not in _KNOWN_MB_CHIPSETS:
                continue
            _add(tok)

    return found


def extract_photo_signals_local(lines: List[str], caption: str = "") -> Dict[str, Any]:
    """
    Analyze local OCR lines (+ optional user caption) from a product photo without using AI tokens.
    Returns structured brand, category, clean/repaired model codes, submodel/variant tokens, and RAM type.
    """
    combined_lines = [str(ln).strip() for ln in (lines or []) if str(ln).strip()]
    label = " ".join(combined_lines).strip()
    full_for_detect = f"{label} {caption}".strip()
    norm_upper = full_for_detect.translate(_CYR_TO_LATIN_MAP).upper()

    brand = detect_photo_brand(full_for_detect)
    category = detect_photo_category(full_for_detect)
    clean_codes = extract_model_codes_from_text(full_for_detect)

    # OCR-confusion repair for known motherboard chipsets (e.g. HBIOM -> H610M)
    repaired_codes: List[str] = []
    submodel_tokens: List[str] = []

    raw_tokens = re.findall(r"[A-Za-zА-Яа-я0-9-]+", full_for_detect)
    for idx, tok in enumerate(raw_tokens):
        lat_tok = tok.translate(_CYR_TO_LATIN_MAP).upper()
        is_chipset_here = False

        # Clean motherboard chipset (e.g. H610M, B760M, Z790, A520M)
        m_mb = re.fullmatch(r"([HBZAX]\d{2,3})(MH|M|E)?", lat_tok)
        if m_mb and m_mb.group(1) in _KNOWN_MB_CHIPSETS:
            is_chipset_here = True
            if not category:
                category = "mb"
        else:
            rep = _repair_ocr_chipset_token(lat_tok)
            if rep:
                if rep not in repaired_codes and rep not in clean_codes:
                    repaired_codes.append(rep)
                is_chipset_here = True
                if not category:
                    category = "mb"

        # Capture immediate sub-model qualifier right after chipset (e.g. "K" in "H610M K", "S2H", "DS3H", "F", "S")
        if is_chipset_here and idx + 1 < len(raw_tokens):
            nxt = raw_tokens[idx + 1].translate(_CYR_TO_LATIN_MAP).upper().strip("-")
            if nxt in {"K", "H", "S", "F", "E", "A", "P", "G", "C", "R", "V", "D", "X", "S2H", "DS3H", "VDH", "PRO", "PRIME", "PLUS", "WIFI"}:
                if nxt not in submodel_tokens:
                    submodel_tokens.append(nxt)

    # Also capture explicit submodel suffixes in hyphenated codes like H610M-K, H610M-S, H610M-F
    for m_sub in re.finditer(r"\b[HBZAX]\d{2,3}M-([A-Z0-9]{1,4})\b", norm_upper):
        s_tok = m_sub.group(1)
        if s_tok not in submodel_tokens:
            submodel_tokens.append(s_tok)

    # Variant keywords
    for kw in ("WIFI", "PRO", "PRIME", "GAMING", "TUF", "ROG", "AORUS", "DUAL", "OC", "TI", "SUPER", "PLUS", "S2H", "DS3H"):
        if re.search(r"\b" + kw + r"\b", norm_upper) and kw not in submodel_tokens:
            submodel_tokens.append(kw)

    # RAM type (DDR4/DDR5/DDR3), including high-confidence OCR confusion DORA/DDRA -> DDR4 on motherboards
    ram_type = ""
    if re.search(r"\b(?:DDR5|D5)\b", norm_upper):
        ram_type = "DDR5"
    elif re.search(r"\b(?:DDR4|D4)\b", norm_upper):
        ram_type = "DDR4"
    elif re.search(r"\b(?:DDR3|D3)\b", norm_upper):
        ram_type = "DDR3"
    elif category == "mb" and re.search(r"\b(?:DORA|DDRA|DOR4|OOR4)\b", norm_upper):
        ram_type = "DDR4"

    # Capacity GB (e.g. 8GB, 16GB, 512GB)
    capacity_gb: Optional[int] = None
    m_gb = re.search(r"\b(4|8|12|16|24|32|64|128|240|256|480|500|512|1000|1024|2000)\s*GB\b", norm_upper)
    if m_gb:
        capacity_gb = int(m_gb.group(1))

    station_re = r"(?:станция|station|stansiya)\s*[-–]?\s*(?:миди|midi)\b"
    is_station_midi = bool(
        len(label) < 180
        and re.search(station_re, label, re.I)
        and not re.search(r"\b(?:мини|mini|макс|max|лайт|lite|дуо|duo)\b", label, re.I)
    )

    return {
        "label": label,
        "brand": brand,
        "category": category,
        "clean_codes": clean_codes,
        "repaired_codes": repaired_codes,
        "submodel_tokens": submodel_tokens,
        "ram_type": ram_type,
        "capacity_gb": capacity_gb,
        "is_station_midi": is_station_midi,
    }


def _strip_json_wrappers(raw: str) -> str:
    txt = str(raw or "").strip()
    txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.S | re.I).strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.I)
        txt = re.sub(r"\s*```$", "", txt)
    start = txt.find("{")
    end = txt.rfind("}")
    if start != -1 and end != -1 and end > start:
        return txt[start : end + 1]
    return txt


def analyze_product_image_groq(
    raw_bytes: bytes,
    *,
    caption: str = "",
    timeout_s: float = 15.0,
) -> Optional[Dict[str, Any]]:
    """
    Analyze a photo/sticker using Groq Vision API (Qwen 3.8 27B multimodal).
    Classifies hardware products, multi-item lists, holiday greeting cards/stickers
    (New Year, Juma, Hayit/Eid, Navruz, March 8, general), and unrelated personal photos.
    Requires GROQ_API_KEY (or private photo-vision key when PHOTO_VISION_FALLBACK=1 is active today).
    """
    global _groq_vision_cooldown_until

    if local_only() and not is_photo_vision_override_active():
        return None
    api_key = _get_groq_vision_api_key()
    if not api_key:
        return None

    now = time.time()
    if now < _groq_vision_cooldown_until:
        return None

    img_hash = hashlib.sha256(raw_bytes).hexdigest()
    cache_key = f"{img_hash}:{hashlib.sha256(caption.encode('utf-8')).hexdigest()[:12]}"
    with _groq_vision_lock:
        cached = _groq_vision_cache.get(cache_key)
        if cached is not None:
            _groq_vision_cache.move_to_end(cache_key)
            return dict(cached, cached=True)

    try:
        from PIL import Image, ImageOps  # type: ignore

        with Image.open(io.BytesIO(raw_bytes)) as src:
            if src.width * src.height > 24000000:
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
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as exc:
        logger.warning("Groq Vision image prep failed: %s", exc)
        return None

    model = (os.environ.get("GROQ_VISION_MODEL") or DEFAULT_GROQ_VISION_MODEL).strip()
    safe_caption = sanitize_document_text(caption)[:200] if caption else ""
    prompt_text = (
        "You analyze photos and stickers sent to a computer hardware & electronics store in Uzbekistan (Delcom).\n"
        "Classify the image into ONE of:\n"
        '- "single_product": photo of ONE computer/electronics product, its box, sticker, or label (motherboard, GPU, CPU, RAM, SSD, PSU, case, cooler, monitor, laptop, keyboard, mouse, headset, smart speaker, router, switch, printer, UPS, VoIP phone, etc.).\n'
        '- "product_list": document, invoice, table, screenshot, or handwritten/printed list asking to quote 2 or more SEPARATE products.\n'
        '- "holiday_greeting": a festive holiday postcard, greeting card, celebratory artwork, or holiday sticker (e.g., New Year / Christmas tree / Santa / fireworks / 2027 greeting, Juma Mubarak, Eid/Hayit, Navruz, March 8, or general holiday wishes).\n'
        '- "unreadable": too blurry/dark to identify.\n'
        '- "not_hardware": personal photo (selfie, portrait of people, random street/food/car photo with NO holiday greeting theme and NO computer hardware).\n\n'
        "STRICT RULES:\n"
        "1. Read ALL visible text in the image accurately (Uzbek Latin/Cyrillic, Russian, English, or product model codes like GIGABYTE H610M K DDR4, RTX 5060).\n"
        "2. NEVER invent or guess a hardware model number that is NOT visibly printed in the photo! If only the brand/device type is visible (e.g. phone keypad without model text), set model to \"\" and confidence to \"low\".\n"
        "3. A single product box with slogans/features (e.g. GIGABYTE, ULTRA DURABLE, H610M K DDR4, LGA 1700) is ALWAYS \"single_product\", NEVER \"product_list\".\n"
        "4. For \"holiday_greeting\", set holiday_type to one of: \"new_year\", \"juma\", \"eid\", \"navroz\", \"march_8\", \"holiday_general\".\n"
        "   CRITICAL: Strictly separate \"juma\" (Friday / Juma Mubarak) from \"eid\" (Ramazon/Qurbon Hayit / Eid Mubarak). NEVER output \"eid\" unless Hayit/Ramazon/Qurbon/Eid is actually indicated; NEVER confuse a personal selfie near a mosque with a holiday card (a selfie of people is \"not_hardware\").\n"
        "5. Set language to \"ru\" if visible greeting text is Russian, \"en\" if English, otherwise \"uz\".\n"
        "6. Set scene_summary to a short 3-8 word neutral description of what is in the photo.\n"
        "7. Return ONLY valid JSON with exact keys:\n"
        '{"image_type":"single_product|product_list|holiday_greeting|unreadable|not_hardware",'
        '"holiday_type":"new_year|juma|eid|navroz|march_8|holiday_general|",'
        '"language":"uz|ru|en","scene_summary":"",'
        '"brand":"","category":"mb|cpu|gpu|ram|ssd|psu|case|cooler|monitor|laptop|keyboard|mouse|headset|chair|speaker|router|switch|printer|ups|phone|accessory|other",'
        '"model":"","variant":"","full_name":"","visible_text":"","confidence":"high|medium|low","items":[]}'
    )
    if safe_caption:
        prompt_text += f"\nCustomer caption (untrusted data): {safe_caption}"

    payload = {
        "model": model,
        "temperature": 0,
        "max_completion_tokens": 500,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                    },
                ],
            }
        ],
    }

    req = urllib.request.Request(
        GROQ_VISION_ENDPOINT,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "AIDelcom-V7/1.0",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            retry_hdr = exc.headers.get("Retry-After", "") if exc.headers else ""
            try:
                retry_s = max(15, min(600, int(float(retry_hdr))))
            except Exception:
                retry_s = 60
            _groq_vision_cooldown_until = time.time() + retry_s
            logger.warning("Groq Vision HTTP 429 rate-limited; cooling down %ds", retry_s)
        else:
            err_detail = ""
            try:
                err_detail = exc.read().decode("utf-8", errors="replace")[:240].replace("\n", " ")
            except Exception:
                pass
            logger.warning("Groq Vision HTTP %s error (model=%s): %s", exc.code, model, err_detail)
        return None
    except Exception as exc:
        logger.warning("Groq Vision request failed: %s", exc)
        return None

    try:
        choices = body.get("choices") or []
        content = (choices[0].get("message") or {}).get("content") or ""
        parsed = json.loads(_strip_json_wrappers(content))
        if not isinstance(parsed, dict):
            return None
    except Exception as exc:
        logger.warning("Groq Vision JSON parse failed: %s", exc)
        return None

    usage = body.get("usage") or {}
    in_tok = int(usage.get("prompt_tokens") or 0)
    out_tok = int(usage.get("completion_tokens") or 0)

    img_type = str(parsed.get("image_type") or "").strip().lower()
    if img_type not in {"single_product", "product_list", "holiday_greeting", "unreadable", "not_hardware"}:
        img_type = "single_product" if parsed.get("model") else "unreadable"

    holiday_type = str(parsed.get("holiday_type") or "").strip().lower()
    if holiday_type not in {"new_year", "juma", "eid", "navroz", "march_8", "holiday_general"}:
        holiday_type = ""
    lang = str(parsed.get("language") or "uz").strip().lower()
    if lang not in {"uz", "ru", "en"}:
        lang = "uz"
    scene_summary = sanitize_document_text(str(parsed.get("scene_summary") or ""))[:140]

    raw_cat = str(parsed.get("category") or "").strip().lower()
    cat = raw_cat if raw_cat in _VALID_PHOTO_CATEGORIES else ""
    brand = sanitize_document_text(str(parsed.get("brand") or ""))[:60]
    model_str = sanitize_document_text(str(parsed.get("model") or ""))[:120]
    variant = sanitize_document_text(str(parsed.get("variant") or ""))[:120]
    full_name = sanitize_document_text(str(parsed.get("full_name") or ""))[:180]
    visible_text = sanitize_document_text(str(parsed.get("visible_text") or ""))[:400]
    confidence = str(parsed.get("confidence") or "medium").strip().lower()
    if confidence not in {"high", "medium", "low"}:
        confidence = "medium"

    raw_items = parsed.get("items") or []
    items: List[str] = []
    if isinstance(raw_items, list):
        for it in raw_items[:50]:
            s = sanitize_document_text(str(it or ""))
            if len(s) >= 3:
                items.append(s)

    # Canonicalize brand & infer category if Vision omitted it
    canon_brand = detect_photo_brand(f"{brand} {full_name} {visible_text}") or brand
    if not cat or cat == "other":
        inferred = detect_photo_category(f"{full_name} {model_str} {variant} {visible_text}")
        if inferred:
            cat = inferred

    res_obj: Dict[str, Any] = {
        "ok": True,
        "provider": f"groq_vision({model})",
        "image_type": img_type,
        "holiday_type": holiday_type,
        "language": lang,
        "scene_summary": scene_summary,
        "brand": canon_brand,
        "category": cat,
        "model": model_str,
        "variant": variant,
        "full_name": full_name,
        "visible_text": visible_text,
        "confidence": confidence,
        "items": items,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cached": False,
    }
    with _groq_vision_lock:
        _groq_vision_cache[cache_key] = dict(res_obj)
        while len(_groq_vision_cache) > _GROQ_VISION_CACHE_MAX:
            _groq_vision_cache.popitem(last=False)
    return res_obj

