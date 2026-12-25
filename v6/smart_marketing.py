"""
Smart Marketing & Professional Product Cards Generator (100% Python / Pillow, 0 AI Tokens).

Section 13 requirements:
  - White-background, crisp professional DELCOM product cards (1080x1080 PNG) generated via Python Pillow.
  - Real product images ONLY (uses real attached photo if present; NEVER fabricates fake AI product images).
  - Pre-cached in SQLite (`product_cards`) with `card_hash` & Telegram `file_id` cache so cards are never
    regenerated needlessly.
  - Generates:
      * Telegram posts (new products, promotions, discounts, weekly TOP)
      * Wholesale price list Excel (`Ulgurji prays`)
      * Illustrated Excel catalog (`Rasmli Excel katalog`)
  - Strict approval gate: Marketing posts are saved as `draft` and ONLY published to channel after explicit
    admin approval!
"""

from __future__ import annotations

import hashlib
import io
import os
import textwrap
from typing import Any, Awaitable, Callable, Dict, List, Optional

from catalog import CatalogStore, Product, format_int, strip_supplier_artifacts
from miniapp_db import classify_product, extract_specs
from v6.db import V6Database, utc_now_iso
from v6.price_monitor import unified_product_id
from v6.smart_profit import SmartProfitEngine


def _load_font(size: int, bold: bool = False):
    from PIL import ImageFont  # type: ignore

    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


