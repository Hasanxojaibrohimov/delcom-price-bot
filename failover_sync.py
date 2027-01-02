"""AIDelcom V7 — Distributed Failover State Synchronization Engine.

Synchronizes all operational state between Railway (primary) and Northflank (standby)
via the free external failover coordinator (Cloudflare Workers + D1, or local
`failover_lease.py` in staging/tests):
  - `control_state`: markup, usd_rate, currency, auto_reply_enabled (Start/Stop),
    admin_notify_enabled, personal chat blocks (`disabled_chats`).
  - `catalog_snapshot`: gzipped unified price lists & stocks across all 7 sources
    (Delcom, Age XLSX/TG, Unidis, FortPro, R23, Darian) + freshness metadata.
  - `miniapp_state`: orders (union-merged), product_overrides, custom_products,
    and customer/store app_settings.
  - `v6_crm_memory`: CRM customers, CRM orders, per-customer conversation/memory
    sessions, profit rules, demand requests, and cross-sell rules.
  - `product_cards_meta`: gzipped product card image URLs, verification status,
    specs, and Telegram channel photo index.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from catalog import CatalogStore, Product
from failover_lease import FailoverLeaseWatchdog

logger = logging.getLogger("aidelcom-failover-sync")

MAX_ENCODED_BYTES = 820_000
ALL_NAMESPACES = (
    "control_state",
    "miniapp_state",
    "v6_crm_memory",
    "catalog_snapshot",
    "product_cards_meta",
)


def _sha256_str(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def encode_payload(obj: Any, *, compress: bool = False) -> Tuple[str, str, str]:
    """Serialize `obj` to `(encoding, payload_str, sha256)`."""
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True, default=str)
    if compress:
        gz = gzip.compress(raw.encode("utf-8"), compresslevel=6)
        encoded = base64.b64encode(gz).decode("ascii")
        return "gzip+base64", encoded, _sha256_str(encoded)
    return "json", raw, _sha256_str(raw)


def decode_payload(encoding: str, payload: str) -> Any:
    if encoding == "gzip+base64":
        raw = gzip.decompress(base64.b64decode(payload.encode("ascii"))).decode("utf-8")
        return json.loads(raw)
    return json.loads(payload)


# ---------------------------------------------------------------------------
# 1. Control State (settings, Start/Stop, personal chat blocks)
# ---------------------------------------------------------------------------

def export_control_state(store: CatalogStore) -> Dict[str, Any]:
    return {
        "markup_mode": store.markup_mode,
        "markup_percent": store.markup_percent,
        "markup_fixed_usd": store.markup_fixed_usd,
        "product_margins": dict(store.product_margins or {}),
        "usd_rate": store.usd_rate,
        "currency_display": store.currency_display,
        "auto_reply_enabled": bool(store.auto_reply_enabled),
        "admin_notify_enabled": bool(store.admin_notify_enabled),
        "disabled_chats": sorted(int(c) for c in store.disabled_chats),
    }


def apply_control_state(store: CatalogStore, data: Dict[str, Any]) -> bool:
    if not isinstance(data, dict):
        return False
    changed = False
    if data.get("markup_mode") in ("percent", "fixed") and store.markup_mode != data["markup_mode"]:
        store.markup_mode = str(data["markup_mode"])
        changed = True
    if "markup_percent" in data and float(store.markup_percent) != float(data["markup_percent"]):
        store.markup_percent = float(data["markup_percent"])
        changed = True
    if "markup_fixed_usd" in data and float(store.markup_fixed_usd) != float(data["markup_fixed_usd"]):
        store.markup_fixed_usd = float(data["markup_fixed_usd"])
        changed = True
    if isinstance(data.get("product_margins"), dict) and store.product_margins != data["product_margins"]:
        store.product_margins = dict(data["product_margins"])
        changed = True
    if "usd_rate" in data and float(store.usd_rate) != float(data["usd_rate"]):
        store.usd_rate = float(data["usd_rate"])
        changed = True
    if "currency_display" in data and str(store.currency_display) != str(data["currency_display"]):
        store.currency_display = str(data["currency_display"])
        changed = True
    if "auto_reply_enabled" in data and bool(store.auto_reply_enabled) != bool(data["auto_reply_enabled"]):
        store.auto_reply_enabled = bool(data["auto_reply_enabled"])
        changed = True
    if "admin_notify_enabled" in data and bool(store.admin_notify_enabled) != bool(data["admin_notify_enabled"]):
        store.admin_notify_enabled = bool(data["admin_notify_enabled"])
        changed = True
    if isinstance(data.get("disabled_chats"), list):
        incoming = set()
        for cid in data["disabled_chats"]:
            try:
                incoming.add(int(cid))
            except (TypeError, ValueError):
                continue
        if incoming != store.disabled_chats:
            store.disabled_chats = incoming
            changed = True
    if changed:
        # Persist locally without triggering an infinite push loop.
        prev_hook = getattr(store, "_on_state_saved", None)
        try:
            store._on_state_saved = None
            store.save_state()
        finally:
            store._on_state_saved = prev_hook
    return changed


# ---------------------------------------------------------------------------
# 2. Catalog Snapshot (prices & stocks across all suppliers)
# ---------------------------------------------------------------------------

def _product_to_row(p: Product) -> List[Any]:
    return [
        p.sku,
        p.name,
        p.brand,
        p.model,
        p.params,
        p.price,
        p.currency,
        p.stock,
        p.source,
        p.price_type,
        p.date,
        p.source_url,
    ]


def _row_to_product(row: List[Any]) -> Product:
    return Product(
        sku=str(row[0] or ""),
        name=str(row[1] or ""),
        brand=str(row[2] or ""),
        model=str(row[3] or ""),
        params=str(row[4] or ""),
        price=float(row[5] or 0.0),
        currency=str(row[6] or "USD"),
        stock=str(row[7] or ""),
        source=str(row[8] or ""),
        price_type=str(row[9] or ""),
        date=str(row[10] or ""),
        source_url=str(row[11] or ""),
    )


def export_catalog_snapshot(store: CatalogStore) -> Dict[str, Any]:
    sources_data: Dict[str, List[List[Any]]] = {}
    for key in ("delcom", "age_xlsx", "age_tg", "unidis", "fortpro", "r23", "darian"):
        items = store.by_source.get(key) or []
        sources_data[key] = [_product_to_row(p) for p in items]
    return {
        "schema": 1,
        "by_source": sources_data,
        "last_sync": dict(store.last_sync or {}),
        "r23_last_report": dict(store.r23_last_report or {}),
    }


def apply_catalog_snapshot(store: CatalogStore, data: Dict[str, Any]) -> int:
    if not isinstance(data, dict) or not isinstance(data.get("by_source"), dict):
        return 0
    total = 0
    last_sync = data.get("last_sync") if isinstance(data.get("last_sync"), dict) else {}
    for key in ("delcom", "age_xlsx", "age_tg", "unidis", "fortpro", "r23", "darian"):
        rows = data["by_source"].get(key)
        if not isinstance(rows, list):
            continue
        products = [_row_to_product(r) for r in rows if isinstance(r, list) and len(r) >= 12]
        ts = str(last_sync.get(key) or "")
        if products or key in last_sync:
            store.set_source_products(key, products, ts or time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()))
            total += len(products)
    if isinstance(data.get("r23_last_report"), dict) and data["r23_last_report"]:
        store.r23_last_report = dict(data["r23_last_report"])
    return total


# ---------------------------------------------------------------------------
# 3. MiniApp State (orders, overrides, custom products, settings)
# ---------------------------------------------------------------------------

def export_miniapp_state(storage: Any) -> Dict[str, Any]:
    sync_bot_token = os.environ.get("FAILOVER_SYNC_BOT_TOKEN", "1").strip() != "0"
    with storage._conn() as conn:
        orders = [dict(r) for r in conn.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 500").fetchall()]
        overrides = [dict(r) for r in conn.execute("SELECT * FROM product_overrides").fetchall()]
        custom_products = [dict(r) for r in conn.execute("SELECT * FROM custom_products").fetchall()]
        settings = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM app_settings").fetchall()}
    if not sync_bot_token:
        settings.pop("tg_bot_token", None)
    return {
        "schema": 1,
        "orders": orders,
        "product_overrides": overrides,
        "custom_products": custom_products,
        "app_settings": settings,
    }


def apply_miniapp_state(storage: Any, data: Dict[str, Any]) -> Dict[str, int]:
    if not isinstance(data, dict):
        return {"orders": 0, "overrides": 0, "custom_products": 0, "settings": 0}
    counts = {"orders": 0, "overrides": 0, "custom_products": 0, "settings": 0}
    with storage._conn() as conn:
        for o in data.get("orders") or []:
            if not isinstance(o, dict) or not o.get("order_no"):
                continue
            conn.execute(
                """
                INSERT INTO orders (
                    order_no, created_at, status, customer_name, tg_user_id, tg_username,
                    client_token, lang, phone, address, location_lat, location_lng,
                    note, items_json, total_uzs, total_usd, usd_rate, markup_percent, include_assembly
                ) VALUES (
                    :order_no, :created_at, :status, :customer_name, :tg_user_id, :tg_username,
                    :client_token, :lang, :phone, :address, :location_lat, :location_lng,
                    :note, :items_json, :total_uzs, :total_usd, :usd_rate, :markup_percent, :include_assembly
                )
                ON CONFLICT(order_no) DO UPDATE SET
                    status=excluded.status,
                    note=excluded.note,
                    address=excluded.address
                """,
                {
                    "order_no": str(o["order_no"]),
                    "created_at": str(o.get("created_at") or ""),
                    "status": str(o.get("status") or "new"),
                    "customer_name": str(o.get("customer_name") or ""),
                    "tg_user_id": str(o.get("tg_user_id") or ""),
                    "tg_username": str(o.get("tg_username") or ""),
                    "client_token": str(o.get("client_token") or ""),
                    "lang": str(o.get("lang") or "uz"),
                    "phone": str(o.get("phone") or ""),
                    "address": str(o.get("address") or ""),
                    "location_lat": o.get("location_lat"),
                    "location_lng": o.get("location_lng"),
                    "note": str(o.get("note") or ""),
                    "items_json": str(o.get("items_json") or "[]"),
                    "total_uzs": int(o.get("total_uzs") or 0),
                    "total_usd": float(o.get("total_usd") or 0.0),
                    "usd_rate": float(o.get("usd_rate") or 0.0),
                    "markup_percent": float(o.get("markup_percent") or 0.0),
                    "include_assembly": int(o.get("include_assembly") or 1),
                },
            )
            counts["orders"] += 1

        for ov in data.get("product_overrides") or []:
            if not isinstance(ov, dict) or not ov.get("product_id"):
                continue
            conn.execute(
                """
                INSERT INTO product_overrides (
                    product_id, hidden, in_stock, custom_price_usd, old_price_uzs,
                    custom_category, featured, badge, description, updated_at
                ) VALUES (
                    :product_id, :hidden, :in_stock, :custom_price_usd, :old_price_uzs,
                    :custom_category, :featured, :badge, :description, :updated_at
                )
                ON CONFLICT(product_id) DO UPDATE SET
                    hidden=excluded.hidden, in_stock=excluded.in_stock,
                    custom_price_usd=excluded.custom_price_usd, old_price_uzs=excluded.old_price_uzs,
                    custom_category=excluded.custom_category, featured=excluded.featured,
                    badge=excluded.badge, description=excluded.description, updated_at=excluded.updated_at
                """,
                {
                    "product_id": str(ov["product_id"]),
                    "hidden": int(ov.get("hidden") or 0),
                    "in_stock": ov.get("in_stock"),
                    "custom_price_usd": ov.get("custom_price_usd"),
                    "old_price_uzs": ov.get("old_price_uzs"),
                    "custom_category": ov.get("custom_category"),
                    "featured": int(ov.get("featured") or 0),
                    "badge": str(ov.get("badge") or ""),
                    "description": str(ov.get("description") or ""),
                    "updated_at": str(ov.get("updated_at") or ""),
                },
            )
            counts["overrides"] += 1

        for cp in data.get("custom_products") or []:
            if not isinstance(cp, dict) or not cp.get("id"):
                continue
            conn.execute(
                """
                INSERT INTO custom_products (
                    id, name, brand, category, price_usd, old_price_uzs,
                    in_stock, hidden, featured, badge, description, specs_json, created_at
                ) VALUES (
                    :id, :name, :brand, :category, :price_usd, :old_price_uzs,
                    :in_stock, :hidden, :featured, :badge, :description, :specs_json, :created_at
                )
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name, brand=excluded.brand, category=excluded.category,
                    price_usd=excluded.price_usd, old_price_uzs=excluded.old_price_uzs,
                    in_stock=excluded.in_stock, hidden=excluded.hidden, featured=excluded.featured,
                    badge=excluded.badge, description=excluded.description, specs_json=excluded.specs_json
                """,
                {
                    "id": str(cp["id"]),
                    "name": str(cp.get("name") or ""),
                    "brand": str(cp.get("brand") or ""),
                    "category": str(cp.get("category") or "other"),
                    "price_usd": float(cp.get("price_usd") or 0.0),
                    "old_price_uzs": cp.get("old_price_uzs"),
                    "in_stock": int(cp.get("in_stock") if cp.get("in_stock") is not None else 1),
                    "hidden": int(cp.get("hidden") or 0),
                    "featured": int(cp.get("featured") or 0),
                    "badge": str(cp.get("badge") or ""),
                    "description": str(cp.get("description") or ""),
                    "specs_json": str(cp.get("specs_json") or "{}"),
                    "created_at": str(cp.get("created_at") or ""),
                },
            )
            counts["custom_products"] += 1

        for k, v in (data.get("app_settings") or {}).items():
            if not isinstance(k, str):
                continue
            conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (k, "" if v is None else str(v)),
            )
            counts["settings"] += 1
    return counts


# ---------------------------------------------------------------------------
# 4. V6 CRM, Conversations (customer_sessions), Orders, Profit Rules
# ---------------------------------------------------------------------------

def export_v6_crm_memory(v6_db: Any) -> Dict[str, Any]:
    with v6_db.conn() as conn:
        sessions = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM customer_sessions ORDER BY updated_at DESC LIMIT 400"
            ).fetchall()
        ]
        customers = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM crm_customers ORDER BY last_seen_at DESC LIMIT 500"
            ).fetchall()
        ]
        crm_orders = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM crm_orders ORDER BY updated_at DESC LIMIT 500"
            ).fetchall()
        ]
        profit_cfg = [dict(r) for r in conn.execute("SELECT * FROM profit_config").fetchall()]
        profit_rules = [dict(r) for r in conn.execute("SELECT * FROM profit_rules").fetchall()]
        demands = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM demand_requests ORDER BY id DESC LIMIT 200"
            ).fetchall()
        ]
    return {
        "schema": 1,
        "customer_sessions": sessions,
        "crm_customers": customers,
        "crm_orders": crm_orders,
        "profit_config": profit_cfg,
        "profit_rules": profit_rules,
        "demand_requests": demands,
    }


def apply_v6_crm_memory(v6_db: Any, data: Dict[str, Any]) -> Dict[str, int]:
    if not isinstance(data, dict):
        return {}
    counts = {"sessions": 0, "customers": 0, "crm_orders": 0, "profit_rules": 0}
    with v6_db.conn() as conn:
        for s in data.get("customer_sessions") or []:
            if not isinstance(s, dict) or not s.get("session_id"):
                continue
            conn.execute(
                """
                INSERT INTO customer_sessions
                  (session_id, customer_id, current_state_json, history_stack_json, last_intent, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                  customer_id=excluded.customer_id,
                  current_state_json=excluded.current_state_json,
                  history_stack_json=excluded.history_stack_json,
                  last_intent=excluded.last_intent,
                  updated_at=excluded.updated_at
                WHERE excluded.updated_at >= customer_sessions.updated_at
                """,
                (
                    str(s["session_id"]),
                    str(s.get("customer_id") or ""),
                    str(s.get("current_state_json") or "{}"),
                    str(s.get("history_stack_json") or "[]"),
                    str(s.get("last_intent") or ""),
                    str(s.get("updated_at") or ""),
                ),
            )
            counts["sessions"] += 1

        for c in data.get("crm_customers") or []:
            if not isinstance(c, dict) or not c.get("telegram_id"):
                continue
            cols = [
                r["name"]
                for r in conn.execute("PRAGMA table_info(crm_customers)").fetchall()
            ]
            row_vals = {col: c.get(col) for col in cols if col in c}
            if "telegram_id" not in row_vals:
                continue
            col_names = list(row_vals.keys())
            placeholders = ", ".join(f":{k}" for k in col_names)
            updates = ", ".join(f"{k}=excluded.{k}" for k in col_names if k != "telegram_id")
            conn.execute(
                f"INSERT INTO crm_customers ({', '.join(col_names)}) VALUES ({placeholders}) "
                f"ON CONFLICT(telegram_id) DO UPDATE SET {updates}",
                row_vals,
            )
            counts["customers"] += 1

        order_cols = [r["name"] for r in conn.execute("PRAGMA table_info(crm_orders)").fetchall()]
        order_pk = "order_no" if "order_no" in order_cols else "id"
        for o in data.get("crm_orders") or []:
            if not isinstance(o, dict) or not o.get(order_pk):
                continue
            row_vals = {col: o.get(col) for col in order_cols if col in o and col != "id"}
            if order_pk not in row_vals:
                continue
            col_names = list(row_vals.keys())
            placeholders = ", ".join(f":{k}" for k in col_names)
            updates = ", ".join(f"{k}=excluded.{k}" for k in col_names if k != order_pk)
            conn.execute(
                f"INSERT INTO crm_orders ({', '.join(col_names)}) VALUES ({placeholders}) "
                f"ON CONFLICT({order_pk}) DO UPDATE SET {updates}",
                row_vals,
            )
            counts["crm_orders"] += 1

        for pc in data.get("profit_config") or []:
            if not isinstance(pc, dict) or not pc.get("key"):
                continue
            conn.execute(
                "INSERT INTO profit_config (key, value_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                (str(pc["key"]), str(pc.get("value_json") or "{}"), str(pc.get("updated_at") or "")),
            )

        for pr in data.get("profit_rules") or []:
            if not isinstance(pr, dict) or not pr.get("scope_type") or not pr.get("scope_key"):
                continue
            conn.execute(
                """
                INSERT INTO profit_rules
                  (scope_type, scope_key, markup_mode, markup_value, wholesale_value,
                   min_profit_pct, min_profit_uzs, max_discount_pct, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope_type, scope_key) DO UPDATE SET
                  markup_mode=excluded.markup_mode, markup_value=excluded.markup_value,
                  wholesale_value=excluded.wholesale_value, min_profit_pct=excluded.min_profit_pct,
                  min_profit_uzs=excluded.min_profit_uzs, max_discount_pct=excluded.max_discount_pct,
                  updated_at=excluded.updated_at
                """,
                (
                    str(pr["scope_type"]),
                    str(pr["scope_key"]),
                    str(pr.get("markup_mode") or "percent"),
                    float(pr.get("markup_value") or 10.0),
                    pr.get("wholesale_value"),
                    pr.get("min_profit_pct"),
                    pr.get("min_profit_uzs"),
                    pr.get("max_discount_pct"),
                    str(pr.get("updated_at") or ""),
                ),
            )
            counts["profit_rules"] += 1
    return counts


# ---------------------------------------------------------------------------
# 5. Product Cards Metadata & Telegram Channel Photos
# ---------------------------------------------------------------------------

_CARD_SYNC_COLS = (
    "product_id",
    "canonical_key",
    "brand",
    "model",
    "display_name",
    "category",
    "category_label",
    "color",
    "model_tokens_json",
    "specs_json",
    "full_specs_json",
    "original_image_url",
    "image_source",
    "tg_source_channel",
    "tg_source_msg_id",
    "image_sha256",
    "telegram_file_id",
    "price_uzs",
    "price_usd",
    "stock_status",
    "stock_qty",
    "in_stock",
    "supplier",
    "suppliers_json",
    "image_verified",
    "verification_score",
    "verification_notes",
    "mismatch_warning",
    "updated_at",
    "created_at",
)


def export_product_cards_meta(cards_db: Any, max_cards: int = 1200) -> Dict[str, Any]:
    cols_sql = ", ".join(_CARD_SYNC_COLS)
    with cards_db._conn() as conn:
        cards = [
            [r[c] for c in _CARD_SYNC_COLS]
            for r in conn.execute(
                f"SELECT {cols_sql} FROM product_cards "
                "WHERE image_verified IN ('verified', 'flagged', 'revoked') OR original_image_url != '' OR telegram_file_id != '' "
                "ORDER BY updated_at DESC LIMIT ?",
                (max_cards,),
            ).fetchall()
        ]
        tg_photos = [
            [r["channel"], r["msg_id"], r["caption"], r["image_url"], r["brand"], r["model_tokens_json"], r["color"], r["post_date"]]
            for r in conn.execute(
                "SELECT channel, msg_id, caption, image_url, brand, model_tokens_json, color, post_date "
                "FROM tg_channel_photos ORDER BY msg_id DESC LIMIT 600"
            ).fetchall()
        ]
    return {
        "schema": 1,
        "cols": list(_CARD_SYNC_COLS),
        "cards": cards,
        "tg_channel_photos": tg_photos,
    }


def apply_product_cards_meta(cards_db: Any, data: Dict[str, Any]) -> Dict[str, int]:
    if not isinstance(data, dict):
        return {"cards": 0, "tg_photos": 0}
    cols = data.get("cols") or list(_CARD_SYNC_COLS)
    counts = {"cards": 0, "tg_photos": 0}
    with cards_db._conn() as conn:
        for row in data.get("cards") or []:
            if not isinstance(row, list) or len(row) != len(cols):
                continue
            item = dict(zip(cols, row))
            if not item.get("product_id") or not item.get("canonical_key"):
                continue
            col_names = [c for c in _CARD_SYNC_COLS if c in item]
            placeholders = ", ".join(f":{c}" for c in col_names)
            updates = ", ".join(f"{c}=excluded.{c}" for c in col_names if c not in ("product_id", "canonical_key"))
            try:
                conn.execute(
                    f"INSERT INTO product_cards ({', '.join(col_names)}) VALUES ({placeholders}) "
                    f"ON CONFLICT(product_id) DO UPDATE SET {updates}",
                    item,
                )
                counts["cards"] += 1
            except Exception:
                # Canonical key conflict with different product_id: update by canonical_key
                try:
                    conn.execute(
                        f"UPDATE product_cards SET {updates} WHERE canonical_key = :canonical_key",
                        item,
                    )
                    counts["cards"] += 1
                except Exception:
                    continue

        for p in data.get("tg_channel_photos") or []:
            if not isinstance(p, list) or len(p) < 8:
                continue
            conn.execute(
                """
                INSERT INTO tg_channel_photos
                  (channel, msg_id, caption, image_url, brand, model_tokens_json, color, post_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(channel, msg_id) DO UPDATE SET
                  caption=excluded.caption, image_url=excluded.image_url, brand=excluded.brand,
                  model_tokens_json=excluded.model_tokens_json, color=excluded.color, post_date=excluded.post_date
                """,
                tuple(p[:8]),
            )
            counts["tg_photos"] += 1
    return counts


# ---------------------------------------------------------------------------
# Synchronizer Coordinator
# ---------------------------------------------------------------------------

class FailoverStateSynchronizer:
    """Manages incremental push/pull state synchronization via the Failover Coordinator."""

    def __init__(
        self,
        *,
        watchdog: FailoverLeaseWatchdog,
        store: CatalogStore,
        miniapp_storage: Any = None,
        v6_db: Any = None,
        cards_db: Any = None,
        sync_interval_s: float = 60.0,
    ) -> None:
        self.watchdog = watchdog
        self.store = store
        self.miniapp_storage = miniapp_storage
        self.v6_db = v6_db
        self.cards_db = cards_db
        self.sync_interval_s = max(15.0, float(sync_interval_s))
        self._lock = threading.Lock()
        self._last_pushed_sha: Dict[str, str] = {}
        self._last_pulled_sha: Dict[str, str] = {}
        self._last_push_ts: float = 0.0
        self._last_pull_ts: float = 0.0
        self._push_count: int = 0
        self._pull_count: int = 0
        self._last_error: str = ""

    def _export_namespace(self, namespace: str) -> Optional[Tuple[str, str, str]]:
        if namespace == "control_state":
            return encode_payload(export_control_state(self.store), compress=False)
        if namespace == "catalog_snapshot":
            snap = export_catalog_snapshot(self.store)
            enc, payload, sha = encode_payload(snap, compress=True)
            if len(payload) > MAX_ENCODED_BYTES:
                # Trim long params/source_url fields to stay strictly within D1 free-tier row cap.
                compact_sources = {}
                for src_k, rows in snap["by_source"].items():
                    compact_sources[src_k] = [
                        [r[0], r[1][:140], r[2], r[3][:90], r[4][:120], r[5], r[6], r[7][:24], r[8], r[9], r[10], ""]
                        for r in rows
                    ]
                snap["by_source"] = compact_sources
                enc, payload, sha = encode_payload(snap, compress=True)
            return enc, payload, sha
        if namespace == "miniapp_state" and self.miniapp_storage is not None:
            return encode_payload(export_miniapp_state(self.miniapp_storage), compress=True)
        if namespace == "v6_crm_memory" and self.v6_db is not None:
            return encode_payload(export_v6_crm_memory(self.v6_db), compress=True)
        if namespace == "product_cards_meta" and self.cards_db is not None:
            enc, payload, sha = encode_payload(export_product_cards_meta(self.cards_db), compress=True)
            if len(payload) > MAX_ENCODED_BYTES:
                enc, payload, sha = encode_payload(export_product_cards_meta(self.cards_db, max_cards=450), compress=True)
            return enc, payload, sha
        return None

    def _apply_namespace(self, namespace: str, obj: Any) -> Any:
        if namespace == "control_state":
            return apply_control_state(self.store, obj)
        if namespace == "catalog_snapshot":
            return apply_catalog_snapshot(self.store, obj)
        if namespace == "miniapp_state" and self.miniapp_storage is not None:
            return apply_miniapp_state(self.miniapp_storage, obj)
        if namespace == "v6_crm_memory" and self.v6_db is not None:
            return apply_v6_crm_memory(self.v6_db, obj)
        if namespace == "product_cards_meta" and self.cards_db is not None:
            return apply_product_cards_meta(self.cards_db, obj)
        return None

    def push_namespace_sync(self, namespace: str, *, force: bool = False) -> bool:
        if not self.watchdog.enabled or not self.watchdog.client or not self.watchdog.can_act():
            return False
        exported = self._export_namespace(namespace)
        if exported is None:
            return False
        enc, payload, sha = exported
        if len(payload) > MAX_ENCODED_BYTES:
            logger.warning("Sync namespace %s exceeds max encoded bytes (%d); skipping", namespace, len(payload))
            return False
        with self._lock:
            if not force and self._last_pushed_sha.get(namespace) == sha:
                return True
        owner, token, _ = self.watchdog.current_credentials()
        if not token:
            return False
        code, res = self.watchdog.client.put_state(namespace, owner, token, payload, encoding=enc, sha256=sha)
        if code == 200 and res.get("ok"):
            with self._lock:
                self._last_pushed_sha[namespace] = sha
                self._last_pulled_sha[namespace] = sha
                self._last_push_ts = time.time()
                self._push_count += 1
                self._last_error = ""
            return True
        with self._lock:
            self._last_error = f"push_{namespace}:{res.get('reason', code)}"
        return False

    def pull_namespace_sync(self, namespace: str, *, force: bool = False) -> bool:
        if not self.watchdog.enabled or not self.watchdog.client or not self.watchdog.client.configured:
            return False
        with self._lock:
            prev_sha = "" if force else self._last_pulled_sha.get(namespace, "")
        code, res = self.watchdog.client.get_state(namespace, if_none_match=prev_sha)
        if code != 200 or not res.get("ok"):
            with self._lock:
                self._last_error = f"pull_{namespace}:{res.get('reason', code)}"
            return False
        if not res.get("found") or res.get("unchanged"):
            return True
        try:
            obj = decode_payload(str(res.get("encoding") or "json"), str(res.get("payload") or ""))
            self._apply_namespace(namespace, obj)
            sha = str(res.get("sha256") or "")
            with self._lock:
                if sha:
                    self._last_pulled_sha[namespace] = sha
                self._last_pull_ts = time.time()
                self._pull_count += 1
                self._last_error = ""
            return True
        except Exception as exc:
            logger.warning("Failed to apply synced namespace %s: %s", namespace, exc)
            with self._lock:
                self._last_error = f"apply_{namespace}:{type(exc).__name__}"
            return False

    def push_all_sync(self, *, force: bool = False) -> Dict[str, bool]:
        return {ns: self.push_namespace_sync(ns, force=force) for ns in ALL_NAMESPACES}

    def pull_all_sync(self, *, force: bool = False) -> Dict[str, bool]:
        return {ns: self.pull_namespace_sync(ns, force=force) for ns in ALL_NAMESPACES}

    async def push_control_state(self) -> bool:
        return await asyncio.to_thread(self.push_namespace_sync, "control_state", force=True)

    async def push_all(self, *, force: bool = False) -> Dict[str, bool]:
        return await asyncio.to_thread(self.push_all_sync, force=force)

    async def pull_all(self, *, force: bool = False) -> Dict[str, bool]:
        return await asyncio.to_thread(self.pull_all_sync, force=force)

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "enabled": self.watchdog.enabled,
                "push_count": self._push_count,
                "pull_count": self._pull_count,
                "last_push_ts": int(self._last_push_ts) if self._last_push_ts else None,
                "last_pull_ts": int(self._last_pull_ts) if self._last_pull_ts else None,
                "synced_namespaces": sorted(set(self._last_pushed_sha.keys()) | set(self._last_pulled_sha.keys())),
                "last_error": self._last_error,
            }

    async def run_loop(self, stop_event: Optional[asyncio.Event] = None) -> None:
        if not self.watchdog.enabled:
            return
        while stop_event is None or not stop_event.is_set():
            try:
                if self.watchdog.can_act():
                    await self.push_all(force=False)
                else:
                    await self.pull_all(force=False)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("State sync loop warning: %s", exc)
            if stop_event is not None:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=self.sync_interval_s)
                    break
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(self.sync_interval_s)
