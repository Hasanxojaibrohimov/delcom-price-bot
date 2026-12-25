"""
Smart Price Monitor & Unified Product Master (DELCOM, Age Computers, FortPro, R23).

Sections 6 & 16:
  - Unified Product ID (`PROD-XXXXXXXX`) across all 4 suppliers without duplicating
    specs, images, or cards.
  - R23 price list parser (XLSX, XLS, CSV, TXT) alongside Delcom, Age Computers, FortPro.
  - SHA-256 file hash deduplication so identical price lists are skipped instantly.
  - Incremental change detection: ONLY changed products are processed and recorded:
      * price_drop (Arzonlashgan mahsulotlar)
      * price_up (Qimmatlashgan mahsulotlar)
      * new_product (Yangi mahsulotlar)
      * out_of_stock (Ostatkasi tugagan mahsulotlar)
  - Cross-supplier analytics: cheapest supplier, price history, potential profit,
    best buying opportunities (eng foydali xarid variantlari).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from catalog import (
    SUPPLIER_PRIORITY,
    CatalogStore,
    Product,
    extract_brand,
    normalize_key,
    parse_number,
    sanitize_title,
    strip_supplier_artifacts,
)
from miniapp_db import classify_product, extract_specs
from v6.db import V6Database, utc_now_iso
from v6.smart_stock import is_date_fresh_for_stock, parse_numeric_stock


_PREFIX_STRIP_RE = re.compile(
    r"^(?:коммутатор|монитор|корпус|кулер|принтер|ноутбук|мышь|клавиатура|видеокарта|процессор|роутер|блок\s+питания|материнская\s+плата|mb)\s*[\-:–—]?\s*",
    re.I,
)


def unified_product_id(clean_name: str, brand: str = "") -> str:
    """Stable canonical Product ID shared across all suppliers for the same item."""
    stripped = _PREFIX_STRIP_RE.sub("", strip_supplier_artifacts(clean_name).strip())
    base = normalize_key(stripped or clean_name)
    digest = hashlib.sha1(base.encode("utf-8")).hexdigest()[:10].upper()
    return f"PROD-{digest}"


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def parse_r23_price_file(raw_bytes: bytes, filename: str = "r23.xlsx", file_date: str = "") -> List[Product]:
    """
    Universal parser for R23 supplier price lists (XLSX, XLS, CSV, TXT).
    Detects name, SKU/model, price (USD or UZS), and stock columns automatically.
    """
    ext = (filename.rsplit(".", 1)[-1].lower() if "." in filename else "csv")
    rows: List[List[str]] = []

    if ext == "xlsx":
        try:
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
            for ws in wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    vals = [str(v).strip() if v is not None else "" for v in row]
                    if any(vals):
                        rows.append(vals)
            wb.close()
        except Exception:
            pass
    elif ext == "xls":
        try:
            import xlrd  # type: ignore

            wb = xlrd.open_workbook(file_contents=raw_bytes)
            for sh in wb.sheets():
                for r in range(sh.nrows):
                    vals = [str(sh.cell_value(r, c)).strip() for c in range(sh.ncols)]
                    if any(vals):
                        rows.append(vals)
        except Exception:
            pass
    else:
        for enc in ("utf-8-sig", "cp1251", "latin-1"):
            try:
                text = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = raw_bytes.decode("utf-8", errors="replace")
        delim = ";" if text.count(";") > text.count(",") else ("," if text.count(",") > text.count("\t") else "\t")
        for r in csv.reader(io.StringIO(text), delimiter=delim):
            vals = [c.strip() for c in r]
            if any(vals):
                rows.append(vals)

    if not rows:
        return []

    # Auto-detect header row and column indices
    name_idx, price_idx, stock_idx, sku_idx = 0, -1, -1, -1
    start_row = 0
    for idx, r in enumerate(rows[:15]):
        low = [c.lower() for c in r]
        joined = " ".join(low)
        if any(k in joined for k in ("наименование", "товар", "product", "name", "nomi", "модель")):
            start_row = idx + 1
            for ci, col in enumerate(low):
                if any(k in col for k in ("наименование", "товар", "product", "name", "nomi")):
                    name_idx = ci
                elif any(k in col for k in ("цена", "price", "narx", "usd", "сум", "uzs", "опт")):
                    if price_idx == -1:
                        price_idx = ci
                elif any(k in col for k in ("остаток", "кол", "qty", "stock", "sklad", "наличи")):
                    stock_idx = ci
                elif any(k in col for k in ("артикул", "код", "sku", "part", "модель")):
                    if sku_idx == -1 and ci != name_idx:
                        sku_idx = ci
            break

    products: List[Product] = []
    for row in rows[start_row:]:
        if len(row) <= name_idx:
            continue
        raw_name = sanitize_title(row[name_idx])
        if len(raw_name) < 3 or raw_name.lower() in ("наименование", "итого", "total"):
            continue

        # Locate price value
        price = 0.0
        currency = "USD"
        if 0 <= price_idx < len(row):
            cell = row[price_idx]
            price = parse_number(cell)
            if re.search(r"(so'?m|сум|uzs)", cell, re.I) or price >= 10000:
                currency = "UZS"
        else:
            # Scan right-side columns for numeric price
            for cell in reversed(row[name_idx + 1 :]):
                p = parse_number(cell)
                if p > 0:
                    price = p
                    if re.search(r"(so'?m|сум|uzs)", cell, re.I) or p >= 10000:
                        currency = "UZS"
                    break

        if price <= 0:
            continue

        stock_str = "Bor"
        if 0 <= stock_idx < len(row) and row[stock_idx]:
            stock_str = row[stock_idx].strip()
            num = parse_numeric_stock(stock_str)
            if num is not None and num <= 0:
                continue

        sku = row[sku_idx].strip() if 0 <= sku_idx < len(row) and row[sku_idx] else f"R23-{len(products) + 1}"
        products.append(
            Product(
                sku=sku,
                name=raw_name,
                brand=extract_brand(raw_name),
                model=sku if not sku.startswith("R23-") else raw_name,
                params="",
                price=price,
                currency=currency,
                stock=stock_str,
                source="R23",
                price_type="So'm" if currency == "UZS" else "Opt",
                date=file_date,
                source_url=f"R23: {filename}",
            )
        )
    return products


class SmartPriceMonitor:
    """
    Syncs supplier inventories into unified_products & supplier_offers,
    tracks SHA-256 upload hashes, computes incremental price/stock diffs,
    and builds cross-supplier best-buy & profit analytics.
    """

    def __init__(self, db: V6Database, store: CatalogStore) -> None:
        self.db = db
        self.store = store

    def is_duplicate_file(self, supplier: str, raw_bytes: bytes) -> Optional[Dict[str, Any]]:
        fhash = sha256_bytes(raw_bytes)
        with self.db.conn() as c:
            row = c.execute(
                "SELECT * FROM price_uploads WHERE supplier=? AND file_hash=? ORDER BY id DESC LIMIT 1",
                (supplier, fhash),
            ).fetchone()
        return dict(row) if row else None

    def ingest_supplier_snapshot(
        self,
        supplier: str,
        products: List[Product],
        filename: str = "",
        raw_bytes: Optional[bytes] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """
        Incrementally ingest a supplier's products into Unified DB.
        Skips processing if file hash matches a previous upload (unless force=True).
        Records ONLY changed/new/out-of-stock products in price_history!
        """
        fhash = (
            sha256_bytes(raw_bytes)
            if raw_bytes is not None
            else sha256_bytes(
                "|".join(f"{p.sku}:{p.name}:{p.price}:{p.currency}:{p.stock}" for p in products).encode("utf-8")
            )
        )

        if not force:
            dup = self.is_duplicate_file(supplier, raw_bytes) if raw_bytes is not None else None
            if dup is None:
                with self.db.conn() as c:
                    row = c.execute(
                        "SELECT * FROM price_uploads WHERE supplier=? AND file_hash=? ORDER BY id DESC LIMIT 1",
                        (supplier, fhash),
                    ).fetchone()
                    dup = dict(row) if row else None
            if dup is not None:
                return {
                    "ok": True,
                    "duplicate": True,
                    "supplier": supplier,
                    "file_hash": fhash,
                    "message": "Takroriy prays aniqlandi (fayl hash bir xil) — qayta ishlanmadi.",
                    "previous_upload": dup,
                }

        now = utc_now_iso()
        usd_rate = float(self.store.usd_rate or 12250.0)

        stats = {
            "items_total": len(products),
            "items_new": 0,
            "items_changed": 0,
            "items_dropped": 0,
            "items_increased": 0,
            "items_out_of_stock": 0,
            "items_unchanged": 0,
        }

        with self.db.conn() as c:
            prev_rows = c.execute(
                "SELECT product_id, sku, raw_name, cost_uzs, stock_raw, is_active FROM supplier_offers WHERE supplier=?",
                (supplier,),
            ).fetchall()
            prev_map: Dict[Tuple[str, str], Dict[str, Any]] = {
                (r["product_id"], r["sku"]): dict(r) for r in prev_rows
            }
            seen_keys = set()

            for p in products:
                if p.price <= 0:
                    continue
                clean_name = strip_supplier_artifacts(p.name)
                if not clean_name:
                    continue
                pid = unified_product_id(clean_name, p.brand)
                ckey = normalize_key(clean_name)
                cost_uzs = int(round(p.price)) if p.currency.upper() == "UZS" else int(round(p.price * usd_rate))
                stock_qty = parse_numeric_stock(p.stock)
                stock_conf = 1 if (stock_qty is not None and is_date_fresh_for_stock(p.date)) else 0
                offer_key = (pid, p.sku)
                seen_keys.add(offer_key)

                # Upsert Unified Product Master (never duplicate specs/image for existing canonical_key)
                cat = classify_product(clean_name, p.params, p.brand)
                specs = extract_specs(clean_name, cat, p.params)
                c.execute(
                    """
                    INSERT INTO unified_products
                      (product_id, canonical_key, name, brand, category, specs_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(product_id) DO UPDATE SET
                      updated_at=excluded.updated_at
                    """,
                    (
                        pid,
                        ckey,
                        clean_name,
                        p.brand or extract_brand(clean_name),
                        cat,
                        json.dumps(specs, ensure_ascii=False),
                        now,
                        now,
                    ),
                )

                prev = prev_map.get(offer_key)
                if prev is None:
                    # Brand new product from this supplier
                    stats["items_new"] += 1
                    c.execute(
                        """
                        INSERT INTO supplier_offers
                          (product_id, supplier, sku, raw_name, cost_price, currency, cost_uzs,
                           stock_raw, stock_qty, stock_confirmed, price_date, source_url, is_active, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                        ON CONFLICT(product_id, supplier, sku) DO UPDATE SET
                          raw_name=excluded.raw_name, cost_price=excluded.cost_price, currency=excluded.currency,
                          cost_uzs=excluded.cost_uzs, stock_raw=excluded.stock_raw, stock_qty=excluded.stock_qty,
                          stock_confirmed=excluded.stock_confirmed, price_date=excluded.price_date,
                          is_active=1, updated_at=excluded.updated_at
                        """,
                        (
                            pid, supplier, p.sku, p.name, p.price, p.currency.upper(), cost_uzs,
                            str(p.stock), stock_qty, stock_conf, p.date, p.source_url, now,
                        ),
                    )
                    if prev_map:
                        # Only log new_product history if supplier already had a baseline snapshot
                        c.execute(
                            """
                            INSERT INTO price_history
                              (product_id, product_name, supplier, change_type, old_cost_uzs, new_cost_uzs,
                               old_stock, new_stock, delta_uzs, delta_pct, recorded_at)
                            VALUES (?, ?, ?, 'new_product', 0, ?, '', ?, ?, 0.0, ?)
                            """,
                            (pid, clean_name, supplier, cost_uzs, str(p.stock), cost_uzs, now),
                        )
                else:
                    old_cost = int(prev["cost_uzs"])
                    old_stock = str(prev["stock_raw"])
                    was_active = int(prev["is_active"])
                    delta = cost_uzs - old_cost
                    pct = round((delta / old_cost * 100.0), 2) if old_cost > 0 else 0.0

                    # Skip DB write if completely unchanged!
                    if was_active == 1 and abs(delta) < 1000 and old_stock == str(p.stock):
                        stats["items_unchanged"] += 1
                        continue

                    stats["items_changed"] += 1
                    c.execute(
                        """
                        UPDATE supplier_offers
                        SET raw_name=?, cost_price=?, currency=?, cost_uzs=?, stock_raw=?,
                            stock_qty=?, stock_confirmed=?, price_date=?, is_active=1, updated_at=?
                        WHERE product_id=? AND supplier=? AND sku=?
                        """,
                        (
                            p.name, p.price, p.currency.upper(), cost_uzs, str(p.stock),
                            stock_qty, stock_conf, p.date, now, pid, supplier, p.sku,
                        ),
                    )
                    if was_active == 0:
                        c.execute(
                            """
                            INSERT INTO price_history
                              (product_id, product_name, supplier, change_type, old_cost_uzs, new_cost_uzs,
                               old_stock, new_stock, delta_uzs, delta_pct, recorded_at)
                            VALUES (?, ?, ?, 'restocked', ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (pid, clean_name, supplier, old_cost, cost_uzs, old_stock, str(p.stock), delta, pct, now),
                        )
                    elif delta <= -1000:
                        stats["items_dropped"] += 1
                        c.execute(
                            """
                            INSERT INTO price_history
                              (product_id, product_name, supplier, change_type, old_cost_uzs, new_cost_uzs,
                               old_stock, new_stock, delta_uzs, delta_pct, recorded_at)
                            VALUES (?, ?, ?, 'price_drop', ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (pid, clean_name, supplier, old_cost, cost_uzs, old_stock, str(p.stock), delta, pct, now),
                        )
                    elif delta >= 1000:
                        stats["items_increased"] += 1
                        c.execute(
                            """
                            INSERT INTO price_history
                              (product_id, product_name, supplier, change_type, old_cost_uzs, new_cost_uzs,
                               old_stock, new_stock, delta_uzs, delta_pct, recorded_at)
                            VALUES (?, ?, ?, 'price_up', ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (pid, clean_name, supplier, old_cost, cost_uzs, old_stock, str(p.stock), delta, pct, now),
                        )

            # Detect items that disappeared (out of stock!)
            for (pid, sku), prev in prev_map.items():
                if (pid, sku) not in seen_keys and int(prev["is_active"]) == 1:
                    stats["items_out_of_stock"] += 1
                    c.execute(
                        "UPDATE supplier_offers SET is_active=0, stock_raw='0', stock_qty=0, updated_at=? WHERE product_id=? AND supplier=? AND sku=?",
                        (now, pid, supplier, sku),
                    )
                    c.execute(
                        """
                        INSERT INTO price_history
                          (product_id, product_name, supplier, change_type, old_cost_uzs, new_cost_uzs,
                           old_stock, new_stock, delta_uzs, delta_pct, recorded_at)
                        VALUES (?, ?, ?, 'out_of_stock', ?, 0, ?, '0', 0, 0.0, ?)
                        """,
                        (pid, strip_supplier_artifacts(prev["raw_name"]), supplier, int(prev["cost_uzs"]), str(prev["stock_raw"]), now),
                    )

            c.execute(
                """
                INSERT INTO price_uploads
                  (supplier, filename, file_hash, items_total, items_new, items_changed,
                   items_dropped, items_increased, items_out_of_stock, uploaded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    supplier, filename, fhash, stats["items_total"], stats["items_new"],
                    stats["items_changed"], stats["items_dropped"], stats["items_increased"],
                    stats["items_out_of_stock"], now,
                ),
            )

        return {"ok": True, "duplicate": False, "supplier": supplier, "file_hash": fhash, **stats}

    def sync_from_catalog_store(self) -> Dict[str, Any]:
        """Mirror all 4 suppliers from CatalogStore into Unified DB incrementally."""
        mapping = {
            "Delcom": self.store.by_source.get("delcom", []),
            "Age Computers": self.store.by_source.get("age_xlsx", []) + self.store.by_source.get("age_tg", []),
            "FortPro": self.store.by_source.get("fortpro", []),
            "R23": self.store.by_source.get("r23", []),
        }
        results = {}
        for sup, items in mapping.items():
            if items:
                results[sup] = self.ingest_supplier_snapshot(sup, items, filename=f"sync_{sup.lower()}")
        return results

    def get_monitor_dashboard(self, limit: int = 50) -> Dict[str, Any]:
        """Return complete Smart Price Monitor analytics for DELCOM PRO Admin Panel."""
        lim = max(1, min(200, int(limit)))
        with self.db.conn() as c:
            drops = [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM price_history WHERE change_type='price_drop' ORDER BY id DESC LIMIT ?", (lim,)
                ).fetchall()
            ]
            increases = [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM price_history WHERE change_type='price_up' ORDER BY id DESC LIMIT ?", (lim,)
                ).fetchall()
            ]
            new_prods = [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM price_history WHERE change_type='new_product' ORDER BY id DESC LIMIT ?", (lim,)
                ).fetchall()
            ]
            out_of_stock = [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM price_history WHERE change_type='out_of_stock' ORDER BY id DESC LIMIT ?", (lim,)
                ).fetchall()
            ]
            uploads = [
                dict(r)
                for r in c.execute("SELECT * FROM price_uploads ORDER BY id DESC LIMIT 20").fetchall()
            ]
            # Cross-supplier comparison: products offered by >= 2 suppliers -> best buy & spread profit!
            multi_rows = c.execute(
                """
                SELECT u.product_id, u.name, u.brand, u.category,
                       COUNT(DISTINCT o.supplier) AS sup_count,
                       MIN(o.cost_uzs) AS min_cost_uzs,
                       MAX(o.cost_uzs) AS max_cost_uzs
                FROM unified_products u
                JOIN supplier_offers o ON o.product_id = u.product_id AND o.is_active = 1
                GROUP BY u.product_id
                HAVING sup_count >= 2
                ORDER BY (max_cost_uzs - min_cost_uzs) DESC
                LIMIT ?
                """,
                (lim,),
            ).fetchall()

            best_buys: List[Dict[str, Any]] = []
            for mr in multi_rows:
                offers = [
                    dict(o)
                    for o in c.execute(
                        "SELECT supplier, cost_uzs, stock_raw, price_date FROM supplier_offers WHERE product_id=? AND is_active=1 ORDER BY cost_uzs ASC",
                        (mr["product_id"],),
                    ).fetchall()
                ]
                cheapest = offers[0] if offers else {}
                spread = int(mr["max_cost_uzs"]) - int(mr["min_cost_uzs"])
                best_buys.append(
                    {
                        "product_id": mr["product_id"],
                        "name": mr["name"],
                        "brand": mr["brand"],
                        "category": mr["category"],
                        "cheapest_supplier": cheapest.get("supplier", ""),
                        "min_cost_uzs": int(mr["min_cost_uzs"]),
                        "max_cost_uzs": int(mr["max_cost_uzs"]),
                        "spread_savings_uzs": spread,
                        "potential_profit_uzs": int(round(int(mr["min_cost_uzs"]) * (self.store.markup_percent / 100.0))) + spread,
                        "offers": offers,
                    }
                )

            supplier_stats = [
                dict(r)
                for r in c.execute(
                    """
                    SELECT supplier,
                           COUNT(*) AS active_offers,
                           COUNT(DISTINCT product_id) AS unique_products,
                           MAX(price_date) AS latest_date,
                           MAX(updated_at) AS last_updated
                    FROM supplier_offers WHERE is_active=1
                    GROUP BY supplier
                    """
                ).fetchall()
            ]
            total_unified = c.execute("SELECT COUNT(*) FROM unified_products").fetchone()[0]

        return {
            "total_unified_products": int(total_unified),
            "suppliers": supplier_stats,
            "price_drops": drops,
            "price_increases": increases,
            "new_products": new_prods,
            "out_of_stock": out_of_stock,
            "best_buys": best_buys,
            "recent_uploads": uploads,
        }
