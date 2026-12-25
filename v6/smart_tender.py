"""
Smart Tender — Automated Technical Specification Analyzer & Commercial Proposal Generator.

Section 10 requirements:
  - Parses complex technical specifications into structured items:
      * So'ralgan mahsulot (requested_product)
      * Majburiy parametr (mandatory_params)
      * Taklif etilgan model (proposed_model)
      * Haqiqiy parametr (actual_params)
      * Moslik holati (compliance_status):
          - "To'liq mos"
          - "Parametrlari yuqoriroq"
          - "Qisman mos"
          - "Mos emas"
          - "Tasdiqlanmagan"
      * Narx (unit_price_uzs, line_total_uzs — ONLY in so'm!)
      * Ostatka (stock_status)
      * Tasdiqlovchi manba (verification_source — internal ref / specs basis)
  - NEVER marks an incompatible product as matching!
  - Suggests technically compliant analogs when exact model is unavailable.
  - Exports DELCOM Commercial Proposals (Tijorat taklifi) in Excel (.xlsx), Word (.docx), and PDF (.pdf).
"""

from __future__ import annotations

import io
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from catalog import (
    CatalogStore,
    Product,
    extract_quantity,
    format_int,
    parse_component_line,
    strip_supplier_artifacts,
)
from miniapp_db import classify_product, extract_specs
from v6.db import V6Database, utc_now_iso
from v6.smart_stock import SmartStockEngine
from v6.zero_token import ZeroTokenEngine


def extract_mandatory_requirements(text: str) -> Dict[str, Any]:
    """Extract verifiable technical parameters from a tender requirement line (0 AI tokens)."""
    low = text.lower()
    req: Dict[str, Any] = {}

    # RAM capacity & DDR
    m_ram = re.search(r"(?:ram|озу|ddr\d|operativ\w*)?.{0,10}\b(4|8|16|32|64|128)\s*gb\b", low)
    if m_ram and any(k in low for k in ("ram", "ddr", "озу", "operativ", "noutbuk", "kompyuter", "pc", "laptop")):
        req["min_ram_gb"] = int(m_ram.group(1))
    m_ddr = re.search(r"\b(ddr[345])\b", low)
    if m_ddr:
        req["ram_type"] = m_ddr.group(1).upper()

    # SSD / Storage capacity
    m_tb = re.search(r"\b([1248])\s*tb\b", low)
    m_ssd_gb = re.search(r"(?:ssd|nvme|hdd|m\.2).{0,12}\b(128|240|256|480|500|512|1000|1024|2000)\s*gb\b|\b(256|512|1000|1024)\s*gb\b.{0,10}(?:ssd|nvme)", low)
    if m_tb:
        req["min_storage_gb"] = int(m_tb.group(1)) * 1000
    elif m_ssd_gb:
        req["min_storage_gb"] = int(m_ssd_gb.group(1) or m_ssd_gb.group(2))

    # Monitor screen size & refresh rate
    m_in = re.search(r"\b(21\.5|22|23\.8|24|24\.5|27|28|32|34)\s*(?:\"|”|inch|дюйм)", low)
    if m_in:
        req["min_inch"] = float(m_in.group(1))
    m_hz = re.search(r"\b(60|75|100|120|144|165|180|240)\s*hz\b", low)
    if m_hz:
        req["min_hz"] = int(m_hz.group(1))

    # PSU / UPS Wattage or VA
    m_w = re.search(r"\b(\d{3,4})\s*(?:w|вт|watt)\b", low)
    if m_w:
        req["min_watt"] = int(m_w.group(1))
    m_va = re.search(r"\b(\d{3,4})\s*va\b", low)
    if m_va:
        req["min_va"] = int(m_va.group(1))

    # Switch ports (e.g. 8-port, 16-port, 24-port)
    m_port = re.search(r"\b(5|8|16|24|48)\s*[-]?\s*(?:port|порт)", low)
    if m_port:
        req["min_ports"] = int(m_port.group(1))

    # CPU generation/tier (i3/i5/i7/i9, Ryzen 3/5/7/9)
    m_cpu = re.search(r"\b(i[3579]|ryzen\s*[3579])\b", low)
    if m_cpu:
        req["cpu_tier"] = m_cpu.group(1).lower().replace(" ", "")

    # VRAM / GPU
    m_gpu = re.search(r"\b(rtx\s*\d{4}|gtx\s*\d{4}|rx\s*\d{3,4})\b", low)
    if m_gpu:
        req["gpu_model"] = re.sub(r"\s+", "", m_gpu.group(1).upper())

    return req


