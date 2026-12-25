"""
AIDelcom V5 — Pure-Python Table, Excel (.xlsx) & PDF (.pdf) Exporters (0 AI Tokens).

Generates customer-safe formatted tables, Excel spreadsheets, and PDF commercial offers
100% locally in Python with prices in UZS (so'm) only and zero supplier/cost leaks.
"""

from __future__ import annotations

import io
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

TASHKENT_TZ = timezone(timedelta(hours=5))

_CYR_TO_LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "x", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "ў": "o'", "қ": "q", "ғ": "g'", "ҳ": "h",
}


def _fmt_uzs(amount: float) -> str:
    return f"{int(round(amount)):,}".replace(",", " ")


def _ascii_safe(text: str) -> str:
    """Fallback transliteration for built-in PDF Helvetica font if DejaVu TTF is unavailable."""
    out: List[str] = []
    for ch in str(text or ""):
        low = ch.lower()
        if low in _CYR_TO_LAT:
            rep = _CYR_TO_LAT[low]
            out.append(rep.capitalize() if ch.isupper() else rep)
        elif ord(ch) < 128:
            out.append(ch)
        elif ch in ("‘", "’", "`"):
            out.append("'")
        elif ch in ("–", "—"):
            out.append("-")
        elif ch == "×":
            out.append("x")
        else:
            out.append(" ")
    return re.sub(r"\s+", " ", "".join(out)).strip()


def format_uzs_table(
    rows: List[Dict[str, Any]],
    title: str = "AIDelcom — Narxlar jadvali",
    footer: str = "",
    show_total: bool = True,
) -> str:
    """
    Build a crisp customer-safe UZS-only table in Python (0 AI tokens).
    Each row dict: {slot/category, name, qty, unit_uzs, total_uzs, stock}
    """
    if not rows:
        return "Ma'lumot topilmadi."

    lines: List[str] = [f"📊 {title}", ""]
    lines.append("```")
    hdr = f"{'№':<3} {'Mahsulot':<34} {'Soni':>4} {'Summa (so`m)':>16}"
    sep = "-" * len(hdr)
    lines.append(hdr)
    lines.append(sep)

    grand_total = 0
    for idx, r in enumerate(rows, 1):
        name = str(r.get("name") or "")
        slot = str(r.get("slot") or r.get("category") or "")
        label = f"[{slot.upper()}] {name}" if slot and slot.lower() not in name.lower() else name
        short_name = label[:33] + ("…" if len(label) > 33 else "")
        qty = int(r.get("qty") or 1)
        unit_uzs = int(r.get("unit_uzs") or r.get("price_uzs") or 0)
        line_uzs = int(r.get("total_uzs") or (unit_uzs * qty))
        grand_total += line_uzs
        lines.append(f"{idx:<3} {short_name:<34} {qty:>4} {_fmt_uzs(line_uzs):>16}")

    if show_total:
        lines.append(sep)
        lines.append(f"{'JAMI:':<43} {_fmt_uzs(grand_total):>16}")
    lines.append("```")

    if show_total:
        lines.append(f"🧮 Umumiy summa: {_fmt_uzs(grand_total)} so'm")
    if footer:
        lines.append(footer)
    return "\n".join(lines)


def format_compare_table(
    items: List[Dict[str, Any]],
    title: str = "Narxlarni solishtirish",
) -> str:
    """Compare 2+ items side by side in UZS only (0 AI tokens)."""
    if not items:
        return "Solishtirish uchun mahsulotlar topilmadi."

    ordered = sorted(items, key=lambda x: int(x.get("price_uzs") or 0))
    cheapest = ordered[0]
    min_uzs = int(cheapest.get("price_uzs") or 0)

    lines = [f"⚖️ {title} (so'mda):\n"]
    lines.append("```")
    hdr = f"{'№':<3} {'Mahsulot':<34} {'Narxi (so`m)':>15} {'Farq':>13}"
    sep = "-" * len(hdr)
    lines.append(hdr)
    lines.append(sep)
    for idx, it in enumerate(ordered, 1):
        nm = str(it.get("name") or "")
        short_nm = nm[:33] + ("…" if len(nm) > 33 else "")
        uzs = int(it.get("price_uzs") or 0)
        diff = uzs - min_uzs
        diff_str = "ENG ARZON" if idx == 1 else f"+{_fmt_uzs(diff)}"
        lines.append(f"{idx:<3} {short_nm:<34} {_fmt_uzs(uzs):>15} {diff_str:>13}")
    lines.append("```")

    lines.append(
        f"✅ Eng hamyonbop variant: {cheapest['name']} — {_fmt_uzs(min_uzs)} so'm"
    )
    if len(ordered) >= 2:
        max_uzs = int(ordered[-1].get("price_uzs") or 0)
        lines.append(f"💰 Tejam: {_fmt_uzs(max_uzs - min_uzs)} so'm")
    return "\n".join(lines)


