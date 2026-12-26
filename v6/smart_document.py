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

import csv
import io
import re
import zipfile
from typing import Any, Dict, List, Optional, Tuple

ALLOWED_DOC_EXTENSIONS = {"jpg", "jpeg", "png", "pdf", "docx", "xls", "xlsx", "csv", "txt"}
MAX_DOC_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_ZIP_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB zip-bomb limit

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