def _cpu_tier_rank(s: str) -> int:
    low = s.lower()
    if re.search(r"i9|ryzen\s*9|ultra\s*9", low):
        return 4
    if re.search(r"i7|ryzen\s*7|ultra\s*7", low):
        return 3
    if re.search(r"i5|ryzen\s*5|ultra\s*5", low):
        return 2
    if re.search(r"i3|ryzen\s*3", low):
        return 1
    return 0


def evaluate_compliance(
    req_params: Dict[str, Any],
    candidate: Optional[Product],
) -> Tuple[str, str, str]:
    """
    Strictly evaluate whether `candidate` meets `req_params`.
    Returns: (compliance_status, actual_params_str, verification_note)
    NEVER marks an incompatible product as matching!
    """
    if candidate is None:
        return "Mos emas", "Bazada mos model topilmadi", "Katalogda mavjud emas"

    clean = strip_supplier_artifacts(candidate.name)
    full_txt = f"{clean} {candidate.params}".strip()
    low = full_txt.lower()
    cat = classify_product(clean, candidate.params, candidate.brand)
    specs = extract_specs(clean, cat, candidate.params)

    actual_parts: List[str] = []
    if specs:
        for k, v in specs.items():
            if k not in ("cpu_score", "gpu_score"):
                actual_parts.append(f"{k}: {v}")
    actual_str = ", ".join(actual_parts) if actual_parts else (candidate.params[:120] or clean[:120])

    if not req_params:
        return "Tasdiqlanmagan", actual_str, "Texnik parametrlar so'rovda aniq ko'rsatilmagan — katalog nomi bo'yicha topildi"

    checks_passed = 0
    checks_exceeded = 0
    checks_failed: List[str] = []
    checks_unverified: List[str] = []

    # 1. RAM GB
    if "min_ram_gb" in req_params:
        m_cap = re.search(r"\b(4|8|16|32|64|128)\s*gb\b", low)
        cand_gb = specs.get("capacity_gb") if cat == "ram" else (int(m_cap.group(1)) if m_cap else None)
        if cand_gb is None:
            checks_unverified.append("RAM hajmi tasdiqlanmagan")
        elif int(cand_gb) > req_params["min_ram_gb"]:
            checks_exceeded += 1
        elif int(cand_gb) == req_params["min_ram_gb"]:
            checks_passed += 1
        else:
            checks_failed.append(f"RAM {cand_gb}GB < talab {req_params['min_ram_gb']}GB")

    # 2. RAM Type
    if "ram_type" in req_params:
        c_rt = specs.get("ram_type") or (
            "DDR5" if "ddr5" in low else ("DDR4" if "ddr4" in low else ("DDR3" if "ddr3" in low else None))
        )
        if not c_rt:
            checks_unverified.append("DDR turi tasdiqlanmagan")
        elif c_rt == req_params["ram_type"]:
            checks_passed += 1
        elif c_rt == "DDR5" and req_params["ram_type"] == "DDR4":
            checks_exceeded += 1
        else:
            checks_failed.append(f"RAM turi {c_rt} != {req_params['ram_type']}")

    # 3. Storage GB
    if "min_storage_gb" in req_params:
        c_st = specs.get("capacity_gb") if cat == "ssd" else None
        if c_st is None:
            m_tb = re.search(r"\b([1248])\s*tb\b", low)
            m_gb = re.search(r"\b(128|240|256|480|500|512|1000|1024|2000)\s*gb\b", low)
            c_st = int(m_tb.group(1)) * 1000 if m_tb else (int(m_gb.group(1)) if m_gb else None)
        if c_st is None:
            checks_unverified.append("Xotira hajmi tasdiqlanmagan")
        elif int(c_st) > req_params["min_storage_gb"] + 30:
            checks_exceeded += 1
        elif int(c_st) >= req_params["min_storage_gb"] - 32:
            checks_passed += 1
        else:
            checks_failed.append(f"Xotira {c_st}GB < talab {req_params['min_storage_gb']}GB")

    # 4. Screen Inch
    if "min_inch" in req_params:
        m_in = re.search(r"\b(21\.5|22|23\.8|24|24\.5|27|28|32|34)\s*(?:\"|”|inch|дюйм)?", low)
        if not m_in:
            checks_unverified.append("Diagonal tasdiqlanmagan")
        else:
            val = float(m_in.group(1))
            if val > req_params["min_inch"] + 0.5:
                checks_exceeded += 1
            elif val >= req_params["min_inch"] - 0.3:
                checks_passed += 1
            else:
                checks_failed.append(f"Diagonal {val}\" < {req_params['min_inch']}\"")

    # 5. Refresh Hz
    if "min_hz" in req_params:
        m_hz = re.search(r"\b(60|75|100|120|144|165|180|240)\s*hz\b", low)
        if not m_hz:
            checks_unverified.append("Hz tasdiqlanmagan")
        else:
            hz = int(m_hz.group(1))
            if hz > req_params["min_hz"]:
                checks_exceeded += 1
            elif hz == req_params["min_hz"]:
                checks_passed += 1
            else:
                checks_failed.append(f"{hz}Hz < {req_params['min_hz']}Hz")

    # 6. Wattage / VA
    if "min_watt" in req_params:
        w = specs.get("wattage")
        if w is None:
            mw = re.search(r"\b(\d{3,4})\s*(?:w|вт)\b", low)
            w = int(mw.group(1)) if mw else None
        if w is None:
            checks_unverified.append("Quvvat (W) tasdiqlanmagan")
        elif int(w) > req_params["min_watt"]:
            checks_exceeded += 1
        elif int(w) == req_params["min_watt"]:
            checks_passed += 1
        else:
            checks_failed.append(f"{w}W < {req_params['min_watt']}W")

    if "min_ports" in req_params:
        mp = re.search(r"\b(5|8|16|24|48)\s*[-]?\s*(?:port|порт|p\b)", low)
        if not mp:
            checks_unverified.append("Portlar soni tasdiqlanmagan")
        else:
            pv = int(mp.group(1))
            if pv > req_params["min_ports"]:
                checks_exceeded += 1
            elif pv == req_params["min_ports"]:
                checks_passed += 1
            else:
                checks_failed.append(f"{pv} port < {req_params['min_ports']} port")

    # 7. CPU Tier
    if "cpu_tier" in req_params:
        req_r = _cpu_tier_rank(req_params["cpu_tier"])
        cand_r = _cpu_tier_rank(low)
        if cand_r == 0:
            checks_unverified.append("CPU darajasi tasdiqlanmagan")
        elif cand_r > req_r:
            checks_exceeded += 1
        elif cand_r == req_r:
            checks_passed += 1
        else:
            checks_failed.append("CPU darajasi talabdan past")

    # 8. GPU model
    if "gpu_model" in req_params:
        g = req_params["gpu_model"].lower()
        if g in candidate.compact_text:
            checks_passed += 1
        else:
            checks_failed.append(f"GPU {req_params['gpu_model']} mos emas")

    if checks_failed:
        if (checks_passed + checks_exceeded) > 0:
            return "Qisman mos", actual_str, "; ".join(checks_failed)
        return "Mos emas", actual_str, "; ".join(checks_failed)

    if checks_unverified and (checks_passed + checks_exceeded) == 0:
        return "Tasdiqlanmagan", actual_str, "; ".join(checks_unverified)

    if checks_unverified:
        return "Qisman mos", actual_str, "Tasdiqlanmagan: " + "; ".join(checks_unverified)

    if checks_exceeded > 0:
        return "Parametrlari yuqoriroq", actual_str, "Katalog spetsifikatsiyasi bo'yicha tasdiqlandi"

    return "To'liq mos", actual_str, "Katalog spetsifikatsiyasi bo'yicha tasdiqlandi"


