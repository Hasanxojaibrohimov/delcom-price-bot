"""
Unified SQLite database layer for AIDelcom V6 — SMART SALES PRO.

Stores all persistent V6 state in DATA_DIR/aidelcom_v6.db with WAL mode:
  - Unified products & multi-supplier offers (DELCOM, Age Computers, FortPro, R23)
  - Price upload hashes & price change history (Smart Price Monitor)
  - Dynamic pricing / markup / discount floor rules (Smart Profit)
  - Isolated per-customer structured session memory (Smart Memory)
  - Zero Token Engine telemetry, cache, and daily/monthly limits
  - Mini CRM customers, interactions, orders (7-stage pipeline), proposals
  - Smart Sales local accessory compatibility rules
  - Smart Demand unfound product tracking & restock alert queue
  - Smart Tender analyses
  - Smart Marketing product cards (file_id cache) & approval-gated campaign drafts
  - Self-Healing system logs & backup metadata
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

TASHKENT_TZ = timezone(timedelta(hours=5))


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def tashkent_today() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d")


def tashkent_month() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%Y-%m")


DEFAULT_CROSS_SELL_RULES: List[Dict[str, Any]] = [
    {
        "source_category": "printer",
        "target_keywords": ["картридж", "cartridge", "тонер", "toner", "бумага", "qog'oz", "a4"],
        "label_uz": "Printer uchun mos kartrij, toner va qog'oz",
        "priority": 1,
    },
    {
        "source_category": "laptop",
        "target_keywords": ["сумка", "рюкзак", "bag", "мышь", "mouse", "подставка", "cooling pad"],
        "label_uz": "Noutbuk uchun sumka, sichqoncha va sovitkich",
        "priority": 1,
    },
    {
        "source_category": "pc",
        "target_keywords": ["монитор", "monitor", "клавиатура", "keyboard", "мышь", "mouse"],
        "label_uz": "Kompyuter uchun monitor, klaviatura va sichqoncha",
        "priority": 1,
    },
    {
        "source_category": "router",
        "target_keywords": ["кабель", "utp", "lan", "патч-корд", "patch", "switch", "коммутатор"],
        "label_uz": "Router uchun LAN kabel va switch",
        "priority": 1,
    },
    {
        "source_category": "ups",
        "target_keywords": ["аккумулятор", "battery", "батарея", "12v", "7ah", "9ah"],
        "label_uz": "UPS uchun mos akkumulyator",
        "priority": 1,
    },
    {
        "source_category": "monitor",
        "target_keywords": ["hdmi", "displayport", "dp кабель", "кронштейн"],
        "label_uz": "Monitor uchun HDMI / DisplayPort kabel",
        "priority": 1,
    },
    {
        "source_category": "ip_phone",
        "target_keywords": ["poe", "switch", "коммутатор", "адаптер", "блок питания 5v"],
        "label_uz": "IP telefon uchun PoE switch yoki mos adapter",
        "priority": 1,
    },
]


class V6Database:
    def __init__(self, db_path: str = "data/aidelcom_v6.db") -> None:
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        self._init_schema()

    def conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path, timeout=15.0)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL;")
        c.execute("PRAGMA foreign_keys=ON;")
        return c

    def integrity_check(self) -> str:
        with self.conn() as c:
            row = c.execute("PRAGMA integrity_check;").fetchone()
            return str(row[0]) if row else "unknown"

    def _init_schema(self) -> None:
        with self.conn() as c:
            c.executescript(
                """
                -- 1. Unified Product Master & Supplier Offers
                CREATE TABLE IF NOT EXISTS unified_products (
                    product_id TEXT PRIMARY KEY,
                    canonical_key TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    brand TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'other',
                    specs_json TEXT NOT NULL DEFAULT '{}',
                    image_path TEXT NOT NULL DEFAULT '',
                    image_source TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_unified_cat ON unified_products(category);
                CREATE INDEX IF NOT EXISTS idx_unified_brand ON unified_products(brand);

                CREATE TABLE IF NOT EXISTS supplier_offers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_id TEXT NOT NULL,
                    supplier TEXT NOT NULL,
                    sku TEXT NOT NULL DEFAULT '',
                    raw_name TEXT NOT NULL,
                    cost_price REAL NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    cost_uzs INTEGER NOT NULL DEFAULT 0,
                    stock_raw TEXT NOT NULL DEFAULT '',
                    stock_qty INTEGER,
                    stock_confirmed INTEGER NOT NULL DEFAULT 0,
                    price_date TEXT NOT NULL DEFAULT '',
                    source_url TEXT NOT NULL DEFAULT '',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL,
                    UNIQUE(product_id, supplier, sku)
                );
                CREATE INDEX IF NOT EXISTS idx_offers_pid ON supplier_offers(product_id);
                CREATE INDEX IF NOT EXISTS idx_offers_sup ON supplier_offers(supplier);

                -- 2. Smart Price Monitor (Upload Hashes & History)
                CREATE TABLE IF NOT EXISTS price_uploads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    supplier TEXT NOT NULL,
                    filename TEXT NOT NULL DEFAULT '',
                    file_hash TEXT NOT NULL,
                    items_total INTEGER NOT NULL DEFAULT 0,
                    items_new INTEGER NOT NULL DEFAULT 0,
                    items_changed INTEGER NOT NULL DEFAULT 0,
                    items_dropped INTEGER NOT NULL DEFAULT 0,
                    items_increased INTEGER NOT NULL DEFAULT 0,
                    items_out_of_stock INTEGER NOT NULL DEFAULT 0,
                    uploaded_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_uploads_hash ON price_uploads(file_hash);

                CREATE TABLE IF NOT EXISTS price_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_id TEXT NOT NULL,
                    product_name TEXT NOT NULL,
                    supplier TEXT NOT NULL,
                    change_type TEXT NOT NULL, -- 'price_drop' | 'price_up' | 'new_product' | 'out_of_stock' | 'restocked'
                    old_cost_uzs INTEGER NOT NULL DEFAULT 0,
                    new_cost_uzs INTEGER NOT NULL DEFAULT 0,
                    old_stock TEXT NOT NULL DEFAULT '',
                    new_stock TEXT NOT NULL DEFAULT '',
                    delta_uzs INTEGER NOT NULL DEFAULT 0,
                    delta_pct REAL NOT NULL DEFAULT 0.0,
                    recorded_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ph_time ON price_history(recorded_at DESC);
                CREATE INDEX IF NOT EXISTS idx_ph_type ON price_history(change_type);

                -- 3. Smart Profit Rules (Fully Admin-Configurable)
                CREATE TABLE IF NOT EXISTS profit_config (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS profit_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope_type TEXT NOT NULL, -- 'category' | 'brand' | 'product' | 'customer_tier' | 'customer'
                    scope_key TEXT NOT NULL,
                    markup_mode TEXT NOT NULL DEFAULT 'percent', -- 'percent' | 'fixed_uzs' | 'fixed_usd'
                    markup_value REAL NOT NULL DEFAULT 10.0,
                    wholesale_value REAL,
                    min_profit_pct REAL,
                    min_profit_uzs INTEGER,
                    max_discount_pct REAL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(scope_type, scope_key)
                );

                -- 4. Smart Memory (Isolated per-customer structured session)
                CREATE TABLE IF NOT EXISTS customer_sessions (
                    session_id TEXT PRIMARY KEY,
                    customer_id TEXT NOT NULL DEFAULT '',
                    current_state_json TEXT NOT NULL DEFAULT '{}',
                    history_stack_json TEXT NOT NULL DEFAULT '[]',
                    last_intent TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                -- 5. Zero Token Engine (Telemetry, Cache, Limits)
                CREATE TABLE IF NOT EXISTS ai_usage_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    day TEXT NOT NULL,
                    month TEXT NOT NULL,
                    session_id TEXT NOT NULL DEFAULT '',
                    query_type TEXT NOT NULL DEFAULT 'search',
                    used_ai INTEGER NOT NULL DEFAULT 0,
                    cache_hit INTEGER NOT NULL DEFAULT 0,
                    provider TEXT NOT NULL DEFAULT 'zero_token',
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    cost_usd REAL NOT NULL DEFAULT 0.0,
                    latency_ms REAL NOT NULL DEFAULT 0.0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ai_day ON ai_usage_log(day);
                CREATE INDEX IF NOT EXISTS idx_ai_month ON ai_usage_log(month);

                CREATE TABLE IF NOT EXISTS ai_response_cache (
                    cache_key TEXT PRIMARY KEY,
                    response_json TEXT NOT NULL,
                    provider TEXT NOT NULL DEFAULT 'local',
                    hits INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );

                -- 6. Mini CRM
                CREATE TABLE IF NOT EXISTS crm_customers (
                    telegram_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '',
                    phone TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'yangi', -- yangi | doimiy | ulgurji | korporativ | vip
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    requested_products_json TEXT NOT NULL DEFAULT '[]',
                    configs_json TEXT NOT NULL DEFAULT '[]',
                    proposals_json TEXT NOT NULL DEFAULT '[]',
                    orders_count INTEGER NOT NULL DEFAULT 0,
                    total_spent_uzs INTEGER NOT NULL DEFAULT 0,
                    custom_discount_pct REAL,
                    notify_consent INTEGER NOT NULL DEFAULT 0,
                    retention_days INTEGER NOT NULL DEFAULT 365,
                    notes TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS crm_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_no TEXT NOT NULL UNIQUE,
                    telegram_id TEXT NOT NULL DEFAULT '',
                    customer_name TEXT NOT NULL DEFAULT '',
                    phone TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'yangi',
                    -- yangi | narx_hisoblandi | tasdiqlash_kutilmoqda | tasdiqlandi | tayyorlanmoqda | yetkazildi | bekor_qilindi
                    items_json TEXT NOT NULL DEFAULT '[]',
                    cost_uzs INTEGER NOT NULL DEFAULT 0,
                    sell_uzs INTEGER NOT NULL DEFAULT 0,
                    profit_uzs INTEGER NOT NULL DEFAULT 0,
                    discount_uzs INTEGER NOT NULL DEFAULT 0,
                    customer_confirmed INTEGER NOT NULL DEFAULT 0,
                    source TEXT NOT NULL DEFAULT 'telegram',
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_crm_orders_status ON crm_orders(status);
                CREATE INDEX IF NOT EXISTS idx_crm_orders_tg ON crm_orders(telegram_id);

                -- 7. Smart Sales (Local Cross-Sell Compatibility Rules)
                CREATE TABLE IF NOT EXISTS cross_sell_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_category TEXT NOT NULL UNIQUE,
                    target_keywords_json TEXT NOT NULL,
                    label_uz TEXT NOT NULL,
                    priority INTEGER NOT NULL DEFAULT 1,
                    enabled INTEGER NOT NULL DEFAULT 1
                );

                -- 8. Smart Demand (Unfound Products & Restock Notifications)
                CREATE TABLE IF NOT EXISTS demand_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    normalized_key TEXT NOT NULL UNIQUE,
                    display_query TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'other',
                    request_count INTEGER NOT NULL DEFAULT 1,
                    requesters_json TEXT NOT NULL DEFAULT '[]', -- list of {telegram_id, name, notify_consent, ts}
                    status TEXT NOT NULL DEFAULT 'open', -- open | matched | notified
                    matched_product_id TEXT NOT NULL DEFAULT '',
                    matched_product_name TEXT NOT NULL DEFAULT '',
                    first_requested_at TEXT NOT NULL,
                    last_requested_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_demand_status ON demand_requests(status);

                -- 9. Smart Tender Analyses
                CREATE TABLE IF NOT EXISTS tender_analyses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    source_filename TEXT NOT NULL DEFAULT '',
                    items_count INTEGER NOT NULL DEFAULT 0,
                    matched_full INTEGER NOT NULL DEFAULT 0,
                    matched_partial INTEGER NOT NULL DEFAULT 0,
                    unmatched INTEGER NOT NULL DEFAULT 0,
                    total_uzs INTEGER NOT NULL DEFAULT 0,
                    result_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                -- 10. Smart Marketing (Cards Cache & Approval-Gated Drafts)
                CREATE TABLE IF NOT EXISTS product_cards (
                    product_id TEXT PRIMARY KEY,
                    product_name TEXT NOT NULL,
                    price_uzs INTEGER NOT NULL DEFAULT 0,
                    card_path TEXT NOT NULL,
                    card_hash TEXT NOT NULL DEFAULT '',
                    telegram_file_id TEXT NOT NULL DEFAULT '',
                    has_real_image INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS marketing_drafts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL, -- 'telegram_post' | 'new_arrivals' | 'promo' | 'weekly_top' | 'wholesale_xlsx' | 'catalog_xlsx'
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    media_path TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'draft', -- 'draft' | 'approved' | 'published' | 'rejected'
                    approved_by TEXT NOT NULL DEFAULT '',
                    published_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                -- 11. Self-Healing System Logs & Backups
                CREATE TABLE IF NOT EXISTS system_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    level TEXT NOT NULL DEFAULT 'INFO',
                    module TEXT NOT NULL DEFAULT 'core',
                    message TEXT NOT NULL,
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_logs_time ON system_logs(id DESC);

                CREATE TABLE IF NOT EXISTS backup_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    backup_id TEXT NOT NULL UNIQUE,
                    path TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )
            # Seed default cross-sell rules if empty
            for rule in DEFAULT_CROSS_SELL_RULES:
                c.execute(
                    """
                    INSERT OR IGNORE INTO cross_sell_rules
                      (source_category, target_keywords_json, label_uz, priority, enabled)
                    VALUES (?, ?, ?, ?, 1)
                    """,
                    (
                        rule["source_category"],
                        json.dumps(rule["target_keywords"], ensure_ascii=False),
                        rule["label_uz"],
                        rule["priority"],
                    ),
                )