class SmartMarketingEngine:
    def __init__(
        self,
        db: V6Database,
        store: CatalogStore,
        profit_engine: SmartProfitEngine,
        data_dir: str = "data",
    ) -> None:
        self.db = db
        self.store = store
        self.profit_engine = profit_engine
        self.cards_dir = os.path.join(data_dir, "cards")
        os.makedirs(self.cards_dir, exist_ok=True)

    def generate_product_card(
        self,
        product: Product,
        real_image_path: Optional[str] = None,
        badge: str = "",
        force: bool = False,
    ) -> Dict[str, Any]:
        """
        Render a crisp 1080x1080 white-background DELCOM product card PNG and cache it in SQLite.
        Never uses AI to generate fake product images.
        """
        from PIL import Image, ImageDraw  # type: ignore

        clean_name = strip_supplier_artifacts(product.name)
        pid = unified_product_id(clean_name, product.brand)
        cat = classify_product(clean_name, product.params, product.brand)
        specs = extract_specs(clean_name, cat, product.params)
        pb = self.profit_engine.calculate_price(
            product.price,
            product.currency,
            product=product,
            category=cat,
            brand=product.brand,
            usd_rate_override=self.store.usd_rate,
        )
        price_uzs = pb.retail_uzs
        has_real_img = bool(real_image_path and os.path.exists(real_image_path))
        card_sig = hashlib.sha1(
            f"{pid}|{clean_name}|{price_uzs}|{badge}|{real_image_path or ''}".encode("utf-8")
        ).hexdigest()[:16]

        # Check cache first
        if not force:
            with self.db.conn() as c:
                row = c.execute("SELECT * FROM product_cards WHERE product_id=?", (pid,)).fetchone()
            if row and row["card_hash"] == card_sig and os.path.exists(row["card_path"]):
                return {**dict(row), "cached": True}

        W, H = 1080, 1080
        img = Image.new("RGB", (W, H), (255, 255, 255))
        draw = ImageDraw.Draw(img)

        NAVY = (15, 23, 42)
        AMBER = (180, 83, 9)
        SLATE = (71, 85, 105)
        LIGHT_BG = (248, 250, 252)
        BORDER = (226, 232, 240)
        GREEN = (5, 150, 105)

        # Top header bar (DELCOM PRO brand)
        draw.rectangle([0, 0, W, 118], fill=NAVY)
        draw.rounded_rectangle([48, 28, 110, 90], radius=14, fill=AMBER)
        f_logo = _load_font(40, bold=True)
        f_brand = _load_font(34, bold=True)
        f_sub = _load_font(20, bold=False)
        draw.text((66, 36), "D", fill=(255, 255, 255), font=f_logo)
        draw.text((130, 28), "DELCOM", fill=(255, 255, 255), font=f_brand)
        draw.text((130, 70), "ORIGINAL HARDWARE • RASMIY KAFOLAT", fill=(203, 213, 225), font=f_sub)

        if badge:
            draw.rounded_rectangle([W - 230, 34, W - 48, 84], radius=24, fill=AMBER)
            draw.text((W - 205, 46), badge.upper()[:12], fill=(255, 255, 255), font=_load_font(22, bold=True))

        # Product visual zone (clean white card frame; real image if available, otherwise clean spec showcase)
        draw.rounded_rectangle([48, 148, W - 48, 570], radius=24, fill=LIGHT_BG, outline=BORDER, width=2)
        if has_real_img and real_image_path:
            try:
                photo = Image.open(real_image_path).convert("RGBA")
                photo.thumbnail((880, 380))
                px = (W - photo.width) // 2
                py = 168 + (380 - photo.height) // 2
                img.paste(photo, (px, py), photo if photo.mode == "RGBA" else None)
            except Exception:
                has_real_img = False

        if not has_real_img:
            # Clean minimalist brand & category visual placeholder (explicitly non-fabricated typography)
            cat_label = cat.upper()
            brand_label = (product.brand or "DELCOM HARDWARE").upper()
            draw.rounded_rectangle([390, 240, 690, 320], radius=18, fill=(255, 255, 255), outline=AMBER, width=3)
            draw.text((435, 260), brand_label[:16], fill=NAVY, font=_load_font(32, bold=True))
            draw.text((440, 355), f"KATEGORIYA: {cat_label}", fill=SLATE, font=_load_font(24, bold=True))
            draw.text((355, 405), f"ID: {pid}", fill=(148, 163, 184), font=_load_font(22, bold=False))

        # Product Title (wrapped cleanly)
        f_title = _load_font(38, bold=True)
        wrapped = textwrap.wrap(clean_name, width=34)[:3]
        ty = 600
        for line in wrapped:
            draw.text((54, ty), line, fill=NAVY, font=f_title)
            ty += 48

        # Specs pills
        pill_x = 54
        pill_y = max(ty + 14, 755)
        f_pill = _load_font(22, bold=True)
        spec_tags = []
        for k, v in list(specs.items())[:5]:
            if k not in ("cpu_score", "gpu_score", "has_igpu"):
                spec_tags.append(f"{k}: {v}")
        if not spec_tags and product.brand:
            spec_tags.append(f"Brend: {product.brand}")
        for tag in spec_tags[:4]:
            tw = min(280, len(tag) * 14 + 34)
            if pill_x + tw > W - 54:
                break
            draw.rounded_rectangle([pill_x, pill_y, pill_x + tw, pill_y + 44], radius=12, fill=(241, 245, 249), outline=BORDER, width=1)
            draw.text((pill_x + 14, pill_y + 9), tag[:22], fill=SLATE, font=f_pill)
            pill_x += tw + 14

        # Price box (ONLY in UZS / so'm!)
        draw.rounded_rectangle([48, 835, W - 48, 965], radius=22, fill=(255, 251, 235), outline=AMBER, width=3)
        draw.text((80, 855), "NARXI (SO'MDA):", fill=AMBER, font=_load_font(22, bold=True))
        draw.text((80, 888), f"{format_int(price_uzs)} so'm", fill=NAVY, font=_load_font(54, bold=True))

        # Availability pill
        draw.rounded_rectangle([W - 290, 875, W - 76, 928], radius=14, fill=GREEN)
        draw.text((W - 252, 888), "SOTUVDA BOR", fill=(255, 255, 255), font=_load_font(24, bold=True))

        # Footer
        draw.line([(48, 995), (W - 48, 995)], fill=BORDER, width=2)
        draw.text((54, 1015), "DELCOM — AI POWERED BUSINESS SYSTEM  |  @delcomuz", fill=SLATE, font=_load_font(22, bold=False))

        card_path = os.path.join(self.cards_dir, f"{pid}.png")
        img.save(card_path, format="PNG", optimize=True)

        now = utc_now_iso()
        with self.db.conn() as c:
            c.execute(
                """
                INSERT INTO product_cards
                  (product_id, product_name, price_uzs, card_path, card_hash, telegram_file_id, has_real_image, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, '', ?, ?, ?)
                ON CONFLICT(product_id) DO UPDATE SET
                  product_name=excluded.product_name, price_uzs=excluded.price_uzs,
                  card_path=excluded.card_path, card_hash=excluded.card_hash,
                  has_real_image=excluded.has_real_image, updated_at=excluded.updated_at,
                  telegram_file_id=CASE WHEN product_cards.card_hash != excluded.card_hash THEN '' ELSE product_cards.telegram_file_id END
                """,
                (pid, clean_name, price_uzs, card_path, card_sig, 1 if has_real_img else 0, now, now),
            )
            saved = c.execute("SELECT * FROM product_cards WHERE product_id=?", (pid,)).fetchone()
        return {**dict(saved), "cached": False}

    def set_card_file_id(self, product_id: str, telegram_file_id: str) -> None:
        with self.db.conn() as c:
            c.execute(
                "UPDATE product_cards SET telegram_file_id=?, updated_at=? WHERE product_id=?",
                (telegram_file_id, utc_now_iso(), product_id),
            )

    def list_cards(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self.db.conn() as c:
            rows = c.execute(
                "SELECT * FROM product_cards ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(300, int(limit))),),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_card(self, product_id: str) -> Optional[Dict[str, Any]]:
        with self.db.conn() as c:
            row = c.execute("SELECT * FROM product_cards WHERE product_id=?", (product_id,)).fetchone()
        return dict(row) if row else None

    def generate_batch_cards(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Pre-generate cards for top fresh products (Delcom prioritized)."""
        fresh = self.store.fresh_products()
        seen = set()
        results: List[Dict[str, Any]] = []
        for p in fresh:
            if len(results) >= limit:
                break
            clean = strip_supplier_artifacts(p.name)
            if not clean or clean.lower() in seen:
                continue
            seen.add(clean.lower())
            results.append(self.generate_product_card(p))
        return results

    # --- Marketing Drafts (Approval-Gated!) ---
    def create_telegram_post_draft(
        self,
        kind: str = "new_arrivals",
        title: str = "",
        products: Optional[List[Product]] = None,
        promo_note: str = "",
    ) -> Dict[str, Any]:
        """Generate a DELCOM-styled Telegram marketing draft (status='draft', requires admin approval)."""
        items = products if products is not None else self.store.fresh_products()[:8]
        heading_map = {
            "new_arrivals": "🔥 DELCOM — YANGI KELGAN MAHSULOTLAR!",
            "weekly_top": "🏆 DELCOM — HAFTALIK TOP MAHSULOTLAR!",
            "promo": "⚡ DELCOM — MAXSUS AKSIYA VA CHEGIRMALAR!",
            "telegram_post": "💎 DELCOM — MAHSULOT TAKLIFI",
        }
        header = title or heading_map.get(kind, "💎 DELCOM — TAKLIF")
        lines = [header, ""]
        if promo_note:
            lines.append(promo_note)
            lines.append("")

        for idx, p in enumerate(items[:10], 1):
            clean = strip_supplier_artifacts(p.name)
            pb = self.profit_engine.calculate_price(p.price, p.currency, product=p, usd_rate_override=self.store.usd_rate)
            lines.append(f"{idx}. {clean}")
            lines.append(f"   💰 {format_int(pb.retail_uzs)} so'm")

        lines.extend(
            [
                "",
                "━━━━━━━━━━━━━━",
                "✅ Barcha mahsulotlarga rasmiy kafolat",
                "🚚 Toshkent va viloyatlarga tezkor yetkazib berish",
                "📩 Buyurtma va maslahat uchun: @delcomuz",
            ]
        )
        content = "\n".join(lines)
        now = utc_now_iso()
        with self.db.conn() as c:
            cur = c.execute(
                """
                INSERT INTO marketing_drafts (kind, title, content, media_path, status, created_at)
                VALUES (?, ?, ?, '', 'draft', ?)
                """,
                (kind, header[:160], content, now),
            )
            saved = c.execute("SELECT * FROM marketing_drafts WHERE id=?", (cur.lastrowid,)).fetchone()
        return dict(saved)

    def list_drafts(self, status: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        with self.db.conn() as c:
            if status in ("draft", "approved", "published", "rejected"):
                rows = c.execute(
                    "SELECT * FROM marketing_drafts WHERE status=? ORDER BY id DESC LIMIT ?",
                    (status, max(1, min(100, int(limit)))),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM marketing_drafts ORDER BY id DESC LIMIT ?",
                    (max(1, min(100, int(limit))),),
                ).fetchall()
        return [dict(r) for r in rows]

    def approve_draft(self, draft_id: int, approved_by: str = "admin") -> Optional[Dict[str, Any]]:
        with self.db.conn() as c:
            c.execute(
                "UPDATE marketing_drafts SET status='approved', approved_by=? WHERE id=? AND status='draft'",
                (approved_by[:64], int(draft_id)),
            )
            row = c.execute("SELECT * FROM marketing_drafts WHERE id=?", (int(draft_id),)).fetchone()
        return dict(row) if row else None

    def reject_draft(self, draft_id: int) -> Optional[Dict[str, Any]]:
        with self.db.conn() as c:
            c.execute("UPDATE marketing_drafts SET status='rejected' WHERE id=?", (int(draft_id),))
            row = c.execute("SELECT * FROM marketing_drafts WHERE id=?", (int(draft_id),)).fetchone()
        return dict(row) if row else None

    async def publish_approved_draft(
        self,
        draft_id: int,
        publish_callback: Optional[Callable[[str, str], Awaitable[bool]]] = None,
    ) -> Dict[str, Any]:
        """Strictly blocks publishing unless draft.status == 'approved'."""
        with self.db.conn() as c:
            row = c.execute("SELECT * FROM marketing_drafts WHERE id=?", (int(draft_id),)).fetchone()
        if not row:
            return {"ok": False, "error": "Draft topilmadi"}
        d = dict(row)
        if d["status"] != "approved":
            return {"ok": False, "error": "Postni joylashdan oldin admin tasdig'i (approve) shart!"}
        if publish_callback is None:
            return {"ok": False, "error": "Telegram kanal ulanishi faol emas"}
        ok = await publish_callback(d["content"], d.get("media_path", ""))
        if not ok:
            return {"ok": False, "error": "Kanalga yuborishda xatolik"}
        now = utc_now_iso()
        with self.db.conn() as c:
            c.execute("UPDATE marketing_drafts SET status='published', published_at=? WHERE id=?", (now, int(draft_id)))
        return {"ok": True, "id": draft_id, "published_at": now}

    # --- Wholesale Excel Price List & Illustrated Excel Catalog ---
    def export_wholesale_excel(self, category: str = "all", limit: int = 1000) -> bytes:
        """Generate clean DELCOM wholesale price list (Ulgurji prays) strictly in so'm."""
        import openpyxl  # type: ignore
        from openpyxl.styles import Alignment, Font, PatternFill  # type: ignore

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "DELCOM Ulgurji Prays"

        ws.merge_cells("A1:F1")
        ws["A1"] = "DELCOM — ULGURJI PRAYS LIST (Barcha narxlar so'mda)"
        ws["A1"].font = Font(bold=True, size=14, color="FFFFFF")
        ws["A1"].fill = PatternFill("solid", fgColor="0F172A")
        ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[1].height = 28

        headers = ["№", "Product ID", "Kategoriya", "Mahsulot nomi", "Ulgurji narx (so'm)", "Holati"]
        ws.append(headers)
        for col in range(1, len(headers) + 1):
            c = ws.cell(row=2, column=col)
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="B45309")

        seen = set()
        idx = 0
        for p in self.store.fresh_products():
            clean = strip_supplier_artifacts(p.name)
            if not clean or clean.lower() in seen:
                continue
            cat = classify_product(clean, p.params, p.brand)
            if category != "all" and cat != category:
                continue
            seen.add(clean.lower())
            idx += 1
            if idx > limit:
                break
            pid = unified_product_id(clean, p.brand)
            pb = self.profit_engine.calculate_price(
                p.price, p.currency, product=p, category=cat, brand=p.brand,
                customer_tier="ulgurji", usd_rate_override=self.store.usd_rate,
            )
            ws.append([idx, pid, cat.upper(), clean, pb.wholesale_uzs, "Mavjud"])

        for col_idx, width in enumerate([6, 16, 14, 52, 22, 14], 1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = width

        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def export_illustrated_excel_catalog(self, limit: int = 30) -> bytes:
        """Generate illustrated Excel catalog (`Rasmli Excel katalog`) with embedded PNG product cards."""
        import openpyxl  # type: ignore
        from openpyxl.drawing.image import Image as XLImage  # type: ignore
        from openpyxl.styles import Alignment, Font, PatternFill  # type: ignore
        from PIL import Image as PILImage  # type: ignore

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "DELCOM Katalog"

        ws.merge_cells("A1:E1")
        ws["A1"] = "DELCOM — RASMLI MAHSULOTLAR KATALOGI (SO'MDA)"
        ws["A1"].font = Font(bold=True, size=14, color="FFFFFF")
        ws["A1"].fill = PatternFill("solid", fgColor="0F172A")
        ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[1].height = 28

        headers = ["№", "Kartochka", "Mahsulot nomi", "Kategoriya", "Narxi (so'm)"]
        ws.append(headers)
        for col in range(1, 6):
            c = ws.cell(row=2, column=col)
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="B45309")

        cards = self.generate_batch_cards(limit=limit)
        for idx, card in enumerate(cards, 1):
            row_num = idx + 2
            ws.row_dimensions[row_num].height = 78
            ws.cell(row=row_num, column=1, value=idx)
            ws.cell(row=row_num, column=3, value=card["product_name"])
            ws.cell(row=row_num, column=4, value=classify_product(card["product_name"]).upper())
            ws.cell(row=row_num, column=5, value=f"{format_int(card['price_uzs'])} so'm")
            if os.path.exists(card["card_path"]):
                try:
                    thumb = PILImage.open(card["card_path"]).convert("RGB")
                    thumb.thumbnail((96, 96))
                    img_buf = io.BytesIO()
                    thumb.save(img_buf, format="PNG")
                    img_buf.seek(0)
                    xl_img = XLImage(img_buf)
                    xl_img.width = 92
                    xl_img.height = 92
                    ws.add_image(xl_img, f"B{row_num}")
                except Exception:
                    pass

        for col_idx, width in enumerate([6, 16, 48, 16, 22], 1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(col_idx)].width = width

        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()
