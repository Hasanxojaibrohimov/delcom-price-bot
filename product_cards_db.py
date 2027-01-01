"""
AIDelcom V5 — Persistent Product Cards Database, Deduplication & Telegram File ID Cache.

Stores all unique canonical products across Delcom, Age Computers, FortPro, and R23
in a persistent SQLite database (WAL mode) under DATA_DIR (/app/data on Railway).

Guarantees:
  - Identical products across multiple suppliers share ONE verified card.
  - Price & stock updates NEVER regenerate existing cards.
  - Telegram file_id (Bot API & Telethon media cache) persists across restarts.
  - Image SHA-256 hash detects duplicates across distinct models and raises admin warnings.
  - Tracks zero-token searches, response latency, cache hits, and storage/traffic savings.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from catalog import CatalogStore, Product, SUPPLIER_PRIORITY
from specs_extractor import build_product_signature


_KR8520D = "A4Tech KR-8520D Black Keyboard & Mouse"


def _is_black_8520d(name: str, brand: str) -> bool:
    compact = re.sub(r"[\W_]+", "", (name or "").lower())
    return bool(
        (compact.startswith("a4") or (brand or "").lower() in {"a4", "a4tech"})
        and re.fullmatch(r"(?:a4(?:tech)?)?(?:нбр)?kr8520d(?:kr85op620d)?black(?:keyboardmouse)?", compact)
    )


def _card_signature(product: Product):
    if _is_black_8520d(product.name, product.brand):
        return build_product_signature(_KR8520D, params=product.params, brand_hint="A4Tech")
    return build_product_signature(product.name, params=product.params, brand_hint=product.brand)


def _price_time(value: str) -> datetime:
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return datetime.min
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


class ProductCardsDB:
    def __init__(self, db_path: str, cards_dir: str) -> None:
        self.db_path = db_path
        self.cards_dir = cards_dir
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        os.makedirs(cards_dir, exist_ok=True)
        self._init_schema()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS photo_retry (
                    product_id TEXT PRIMARY KEY, attempted_at INTEGER NOT NULL, attempts INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS product_cards (
                    product_id TEXT PRIMARY KEY,
                    canonical_key TEXT UNIQUE NOT NULL,
                    brand TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    display_name TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'other',
                    category_label TEXT NOT NULL DEFAULT '',
                    color TEXT NOT NULL DEFAULT '',
                    model_tokens_json TEXT NOT NULL DEFAULT '[]',
                    specs_json TEXT NOT NULL DEFAULT '[]',
                    full_specs_json TEXT NOT NULL DEFAULT '[]',
                    original_image_url TEXT NOT NULL DEFAULT '',
                    image_source TEXT NOT NULL DEFAULT 'none',
                    tg_source_channel TEXT NOT NULL DEFAULT '',
                    tg_source_msg_id INTEGER DEFAULT NULL,
                    image_sha256 TEXT NOT NULL DEFAULT '',
                    card_path TEXT NOT NULL DEFAULT '',
                    card_sha256 TEXT NOT NULL DEFAULT '',
                    card_size_bytes INTEGER NOT NULL DEFAULT 0,
                    telegram_file_id TEXT NOT NULL DEFAULT '',
                    telethon_file_id TEXT NOT NULL DEFAULT '',
                    telethon_cache_peer TEXT NOT NULL DEFAULT '',
                    telethon_cache_msg_id INTEGER DEFAULT NULL,
                    price_uzs INTEGER NOT NULL DEFAULT 0,
                    price_usd REAL NOT NULL DEFAULT 0,
                    stock_status TEXT NOT NULL DEFAULT 'Mavjud',
                    stock_qty TEXT NOT NULL DEFAULT '',
                    in_stock INTEGER NOT NULL DEFAULT 1,
                    supplier TEXT NOT NULL DEFAULT '',
                    suppliers_json TEXT NOT NULL DEFAULT '[]',
                    image_verified TEXT NOT NULL DEFAULT 'pending',
                    verification_score REAL NOT NULL DEFAULT 0.0,
                    verification_notes TEXT NOT NULL DEFAULT '',
                    mismatch_warning TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_cards_verified ON product_cards(image_verified);
                CREATE INDEX IF NOT EXISTS idx_cards_sha ON product_cards(image_sha256);
                CREATE INDEX IF NOT EXISTS idx_cards_category ON product_cards(category);
                CREATE INDEX IF NOT EXISTS idx_cards_brand ON product_cards(brand);

                CREATE TABLE IF NOT EXISTS v5_metrics (
                    metric_key TEXT PRIMARY KEY,
                    metric_val REAL NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS search_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    query TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    product_id TEXT NOT NULL DEFAULT '',
                    tokens_used INTEGER NOT NULL DEFAULT 0,
                    latency_ms REAL NOT NULL DEFAULT 0,
                    file_id_hit INTEGER NOT NULL DEFAULT 0,
                    bytes_saved INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS tg_channel_photos (
                    channel TEXT NOT NULL,
                    msg_id INTEGER NOT NULL,
                    caption TEXT NOT NULL DEFAULT '',
                    image_url TEXT NOT NULL DEFAULT '',
                    brand TEXT NOT NULL DEFAULT '',
                    model_tokens_json TEXT NOT NULL DEFAULT '[]',
                    color TEXT NOT NULL DEFAULT '',
                    post_date TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (channel, msg_id)
                );
                """
            )
            # Ensure base counters exist
            for k in (
                "zero_token_queries",
                "ai_token_queries",
                "ai_tokens_total",
                "file_id_cache_hits",
                "file_id_uploads",
                "bytes_saved_total",
                "latency_ms_sum",
                "latency_count",
            ):
                conn.execute(
                    "INSERT OR IGNORE INTO v5_metrics(metric_key, metric_val) VALUES (?, 0)",
                    (k,),
                )

    # ------------------------------------------------------------------
    # Sync from CatalogStore (Delcom, Age Computers, FortPro, R23)
    # ------------------------------------------------------------------
    def sync_from_catalog(self, store: CatalogStore) -> Dict[str, int]:
        """
        Incrementally synchronize all unique canonical products from CatalogStore:
          - New canonical products are inserted with image_verified='pending'.
          - Existing products get ONLY live price_uzs, price_usd, stock_status,
            suppliers_json, updated_at updated — existing cards & file_ids stay untouched!
          - Identical products across Delcom / Age / FortPro / R23 merge into ONE card
            and use the latest dated price among available offers.
        """
        from catalog import TASHKENT_TZ, is_delcom_priority_case_cooler, is_in_stock

        now = _utc_now()
        now_tz = datetime.now(TASHKENT_TZ)
        grouped: Dict[str, Dict[str, Any]] = {}
        unconfirmed_stock_words = {"aniqlashtiriladi", "под заказ", "уточняйте", "noma'lum", "unknown"}

        for p in store.all_products():
            if p.price <= 0:
                continue
            sig = _card_signature(p)
            sell_usd, sell_uzs = store.compute_unit_prices(p.price, p.currency, product=p)
            delcom_cc_prio = is_delcom_priority_case_cooler(p)
            dt = store._parse_date(p.date)
            is_fresh = True
            if dt is not None:
                max_days = (
                    max(store.stale_max_days, store.delcom_catalog_max_days)
                    if p.source.lower() == "delcom"
                    else store.stale_max_days
                )
                if (now_tz - dt).days > max_days:
                    is_fresh = False
            stock_qty = str(p.stock or "").strip()
            stock_low = stock_qty.lower()
            is_unconfirmed_only = stock_low in unconfirmed_stock_words
            in_stock = is_fresh and is_in_stock(p.stock) and not is_unconfirmed_only
            stock_confirmed = in_stock and stock_qty.isdigit() and int(stock_qty) > 0
            stock_status = self._format_stock_status(stock_qty, in_stock)

            price_time = _price_time(p.date) if is_fresh else ""
            existing = grouped.get(sig.canonical_key)
            if existing is None:
                grouped[sig.canonical_key] = {
                    "sig": sig,
                    "price_time": price_time,
                    "is_fresh": is_fresh,
                    "stock_confirmed": stock_confirmed,
                    "delcom_cc_prio": delcom_cc_prio,
                    "price_uzs": sell_uzs,
                    "price_usd": sell_usd,
                    "stock_status": stock_status,
                    "stock_qty": stock_qty if in_stock else "0",
                    "in_stock": in_stock,
                    "supplier": p.source,
                    "suppliers": [p.source],
                    "best_uzs": sell_uzs,
                }
            else:
                if p.source not in existing["suppliers"]:
                    existing["suppliers"].append(p.source)
                better = False
                if in_stock and not existing["in_stock"]:
                    better = True
                elif in_stock == existing["in_stock"]:
                    if is_fresh and not existing["is_fresh"]:
                        better = True
                    elif is_fresh == existing["is_fresh"]:
                        if price_time != existing["price_time"]:
                            better = price_time > existing["price_time"]
                        elif delcom_cc_prio and not existing["delcom_cc_prio"]:
                            better = True
                        elif delcom_cc_prio == existing["delcom_cc_prio"]:
                            if sell_uzs < existing["best_uzs"]:
                                better = True
                            elif sell_uzs == existing["best_uzs"] and stock_confirmed and not existing["stock_confirmed"]:
                                better = True
                if better:
                    existing["price_time"] = price_time
                    existing["is_fresh"] = is_fresh
                    existing["stock_confirmed"] = stock_confirmed
                    existing["delcom_cc_prio"] = delcom_cc_prio
                    existing["price_uzs"] = sell_uzs
                    existing["price_usd"] = sell_usd
                    existing["stock_status"] = stock_status
                    existing["stock_qty"] = stock_qty if in_stock else "0"
                    existing["in_stock"] = in_stock
                    existing["supplier"] = p.source
                    existing["best_uzs"] = sell_uzs
                    if len(sig.short_specs) > len(existing["sig"].short_specs):
                        existing["sig"] = sig

        new_count = 0
        updated_count = 0
        categories_fixed = 0
        cards_invalidated = 0
        with self._conn() as conn:
            existing_rows = {
                row["canonical_key"]: dict(row)
                for row in conn.execute(
                    "SELECT product_id, canonical_key, display_name, category, category_label, "
                    "specs_json, full_specs_json, card_path, image_verified, original_image_url "
                    "FROM product_cards"
                ).fetchall()
            }
            for ckey, entry in grouped.items():
                sig = entry["sig"]
                suppliers_json = json.dumps(entry["suppliers"], ensure_ascii=False)
                specs_json = json.dumps(sig.short_specs, ensure_ascii=False)
                full_specs_json = json.dumps(sig.full_specs, ensure_ascii=False)
                tokens_json = json.dumps(sig.model_tokens, ensure_ascii=False)
                if ckey not in existing_rows:
                    conn.execute(
                        """
                        INSERT INTO product_cards (
                            product_id, canonical_key, brand, model, display_name,
                            category, category_label, color, model_tokens_json,
                            specs_json, full_specs_json,
                            price_uzs, price_usd, stock_status, stock_qty, in_stock,
                            supplier, suppliers_json, image_verified, updated_at, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                        """,
                        (
                            sig.canonical_id,
                            ckey,
                            sig.brand,
                            sig.model,
                            sig.display_name,
                            sig.category,
                            sig.category_label,
                            sig.color,
                            tokens_json,
                            specs_json,
                            full_specs_json,
                            int(entry["price_uzs"]),
                            float(entry["price_usd"]),
                            entry["stock_status"],
                            entry["stock_qty"],
                            1 if entry["in_stock"] else 0,
                            entry["supplier"],
                            suppliers_json,
                            now,
                            now,
                        ),
                    )
                    new_count += 1
                else:
                    prev = existing_rows[ckey]
                    cat_changed = (
                        prev.get("category") != sig.category
                        or prev.get("category_label") != sig.category_label
                    )
                    old_specs_str = str(prev.get("specs_json") or "")
                    specs_changed = (
                        old_specs_str != specs_json
                        or "Rasmiy kafolat bilan" in old_specs_str
                        or "Kategoriya:" in old_specs_str
                    )
                    if cat_changed:
                        categories_fixed += 1

                    # Invalidate baked-in card image & Telegram file_id cache ONLY when category or specs changed
                    # (Normal live price/stock updates NEVER touch verified cards or cached Telegram file_ids!)
                    needs_card_rebuild = (cat_changed or specs_changed) and prev.get("image_verified") in ("verified", "admin_approved")
                    if needs_card_rebuild:
                        old_cpath = str(prev.get("card_path") or "")
                        if old_cpath and os.path.exists(old_cpath):
                            try:
                                os.remove(old_cpath)
                            except OSError:
                                pass
                        keep_orig_url = "" if (cat_changed and sig.category == "monitor") else str(prev.get("original_image_url") or "")
                        conn.execute(
                            """
                            UPDATE product_cards SET
                                display_name = ?,
                                model = ?,
                                category = ?,
                                category_label = ?,
                                model_tokens_json = ?,
                                specs_json = ?,
                                full_specs_json = ?,
                                original_image_url = ?,
                                card_path = '',
                                card_sha256 = '',
                                card_size_bytes = 0,
                                telegram_file_id = '',
                                telethon_file_id = '',
                                telethon_cache_peer = '',
                                telethon_cache_msg_id = NULL,
                                image_verified = 'pending',
                                mismatch_warning = '',
                                price_uzs = ?,
                                price_usd = ?,
                                stock_status = ?,
                                stock_qty = ?,
                                in_stock = ?,
                                supplier = ?,
                                suppliers_json = ?,
                                updated_at = ?
                            WHERE canonical_key = ?
                            """,
                            (
                                sig.display_name,
                                sig.model,
                                sig.category,
                                sig.category_label,
                                tokens_json,
                                specs_json,
                                full_specs_json,
                                keep_orig_url,
                                int(entry["price_uzs"]),
                                float(entry["price_usd"]),
                                entry["stock_status"],
                                entry["stock_qty"],
                                1 if entry["in_stock"] else 0,
                                entry["supplier"],
                                suppliers_json,
                                now,
                                ckey,
                            ),
                        )
                        cards_invalidated += 1
                    else:
                        conn.execute(
                            """
                            UPDATE product_cards SET
                                display_name = ?,
                                model = ?,
                                category = ?,
                                category_label = ?,
                                model_tokens_json = ?,
                                specs_json = ?,
                                full_specs_json = ?,
                                price_uzs = ?,
                                price_usd = ?,
                                stock_status = ?,
                                stock_qty = ?,
                                in_stock = ?,
                                supplier = ?,
                                suppliers_json = ?,
                                updated_at = ?
                            WHERE canonical_key = ?
                            """,
                            (
                                sig.display_name,
                                sig.model,
                                sig.category,
                                sig.category_label,
                                tokens_json,
                                specs_json,
                                full_specs_json,
                                int(entry["price_uzs"]),
                                float(entry["price_usd"]),
                                entry["stock_status"],
                                entry["stock_qty"],
                                1 if entry["in_stock"] else 0,
                                entry["supplier"],
                                suppliers_json,
                                now,
                                ckey,
                            ),
                        )
                    updated_count += 1

            # Re-audit any remaining historical/out-of-stock rows not in current snapshot
            if grouped:
                missing_keys = [k for k in existing_rows.keys() if k not in grouped]
                for mk in missing_keys:
                    prev = existing_rows[mk]
                    sig_old = build_product_signature(prev.get("display_name") or "", brand_hint=prev.get("brand") or "")
                    old_specs_str = str(prev.get("specs_json") or "")
                    new_specs_str = json.dumps(sig_old.short_specs, ensure_ascii=False)
                    new_full_str = json.dumps(sig_old.full_specs, ensure_ascii=False)
                    if prev.get("category") != sig_old.category or old_specs_str != new_specs_str:
                        categories_fixed += 1 if prev.get("category") != sig_old.category else 0
                        conn.execute(
                            """
                            UPDATE product_cards SET
                                category = ?, category_label = ?, specs_json = ?, full_specs_json = ?,
                                in_stock = 0, stock_status = 'Hozirda mavjud emas', updated_at = ?
                            WHERE canonical_key = ?
                            """,
                            (sig_old.category, sig_old.category_label, new_specs_str, new_full_str, now, mk),
                        )
                    else:
                        conn.execute(
                            "UPDATE product_cards SET in_stock = 0, stock_status = 'Hozirda mavjud emas', updated_at = ? WHERE canonical_key = ? AND in_stock = 1",
                            (now, mk),
                        )

        return {
            "unique_total": len(grouped),
            "new_queued": new_count,
            "updated": updated_count,
            "categories_fixed": categories_fixed,
            "cards_invalidated": cards_invalidated,
        }

    def reaudit_all_cards(self) -> Dict[str, int]:
        """
        Re-verify category, specs, and unconfirmed availability across ALL rows currently stored
        in product_cards SQLite (0 AI tokens). Invalidates stale rendered cards and Telegram file_ids
        whose category or specs changed so they are rebuilt cleanly.
        """
        now = _utc_now()
        checked = 0
        categories_fixed = 0
        cards_invalidated = 0
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM product_cards").fetchall()
            for r in rows:
                checked += 1
                prev = dict(r)
                sig = build_product_signature(prev.get("display_name") or "", brand_hint=prev.get("brand") or "")
                new_specs_json = json.dumps(sig.short_specs, ensure_ascii=False)
                new_full_json = json.dumps(sig.full_specs, ensure_ascii=False)
                new_tokens_json = json.dumps(sig.model_tokens, ensure_ascii=False)
                new_stock_status = self._format_stock_status(str(prev.get("stock_qty") or "").strip(), bool(prev.get("in_stock", 1)))

                cat_changed = (
                    prev.get("category") != sig.category
                    or prev.get("category_label") != sig.category_label
                )
                old_specs_str = str(prev.get("specs_json") or "")
                specs_changed = (
                    old_specs_str != new_specs_json
                    or "Rasmiy kafolat bilan" in old_specs_str
                    or "Kategoriya:" in old_specs_str
                )
                stock_changed = str(prev.get("stock_status") or "") != new_stock_status

                if not (cat_changed or specs_changed or stock_changed):
                    continue
                if cat_changed:
                    categories_fixed += 1

                if (cat_changed or specs_changed) and prev.get("image_verified") in ("verified", "admin_approved"):
                    old_cpath = str(prev.get("card_path") or "")
                    if old_cpath and os.path.exists(old_cpath):
                        try:
                            os.remove(old_cpath)
                        except OSError:
                            pass
                    conn.execute(
                        """
                        UPDATE product_cards SET
                            display_name = ?, model = ?, category = ?, category_label = ?,
                            model_tokens_json = ?, specs_json = ?, full_specs_json = ?,
                            stock_status = ?, card_path = '', card_sha256 = '', card_size_bytes = 0,
                            telegram_file_id = '', telethon_file_id = '', telethon_cache_peer = '',
                            telethon_cache_msg_id = NULL, image_verified = 'pending',
                            mismatch_warning = '', updated_at = ?
                        WHERE product_id = ?
                        """,
                        (
                            sig.display_name, sig.model, sig.category, sig.category_label,
                            new_tokens_json, new_specs_json, new_full_json,
                            new_stock_status, now, prev["product_id"],
                        ),
                    )
                    cards_invalidated += 1
                else:
                    conn.execute(
                        """
                        UPDATE product_cards SET
                            display_name = ?, model = ?, category = ?, category_label = ?,
                            model_tokens_json = ?, specs_json = ?, full_specs_json = ?,
                            stock_status = ?, updated_at = ?
                        WHERE product_id = ?
                        """,
                        (
                            sig.display_name, sig.model, sig.category, sig.category_label,
                            new_tokens_json, new_specs_json, new_full_json,
                            new_stock_status, now, prev["product_id"],
                        ),
                    )
        return {
            "checked": checked,
            "categories_fixed": categories_fixed,
            "cards_invalidated": cards_invalidated,
        }

    @staticmethod
    def _format_stock_status(stock_qty: str, in_stock: bool) -> str:
        """
        Return availability text ONLY when explicitly confirmed (numeric stock count) or out of stock.
        NEVER fabricate 'Mavjud (tasdiqlangan)' when supplier only gives unconfirmed text like 'Bor'.
        """
        if not in_stock:
            return "Hozirda mavjud emas"
        qty_clean = str(stock_qty or "").strip()
        if qty_clean.isdigit():
            n = int(qty_clean)
            if n <= 0:
                return "Hozirda mavjud emas"
            if n <= 3:
                return f"Mavjud (kam qoldi: {n} dona)"
            return f"Mavjud ({n} dona)"
        return ""

    # ------------------------------------------------------------------
    # Telegram Channel Photo Index (Priority #1: @delcomuz & @agecomputer)
    # ------------------------------------------------------------------
    def upsert_channel_photo(
        self,
        channel: str,
        msg_id: int,
        caption: str,
        image_url: str,
        brand: str,
        model_tokens: List[str],
        color: str,
        post_date: str = "",
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO tg_channel_photos
                    (channel, msg_id, caption, image_url, brand, model_tokens_json, color, post_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(channel, msg_id) DO UPDATE SET
                    caption=excluded.caption,
                    image_url=CASE WHEN excluded.image_url != '' THEN excluded.image_url ELSE tg_channel_photos.image_url END,
                    brand=excluded.brand,
                    model_tokens_json=excluded.model_tokens_json,
                    color=excluded.color,
                    post_date=excluded.post_date
                """,
                (
                    channel.lstrip("@").lower(),
                    int(msg_id),
                    caption,
                    image_url,
                    brand,
                    json.dumps(model_tokens, ensure_ascii=False),
                    color,
                    post_date,
                ),
            )

    def get_channel_photos(self, channel: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            if channel:
                rows = conn.execute(
                    "SELECT * FROM tg_channel_photos WHERE channel=? ORDER BY msg_id DESC",
                    (channel.lstrip("@").lower(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM tg_channel_photos ORDER BY CASE WHEN channel='delcomuz' THEN 0 ELSE 1 END, msg_id DESC"
                ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["model_tokens"] = json.loads(d.pop("model_tokens_json", "[]"))
            out.append(d)
        return out

    # ------------------------------------------------------------------
    # Card & Verification Updates + Duplicate Image Hash Check
    # ------------------------------------------------------------------
    def save_verified_card(
        self,
        product_id: str,
        original_image_url: str,
        image_source: str,
        image_sha256: str,
        card_path: str,
        card_sha256: str,
        card_size_bytes: int,
        verification_score: float,
        verification_notes: str = "",
        verified_state: str = "verified",
        tg_source_channel: str = "",
        tg_source_msg_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Persist generated card metadata. Automatically:
          1. Detects if image_sha256 is already used by ANOTHER distinct product_id -> logs mismatch_warning.
          2. Invalidates cached Telegram file_ids ONLY when card_sha256 actually changed.
        """
        now = _utc_now()
        warning = ""
        with self._conn() as conn:
            cur_row = conn.execute(
                "SELECT card_sha256, telegram_file_id, telethon_file_id, telethon_cache_peer, telethon_cache_msg_id "
                "FROM product_cards WHERE product_id=?",
                (product_id,),
            ).fetchone()
            if not cur_row:
                return {"ok": False, "error": "product_not_found"}

            # Duplicate hash detection across DIFFERENT canonical products
            if image_sha256 and verified_state != "admin_approved":
                dup = conn.execute(
                    "SELECT product_id, display_name FROM product_cards "
                    "WHERE image_sha256=? AND product_id!=? AND image_verified IN ('verified','admin_approved') LIMIT 1",
                    (image_sha256, product_id),
                ).fetchone()
                if dup:
                    warning = f"Takroriy rasm hash aniqlandi (boshqa model: {dup['display_name'][:60]})"

            card_changed = cur_row["card_sha256"] != card_sha256
            tg_bot_fid = "" if card_changed else cur_row["telegram_file_id"]
            tg_ut_fid = "" if card_changed else cur_row["telethon_file_id"]
            tg_ut_peer = "" if card_changed else cur_row["telethon_cache_peer"]
            tg_ut_mid = None if card_changed else cur_row["telethon_cache_msg_id"]

            conn.execute(
                """
                UPDATE product_cards SET
                    original_image_url = ?,
                    image_source = ?,
                    tg_source_channel = ?,
                    tg_source_msg_id = ?,
                    image_sha256 = ?,
                    card_path = ?,
                    card_sha256 = ?,
                    card_size_bytes = ?,
                    telegram_file_id = ?,
                    telethon_file_id = ?,
                    telethon_cache_peer = ?,
                    telethon_cache_msg_id = ?,
                    image_verified = ?,
                    verification_score = ?,
                    verification_notes = ?,
                    mismatch_warning = ?,
                    updated_at = ?
                WHERE product_id = ?
                """,
                (
                    original_image_url,
                    image_source,
                    tg_source_channel,
                    tg_source_msg_id,
                    image_sha256,
                    card_path,
                    card_sha256,
                    int(card_size_bytes),
                    tg_bot_fid,
                    tg_ut_fid,
                    tg_ut_peer,
                    tg_ut_mid,
                    verified_state,
                    float(verification_score),
                    verification_notes,
                    warning,
                    now,
                    product_id,
                ),
            )
        return {"ok": True, "card_changed": card_changed, "warning": warning}

    def mark_missing_image(self, product_id: str, reason: str = "no_verified_image") -> None:
        now = _utc_now()
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE product_cards SET
                    image_verified = 'missing',
                    verification_score = 0.0,
                    verification_notes = ?,
                    updated_at = ?
                WHERE product_id = ? AND image_verified NOT IN ('verified', 'admin_approved')
                """,
                (reason[:240], now, product_id),
            )

    def flag_wrong_image(self, product_id: str, reason: str = "Admin tomonidan noto'g'ri rasm deb belgilandi") -> bool:
        """Immediately revoke a wrong image and revert the product to safe text-only mode."""
        now = _utc_now()
        with self._conn() as conn:
            row = conn.execute("SELECT card_path FROM product_cards WHERE product_id=?", (product_id,)).fetchone()
            if not row:
                return False
            cpath = row["card_path"]
            if cpath and os.path.exists(cpath):
                try:
                    os.remove(cpath)
                except OSError:
                    pass
            conn.execute(
                """
                UPDATE product_cards SET
                    image_verified = 'flagged_mismatch',
                    mismatch_warning = ?,
                    card_path = '',
                    card_sha256 = '',
                    card_size_bytes = 0,
                    telegram_file_id = '',
                    telethon_file_id = '',
                    telethon_cache_peer = '',
                    telethon_cache_msg_id = NULL,
                    updated_at = ?
                WHERE product_id = ?
                """,
                (reason[:240], now, product_id),
            )
            return True

    # ------------------------------------------------------------------
    # Telegram File ID Cache (Bot API + Telethon)
    # ------------------------------------------------------------------
    def save_bot_file_id(self, product_id: str, file_id: str) -> None:
        if not file_id:
            return
        with self._conn() as conn:
            conn.execute(
                "UPDATE product_cards SET telegram_file_id=?, updated_at=? WHERE product_id=?",
                (file_id, _utc_now(), product_id),
            )
            conn.execute("UPDATE v5_metrics SET metric_val = metric_val + 1 WHERE metric_key='file_id_uploads'")

    def save_telethon_cache(self, product_id: str, packed_file_id: str, peer: str, msg_id: int) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE product_cards SET
                    telethon_file_id = ?,
                    telethon_cache_peer = ?,
                    telethon_cache_msg_id = ?,
                    updated_at = ?
                WHERE product_id = ?
                """,
                (packed_file_id or "", str(peer), int(msg_id), _utc_now(), product_id),
            )
            conn.execute("UPDATE v5_metrics SET metric_val = metric_val + 1 WHERE metric_key='file_id_uploads'")

    def record_file_id_hit(self, bytes_saved: int = 75000) -> None:
        with self._conn() as conn:
            conn.execute("UPDATE v5_metrics SET metric_val = metric_val + 1 WHERE metric_key='file_id_cache_hits'")
            conn.execute(
                "UPDATE v5_metrics SET metric_val = metric_val + ? WHERE metric_key='bytes_saved_total'",
                (int(bytes_saved),),
            )

    def record_search_event(self, *args, **kwargs):
        # Monitoring must not hold a customer reply behind an inventory write.
        try:
            self._write_search_event(*args, **kwargs)
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                raise

    def _write_search_event(
        self,
        query: str,
        mode: str,
        product_id: str = "",
        tokens_used: int = 0,
        latency_ms: float = 0.0,
        file_id_hit: bool = False,
        bytes_saved: int = 0,
    ) -> None:
        with sqlite3.connect(self.db_path, timeout=0.05) as conn:
            conn.execute(
                """
                INSERT INTO search_events (ts, query, mode, product_id, tokens_used, latency_ms, file_id_hit, bytes_saved)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _utc_now(),
                    query[:160],
                    mode,
                    product_id,
                    int(tokens_used),
                    round(float(latency_ms), 2),
                    1 if file_id_hit else 0,
                    int(bytes_saved),
                ),
            )
            if tokens_used == 0:
                conn.execute("UPDATE v5_metrics SET metric_val = metric_val + 1 WHERE metric_key='zero_token_queries'")
            else:
                conn.execute("UPDATE v5_metrics SET metric_val = metric_val + 1 WHERE metric_key='ai_token_queries'")
                conn.execute(
                    "UPDATE v5_metrics SET metric_val = metric_val + ? WHERE metric_key='ai_tokens_total'",
                    (int(tokens_used),),
                )
            conn.execute(
                "UPDATE v5_metrics SET metric_val = metric_val + ? WHERE metric_key='latency_ms_sum'",
                (float(latency_ms),),
            )
            conn.execute("UPDATE v5_metrics SET metric_val = metric_val + 1 WHERE metric_key='latency_count'")

    # ------------------------------------------------------------------
    # Queries & Lookups
    # ------------------------------------------------------------------
    def _row_to_dict(self, row: sqlite3.Row, *, check_file=True) -> Dict[str, Any]:
        d = dict(row)
        d["model_tokens"] = json.loads(d.pop("model_tokens_json", "[]"))
        d["specs"] = json.loads(d.pop("specs_json", "[]"))
        d["full_specs"] = json.loads(d.pop("full_specs_json", "[]"))
        d["suppliers"] = json.loads(d.pop("suppliers_json", "[]"))
        d["in_stock"] = bool(d.get("in_stock", 1))
        has_file = bool(d.get("card_path")) and (not check_file or os.path.exists(d["card_path"]))
        d["has_card_file"] = has_file
        d["is_ready_verified"] = (
            d.get("image_verified") in ("verified", "admin_approved")
            and has_file
            and not d.get("mismatch_warning")
        )
        return d

    def get_by_id(self, product_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM product_cards WHERE product_id=?", (product_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    def get_by_canonical_key(self, canonical_key: str) -> Optional[Dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM product_cards WHERE canonical_key=?", (canonical_key,)).fetchone()
        return self._row_to_dict(row) if row else None

    def get_for_product(self, prod: Product) -> Optional[Dict[str, Any]]:
        sig = _card_signature(prod)
        return self.get_by_canonical_key(sig.canonical_key)

    def list_all_for_search(self, *, check_files=True) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM product_cards ORDER BY in_stock DESC, price_uzs ASC").fetchall()
        # Keep archived aliases on disk for existing card links, out of search.
        current_key = build_product_signature(_KR8520D, params="", brand_hint="A4Tech").canonical_key
        if any(r["canonical_key"] == current_key for r in rows):
            rows = [r for r in rows if r["canonical_key"] == current_key
                    or r["in_stock"] or not _is_black_8520d(r["display_name"], r["brand"])]
        return [self._row_to_dict(r, check_file=check_files) for r in rows]

    def by_verified_digest(self, digest):
        if not digest:
            return None
        with self._conn() as conn:
            rows = conn.execute("""SELECT * FROM product_cards
                WHERE image_sha256=? OR card_sha256=? LIMIT 2""",(digest,digest)).fetchall()
        if len(rows) != 1:
            return None
        row = self._row_to_dict(rows[0])
        return row if row["is_ready_verified"] and row["in_stock"] and row["price_uzs"] > 0 else None

    def retry_missing(self, limit=8, now=None):
        """Lease a few missing, in-stock images. Never revive a flagged or revoked card."""
        import time
        now = int(time.time() if now is None else now)
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("""
                SELECT p.* FROM product_cards p LEFT JOIN photo_retry r USING(product_id)
                WHERE p.image_verified='missing' AND p.mismatch_warning='' AND p.in_stock=1
                  AND p.price_uzs>0 AND (r.attempted_at IS NULL OR
                  r.attempted_at + MIN(604800,86400 * r.attempts) <= ?)
                ORDER BY coalesce(r.attempts,0), CASE WHEN lower(p.supplier)='delcom' THEN 0
                  WHEN p.category='monitor' THEN 1 ELSE 2 END, p.product_id LIMIT ?
            """, (now, limit)).fetchall()
            conn.executemany("""
                INSERT INTO photo_retry VALUES (?,?,1) ON CONFLICT(product_id) DO UPDATE SET
                attempted_at=excluded.attempted_at, attempts=attempts+1
            """, [(r["product_id"],now) for r in rows])
        return [self._row_to_dict(r) for r in rows]

    def list_pending(self, limit: int = 50, include_missing: bool = False) -> List[Dict[str, Any]]:
        states = ("pending", "missing") if include_missing else ("pending",)
        placeholders = ",".join("?" for _ in states)
        with self._conn() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM product_cards
                WHERE image_verified IN ({placeholders}) AND mismatch_warning = ''
                ORDER BY
                    CASE WHEN supplier='Delcom' THEN 0 WHEN category IN ('router','gpu','cpu','mb','monitor','ram','ssd','laptop') THEN 1 ELSE 2 END,
                    in_stock DESC,
                    price_uzs DESC
                LIMIT ?
                """,
                (*states, int(limit)),
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def list_admin_cards(
        self,
        q: str = "",
        status: str = "all",
        category: str = "all",
        page: int = 1,
        limit: int = 36,
    ) -> Dict[str, Any]:
        clauses: List[str] = []
        params: List[Any] = []
        if status == "verified":
            clauses.append("image_verified IN ('verified', 'admin_approved') AND mismatch_warning = ''")
        elif status == "missing":
            clauses.append("image_verified IN ('missing', 'pending')")
        elif status == "warning":
            clauses.append("(mismatch_warning != '' OR image_verified = 'flagged_mismatch')")
        elif status == "cached":
            clauses.append("(telegram_file_id != '' OR telethon_file_id != '')")

        if category and category != "all":
            clauses.append("category = ?")
            params.append(category)

        if q.strip():
            like = f"%{q.strip().lower()}%"
            clauses.append("(LOWER(display_name) LIKE ? OR LOWER(brand) LIKE ? OR LOWER(model) LIKE ? OR LOWER(product_id) LIKE ?)")
            params.extend([like, like, like, like])

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        offset = (max(1, page) - 1) * limit
        with self._conn() as conn:
            total = int(conn.execute(f"SELECT COUNT(*) AS c FROM product_cards {where}", params).fetchone()["c"])
            rows = conn.execute(
                f"""
                SELECT * FROM product_cards {where}
                ORDER BY
                    CASE WHEN mismatch_warning != '' THEN 0
                         WHEN image_verified IN ('verified','admin_approved') THEN 1
                         ELSE 2 END,
                    in_stock DESC,
                    updated_at DESC
                LIMIT ? OFFSET ?
                """,
                (*params, limit, offset),
            ).fetchall()

        pages = max(1, (total + limit - 1) // limit)
        return {
            "total": total,
            "page": page,
            "pages": pages,
            "items": [self._row_to_dict(r) for r in rows],
        }

    def get_analogs(self, product_id: str, limit: int = 5) -> List[Dict[str, Any]]:
        base = self.get_by_id(product_id)
        if not base:
            return []
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM product_cards
                WHERE product_id != ? AND category = ? AND in_stock = 1 AND price_uzs > 0
                ORDER BY ABS(price_uzs - ?) ASC
                LIMIT ?
                """,
                (product_id, base["category"], int(base["price_uzs"]), int(limit)),
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Admin Dashboard Telemetry (Requirement 11)
    # ------------------------------------------------------------------
    def get_stats(self) -> Dict[str, Any]:
        with self._conn() as conn:
            agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_unique,
                    SUM(CASE WHEN card_path != '' AND card_size_bytes > 0 THEN 1 ELSE 0 END) AS ready_cards,
                    SUM(CASE WHEN image_verified IN ('verified','admin_approved') AND mismatch_warning = '' AND card_path != '' THEN 1 ELSE 0 END) AS verified_real,
                    SUM(CASE WHEN image_verified IN ('missing','pending') OR card_path = '' THEN 1 ELSE 0 END) AS missing_images,
                    SUM(CASE WHEN mismatch_warning != '' OR image_verified = 'flagged_mismatch' THEN 1 ELSE 0 END) AS mismatch_warnings,
                    SUM(CASE WHEN telegram_file_id != '' OR telethon_file_id != '' THEN 1 ELSE 0 END) AS telegram_file_id_cached,
                    COALESCE(SUM(card_size_bytes), 0) AS cards_bytes_db
                FROM product_cards
                """
            ).fetchone()
            metrics = {
                r["metric_key"]: float(r["metric_val"])
                for r in conn.execute("SELECT metric_key, metric_val FROM v5_metrics").fetchall()
            }
            recent_events = [
                dict(r)
                for r in conn.execute(
                    "SELECT ts, query, mode, product_id, tokens_used, latency_ms, file_id_hit "
                    "FROM search_events ORDER BY id DESC LIMIT 15"
                ).fetchall()
            ]
            channel_photos_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM tg_channel_photos").fetchone()["c"])

        # Measure real disk usage of cards_dir + db file
        disk_cards_bytes = 0
        cards_on_disk = 0
        if os.path.isdir(self.cards_dir):
            for fname in os.listdir(self.cards_dir):
                fpath = os.path.join(self.cards_dir, fname)
                if os.path.isfile(fpath):
                    cards_on_disk += 1
                    try:
                        disk_cards_bytes += os.path.getsize(fpath)
                    except OSError:
                        pass
        db_size_bytes = os.path.getsize(self.db_path) if os.path.exists(self.db_path) else 0

        # Process RSS memory in MB (Linux /proc/self/status)
        rss_mb = 0.0
        try:
            with open("/proc/self/status", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        rss_mb = round(int(line.split()[1]) / 1024.0, 1)
                        break
        except Exception:
            pass

        lat_cnt = max(0, int(metrics.get("latency_count", 0)))
        avg_lat_ms = round(metrics.get("latency_ms_sum", 0.0) / lat_cnt, 2) if lat_cnt > 0 else 0.0
        zt_q = int(metrics.get("zero_token_queries", 0))
        ai_q = int(metrics.get("ai_token_queries", 0))

        return {
            "total_unique_products": int(agg["total_unique"] or 0),
            "ready_cards": int(agg["ready_cards"] or 0),
            "verified_real_images": int(agg["verified_real"] or 0),
            "missing_images": int(agg["missing_images"] or 0),
            "mismatch_warnings": int(agg["mismatch_warnings"] or 0),
            "telegram_file_id_cached": int(agg["telegram_file_id_cached"] or 0),
            "file_id_cache_hits": int(metrics.get("file_id_cache_hits", 0)),
            "file_id_uploads": int(metrics.get("file_id_uploads", 0)),
            "zero_token_queries": zt_q,
            "ai_token_queries": ai_q,
            "ai_tokens_total": int(metrics.get("ai_tokens_total", 0)),
            "zero_token_ratio_pct": round(100.0 * zt_q / max(1, zt_q + ai_q), 1) if (zt_q + ai_q) > 0 else 100.0,
            "avg_response_ms": avg_lat_ms,
            "cards_on_disk": cards_on_disk,
            "cards_disk_mb": round(disk_cards_bytes / (1024 * 1024), 2),
            "db_size_mb": round(db_size_bytes / (1024 * 1024), 2),
            "traffic_saved_mb": round(metrics.get("bytes_saved_total", 0.0) / (1024 * 1024), 2),
            "server_rss_mb": rss_mb,
            "channel_photos_indexed": channel_photos_cnt,
            "recent_events": recent_events,
        }