def generate_excel_bytes(
    rows: List[Dict[str, Any]],
    title: str = "AIDelcom — Tijorat taklifi",
    meta: Optional[Dict[str, Any]] = None,
) -> bytes:
    """Generate a styled Excel (.xlsx) quote in memory using openpyxl (0 AI tokens, UZS only)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    wb = Workbook()
    ws = wb.active
    ws.title = "Taklif"

    now_str = datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d %H:%M")
    ws.merge_cells("A1:F1")
    ws["A1"] = title
    ws["A1"].font = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
    ws["A1"].fill = PatternFill("solid", fgColor="0F172A")
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:F2")
    sub_parts = [f"Sana: {now_str}", "Valyuta: so'm (UZS)"]
    if meta and meta.get("note"):
        sub_parts.append(str(meta["note"]))
    ws["A2"] = " | ".join(sub_parts)
    ws["A2"].font = Font(name="Calibri", size=10, italic=True, color="475569")

    headers = ["№", "Kategoriya", "Mahsulot nomi", "Soni", "Narxi (so'm)", "Jami (so'm)"]
    hdr_fill = PatternFill("solid", fgColor="B45309")
    hdr_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    thin = Side(border_style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    header_row = 4
    for col_idx, h in enumerate(headers, 1):
        cell = ws.cell(row=header_row, column=col_idx, value=h)
        cell.font = hdr_font
        cell.fill = hdr_fill
        cell.border = border
        cell.alignment = Alignment(horizontal="center" if col_idx in (1, 4) else "left", vertical="center")
    ws.row_dimensions[header_row].height = 22

    start_data_row = header_row + 1
    for idx, r in enumerate(rows, 1):
        row_num = start_data_row + idx - 1
        cat = str(r.get("slot") or r.get("category") or "Komponent").upper()
        name = str(r.get("name") or "")
        qty = int(r.get("qty") or 1)
        unit_uzs = int(r.get("unit_uzs") or r.get("price_uzs") or 0)

        ws.cell(row=row_num, column=1, value=idx).alignment = Alignment(horizontal="center")
        ws.cell(row=row_num, column=2, value=cat)
        ws.cell(row=row_num, column=3, value=name)
        ws.cell(row=row_num, column=4, value=qty).alignment = Alignment(horizontal="center")
        c_unit = ws.cell(row=row_num, column=5, value=unit_uzs)
        c_unit.number_format = "#,##0"
        c_tot = ws.cell(row=row_num, column=6, value=f"=D{row_num}*E{row_num}")
        c_tot.number_format = "#,##0"

        for col_idx in range(1, 7):
            ws.cell(row=row_num, column=col_idx).border = border

    end_data_row = start_data_row + max(0, len(rows) - 1)
    total_row = end_data_row + 1 if rows else start_data_row
    ws.merge_cells(start_row=total_row, start_column=1, end_row=total_row, end_column=5)
    t_lbl = ws.cell(row=total_row, column=1, value="JAMI SUMMA (so'm):")
    t_lbl.font = Font(name="Calibri", size=11, bold=True)
    t_lbl.alignment = Alignment(horizontal="right")
    t_val = ws.cell(
        row=total_row,
        column=6,
        value=f"=SUM(F{start_data_row}:F{end_data_row})" if rows else 0,
    )
    t_val.font = Font(name="Calibri", size=11, bold=True, color="059669")
    t_val.number_format = "#,##0"
    tot_fill = PatternFill("solid", fgColor="F8FAFC")
    for col_idx in range(1, 7):
        cell = ws.cell(row=total_row, column=col_idx)
        cell.fill = tot_fill
        cell.border = border

    from openpyxl.utils import get_column_letter

    widths = {1: 6, 2: 14, 3: 48, 4: 8, 5: 18, 6: 20}
    for col_idx, w in widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _find_unicode_font() -> Optional[str]:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return None


def generate_pdf_bytes(
    rows: List[Dict[str, Any]],
    title: str = "AIDelcom — Tijorat taklifi",
    meta: Optional[Dict[str, Any]] = None,
) -> bytes:
    """Generate a clean A4 PDF commercial quote in memory using fpdf2 (0 AI tokens, UZS only)."""
    import logging as _logging

    _logging.getLogger("fontTools").setLevel(_logging.WARNING)
    from fpdf import FPDF

    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=14)
    pdf.add_page()

    ttf = _find_unicode_font()
    use_unicode = False
    if ttf:
        try:
            pdf.add_font("DejaVu", "", ttf)
            pdf.add_font("DejaVu", "B", ttf)
            use_unicode = True
        except Exception:
            use_unicode = False

    font_fam = "DejaVu" if use_unicode else "Helvetica"
    clean = (lambda s: str(s or "")) if use_unicode else _ascii_safe

    # Header banner
    pdf.set_fill_color(15, 23, 42)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font(font_fam, "B", 14)
    pdf.cell(0, 12, clean(f"  {title}"), fill=True, new_x="LMARGIN", new_y="NEXT")

    now_str = datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d %H:%M")
    pdf.set_text_color(71, 85, 105)
    pdf.set_font(font_fam, "", 9)
    sub = f"Sana: {now_str}  |  Valyuta: so'm (UZS)"
    if meta and meta.get("note"):
        sub += f"  |  {meta['note']}"
    pdf.cell(0, 8, clean(sub), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)

    # Table header
    col_w = [10, 24, 92, 14, 24, 26]
    headers = ["№", "Turi", "Mahsulot nomi", "Soni", "Narxi", "Jami (so'm)"]
    pdf.set_fill_color(180, 83, 9)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font(font_fam, "B", 9)
    for w, h in zip(col_w, headers):
        pdf.cell(w, 8, clean(h), border=1, align="C", fill=True)
    pdf.ln()

    # Rows
    pdf.set_text_color(17, 24, 39)
    pdf.set_font(font_fam, "", 8.5)
    grand_total = 0
    for idx, r in enumerate(rows, 1):
        cat = str(r.get("slot") or r.get("category") or "Part").upper()[:10]
        name = clean(str(r.get("name") or ""))[:52]
        qty = int(r.get("qty") or 1)
        unit_uzs = int(r.get("unit_uzs") or r.get("price_uzs") or 0)
        line_uzs = int(r.get("total_uzs") or (unit_uzs * qty))
        grand_total += line_uzs

        fill = idx % 2 == 0
        pdf.set_fill_color(248, 250, 252)
        pdf.cell(col_w[0], 7, str(idx), border=1, align="C", fill=fill)
        pdf.cell(col_w[1], 7, clean(cat), border=1, align="L", fill=fill)
        pdf.cell(col_w[2], 7, name, border=1, align="L", fill=fill)
        pdf.cell(col_w[3], 7, str(qty), border=1, align="C", fill=fill)
        pdf.cell(col_w[4], 7, _fmt_uzs(unit_uzs), border=1, align="R", fill=fill)
        pdf.cell(col_w[5], 7, _fmt_uzs(line_uzs), border=1, align="R", fill=fill)
        pdf.ln()

    # Total row
    pdf.set_font(font_fam, "B", 10)
    pdf.set_fill_color(236, 253, 245)
    pdf.set_text_color(5, 150, 105)
    pdf.cell(sum(col_w[:5]), 9, clean("JAMI SUMMA (so'm):  "), border=1, align="R", fill=True)
    pdf.cell(col_w[5], 9, _fmt_uzs(grand_total), border=1, align="R", fill=True)
    pdf.ln(12)

    pdf.set_text_color(100, 116, 139)
    pdf.set_font(font_fam, "", 8)
    pdf.cell(0, 6, clean("AIDelcom — Kompyuter va butlovchi qismlar savdosi. Barcha narxlar so'mda ko'rsatilgan."), new_x="LMARGIN", new_y="NEXT")

    return bytes(pdf.output())