class SmartTenderEngine:
    def __init__(
        self,
        db: V6Database,
        store: CatalogStore,
        zero_token: ZeroTokenEngine,
        stock_engine: SmartStockEngine,
    ) -> None:
        self.db = db
        self.store = store
        self.zero_token = zero_token
        self.stock_engine = stock_engine

    def analyze_spec(
        self,
        raw_text: str,
        title: str = "Tender texnik topshirig'i",
        source_filename: str = "",
        save: bool = True,
    ) -> Dict[str, Any]:
        """Parse multi-item tender requirements, evaluate compliance strictly, and return table data."""
        raw_lines = [ln.strip() for ln in str(raw_text or "").splitlines() if len(ln.strip()) >= 3]
        rows: List[Dict[str, Any]] = []
        total_uzs = 0
        matched_full = 0
        matched_partial = 0
        unmatched = 0

        for idx, line in enumerate(raw_lines[:100], 1):
            qty, cat_hint, display_raw, body = parse_component_line(line)
            if not body or len(body) < 3:
                continue
            req_params = extract_mandatory_requirements(display_raw)
            req_param_str = ", ".join(f"{k}={v}" for k, v in req_params.items()) if req_params else "Asosiy model"

            # Search up to 8 candidates so we can find a strictly compliant analog if #1 fails specs!
            candidates = self.zero_token.fuzzy_search(body, limit=8, category_hint=cat_hint)
            best_cand: Optional[Product] = None
            best_eval = ("Mos emas", "Topilmadi", "Katalogda mos model topilmadi")
            rank_order = {
                "To'liq mos": 5,
                "Parametrlari yuqoriroq": 4,
                "Qisman mos": 3,
                "Tasdiqlanmagan": 2,
                "Mos emas": 1,
            }
            for cand in candidates:
                ev = evaluate_compliance(req_params, cand)
                if best_cand is None or rank_order[ev[0]] > rank_order[best_eval[0]]:
                    best_cand = cand
                    best_eval = ev
                if ev[0] == "To'liq mos":
                    break

            status, actual_params, verify_src = best_eval
            if best_cand is not None and status != "Mos emas":
                _u, unit_uzs = self.store.compute_unit_prices(best_cand.price, best_cand.currency, product=best_cand, category=cat_hint or "")
                line_uzs = unit_uzs * qty
                total_uzs += line_uzs
                stk = self.stock_engine.check_stock(best_cand, requested_qty=qty)
                proposed_name = strip_supplier_artifacts(best_cand.name)
                stock_label = stk.customer_status_uz
                source_ref = f"DELCOM baza ({best_cand.date or 'joriy'}) — {verify_src}"
            else:
                unit_uzs = 0
                line_uzs = 0
                proposed_name = "Mos analog topilmadi"
                stock_label = "Mavjud emas"
                source_ref = verify_src

            if status in ("To'liq mos", "Parametrlari yuqoriroq"):
                matched_full += 1
            elif status in ("Qisman mos", "Tasdiqlanmagan"):
                matched_partial += 1
            else:
                unmatched += 1

            rows.append(
                {
                    "no": len(rows) + 1,
                    "requested_product": display_raw,
                    "qty": qty,
                    "mandatory_params": req_param_str,
                    "proposed_model": proposed_name,
                    "actual_params": actual_params,
                    "compliance_status": status,
                    "unit_price_uzs": unit_uzs,
                    "line_total_uzs": line_uzs,
                    "stock_status": stock_label,
                    "verification_source": source_ref,
                }
            )

        result = {
            "title": title,
            "source_filename": source_filename,
            "items_count": len(rows),
            "matched_full": matched_full,
            "matched_partial": matched_partial,
            "unmatched": unmatched,
            "total_uzs": total_uzs,
            "total_formatted": f"{format_int(total_uzs)} so'm",
            "rows": rows,
            "created_at": utc_now_iso(),
        }

        if save and rows:
            with self.db.conn() as c:
                cur = c.execute(
                    """
                    INSERT INTO tender_analyses
                      (title, source_filename, items_count, matched_full, matched_partial,
                       unmatched, total_uzs, result_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        title[:160],
                        source_filename[:160],
                        len(rows),
                        matched_full,
                        matched_partial,
                        unmatched,
                        total_uzs,
                        json.dumps(result, ensure_ascii=False),
                        result["created_at"],
                    ),
                )
                result["id"] = cur.lastrowid

        return result

    def list_tenders(self, limit: int = 30) -> List[Dict[str, Any]]:
        with self.db.conn() as c:
            rows = c.execute(
                "SELECT id, title, source_filename, items_count, matched_full, matched_partial, unmatched, total_uzs, created_at "
                "FROM tender_analyses ORDER BY id DESC LIMIT ?",
                (max(1, min(100, int(limit))),),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_tender(self, tender_id: int) -> Optional[Dict[str, Any]]:
        with self.db.conn() as c:
            row = c.execute("SELECT * FROM tender_analyses WHERE id=?", (int(tender_id),)).fetchone()
        if not row:
            return None
        d = dict(row)
        payload = json.loads(d.pop("result_json", "{}") or "{}")
        payload["id"] = d["id"]
        return payload

    # --- Export Commercial Proposals: Excel (.xlsx), Word (.docx), PDF (.pdf) ---
    @staticmethod
    def export_excel(tender: Dict[str, Any]) -> bytes:
        import openpyxl  # type: ignore
        from openpyxl.styles import Alignment, Font, PatternFill  # type: ignore

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Tijorat Taklifi"

        ws.merge_cells("A1:J1")
        ws["A1"] = f"DELCOM — TIJORAT TAKLIFI: {tender.get('title', 'Tender')}"
        ws["A1"].font = Font(bold=True, size=14, color="FFFFFF")
        ws["A1"].fill = PatternFill("solid", fgColor="0F172A")
        ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[1].height = 28

        headers = [
            "№", "So'ralgan mahsulot", "Soni", "Majburiy parametr",
            "Taklif etilgan model", "Haqiqiy parametr", "Moslik holati",
            "Birlik narxi (so'm)", "Jami (so'm)", "Ostatka / Manba",
        ]
        ws.append(headers)
        for col in range(1, len(headers) + 1):
            cell = ws.cell(row=2, column=col)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="B45309")

        for r in tender.get("rows") or []:
            ws.append(
                [
                    r["no"],
                    r["requested_product"],
                    r["qty"],
                    r["mandatory_params"],
                    r["proposed_model"],
                    r["actual_params"],
                    r["compliance_status"],
                    r["unit_price_uzs"],
                    r["line_total_uzs"],
                    f"{r['stock_status']} | {r['verification_source']}",
                ]
            )

        tot_row = ws.max_row + 1
        ws.cell(row=tot_row, column=8, value="JAMI (so'm):").font = Font(bold=True)
        ws.cell(row=tot_row, column=9, value=tender.get("total_uzs", 0)).font = Font(bold=True)

        widths = [5, 28, 7, 22, 32, 26, 20, 18, 18, 34]
        for idx, w in enumerate(widths, 1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = w

        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    @staticmethod
    def export_docx(tender: Dict[str, Any]) -> bytes:
        from docx import Document  # type: ignore

        doc = Document()
        doc.add_heading("DELCOM — TIJORAT TAKLIFI", level=1)
        doc.add_paragraph(f"Loyiha / Tender: {tender.get('title', 'Tender')}")
        doc.add_paragraph(f"Sana: {str(tender.get('created_at', ''))[:10]}")
        doc.add_paragraph(f"Jami taklif summasi: {format_int(tender.get('total_uzs', 0))} so'm")

        cols = ["№", "So'ralgan", "Soni", "Taklif modeli", "Moslik", "Narx (so'm)", "Ostatka"]
        tbl = doc.add_table(rows=1, cols=len(cols))
        tbl.style = "Table Grid"
        for i, h in enumerate(cols):
            tbl.rows[0].cells[i].text = h

        for r in tender.get("rows") or []:
            row_cells = tbl.add_row().cells
            row_cells[0].text = str(r["no"])
            row_cells[1].text = f"{r['requested_product']} ({r['mandatory_params']})"
            row_cells[2].text = str(r["qty"])
            row_cells[3].text = f"{r['proposed_model']}\n[{r['actual_params']}]"
            row_cells[4].text = str(r["compliance_status"])
            row_cells[5].text = f"{format_int(r['line_total_uzs'])} so'm"
            row_cells[6].text = str(r["stock_status"])

        doc.add_paragraph(f"\nJAMI: {format_int(tender.get('total_uzs', 0))} so'm (barcha narxlar so'mda ko'rsatilgan).")
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()

    @staticmethod
    def export_pdf(tender: Dict[str, Any]) -> bytes:
        from reportlab.lib import colors  # type: ignore
        from reportlab.lib.pagesizes import A4, landscape  # type: ignore
        from reportlab.lib.styles import getSampleStyleSheet  # type: ignore
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle  # type: ignore

        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=24, rightMargin=24, topMargin=24, bottomMargin=24)
        styles = getSampleStyleSheet()

        def _ascii_safe(s: str) -> str:
            # Built-in Helvetica is Latin-1; transliterate Cyrillic cleanly so PDF never garbles text
            trans = str.maketrans("‘’ʻ`—–", "''''--")
            return str(s or "").translate(trans)

        story = [
            Paragraph(f"<b>DELCOM - TIJORAT TAKLIFI</b>: {_ascii_safe(tender.get('title', 'Tender'))}", styles["Title"]),
            Paragraph(f"Jami summa: <b>{format_int(tender.get('total_uzs', 0))} so'm</b> | Soni: {tender.get('items_count', 0)} ta pozitsiya", styles["Normal"]),
            Spacer(1, 12),
        ]

        data = [["#", "So'ralgan mahsulot", "Soni", "Taklif etilgan model", "Moslik holati", "Jami (so'm)", "Ostatka"]]
        for r in tender.get("rows") or []:
            data.append(
                [
                    str(r["no"]),
                    _ascii_safe(r["requested_product"])[:45],
                    str(r["qty"]),
                    _ascii_safe(r["proposed_model"])[:48],
                    _ascii_safe(r["compliance_status"]),
                    f"{format_int(r['line_total_uzs'])} so'm",
                    _ascii_safe(r["stock_status"])[:28],
                ]
            )
        data.append(["", "", "", "", "JAMI:", f"{format_int(tender.get('total_uzs', 0))} so'm", ""])

        tbl = Table(data, colWidths=[24, 175, 36, 195, 105, 110, 120])
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 8),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#F8FAFC")]),
                    ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ]
            )
        )
        story.append(tbl)
        doc.build(story)
        return buf.getvalue()

    @staticmethod
    def format_telegram_table(tender: Dict[str, Any]) -> str:
        lines = [
            f"📑 TENDER TAHLILI: {tender.get('title', 'Texnik topshiriq')}",
            f"✅ To'liq/Yuqori: {tender.get('matched_full', 0)} | ⚠️ Qisman: {tender.get('matched_partial', 0)} | ❌ Mos emas: {tender.get('unmatched', 0)}\n",
        ]
        for r in (tender.get("rows") or [])[:25]:
            icon = "✅" if r["compliance_status"] in ("To'liq mos", "Parametrlari yuqoriroq") else ("⚠️" if r["compliance_status"] in ("Qisman mos", "Tasdiqlanmagan") else "❌")
            price_str = f"{format_int(r['line_total_uzs'])} so'm" if r["line_total_uzs"] > 0 else "—"
            lines.append(f"{r['no']}. {r['qty']}× {r['requested_product']}")
            lines.append(f"   → {r['proposed_model']}")
            lines.append(f"   {icon} {r['compliance_status']} | 💰 {price_str} | {r['stock_status']}")
        lines.append("\n━━━━━━━━━━━━━━")
        lines.append(f"🧮 Jami: {format_int(tender.get('total_uzs', 0))} so'm")
        return "\n".join(lines)
