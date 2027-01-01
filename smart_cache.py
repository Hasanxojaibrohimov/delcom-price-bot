"""
AIDelcom V5 — Smart Cache, Delta Sync State, Telemetry Store & API Protection Guard.

Backed by a lightweight local SQLite database (WAL mode) inside DATA_DIR/v5_cache.db:
  1. Smart Query Cache (auto-invalidated on price list upload or USD rate / margin change)
  2. Persistent Product Technical Specs Cache (never re-parses unchanged products)
  3. Technical Analog Cache (reuses previously discovered analogs with 0 AI tokens)
  4. Delta Sync State (SHA-256 file deduplication + Telegram last_post_id incremental cursor)
  5. Admin Monitoring Telemetry (daily/monthly requests, Level 0 vs AI, tokens, cost per model,
     cache hit rate, avg latency, saved tokens vs full-AI baseline)
  6. API Protection Guard (per-user rate limits, daily/monthly cost caps, in-flight request
     deduplication/coalescing, zero infinite retries, local fallback on exhaustion)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional, Tuple

TASHKENT_TZ = timezone(timedelta(hours=5))

# Approximate per-1M token pricing (USD) for cost accounting & budget guards.
# Free tiers are tracked with $0.00 actual cost while still counting tokens & free quota.
MODEL_PRICING_PER_1M: Dict[str, Tuple[float, float]] = {
    # (input_usd_per_1m, output_usd_per_1m)
    "local_nlu": (0.0, 0.0),
    "local_cache": (0.0, 0.0),
    "local_rules": (0.0, 0.0),
    "llama-3.1-8b-instant": (0.0, 0.0),          # Groq free tier
    "llama-3.3-70b-versatile": (0.0, 0.0),       # Groq free tier
    "gemini-2.0-flash-lite": (0.0, 0.0),         # Gemini AI Studio free tier
    "gemini-2.0-flash": (0.0, 0.0),              # Gemini AI Studio free tier
    "gemini-2.5-flash": (0.15, 0.60),            # Gemini paid / fallback reference
    "gemini-2.5-pro": (1.25, 10.00),             # Gemini Pro paid reference
    "meta-llama/llama-3.3-70b-instruct:free": (0.0, 0.0),
    "google/gemma-3-12b-it:free": (0.0, 0.0),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
}

# Realistic naive full-AI baseline tokens per query when the entire catalog / long prompt / history
# was sent to an LLM without Level 0 routing, context trimming, or caching.
NAIVE_BASELINE_TOKENS: Dict[str, Tuple[int, int]] = {
    # query_type: (baseline_input_tokens, baseline_output_tokens)
    "price_search": (2800, 220),
    "stock_check": (2600, 180),
    "price_compare": (3400, 350),
    "multi_quote": (4200, 480),
    "budget_build": (5200, 620),
    "followup": (3600, 420),
    "analog": (4600, 450),
    "table_export": (3200, 500),
    "mixed_nlu": (3800, 320),
    "tender": (6500, 900),
    "other": (2500, 200),
}


def estimate_tokens(text: str) -> int:
    """Fast, deterministic token estimator (~3.6 chars/token for mixed Uzbek/Russian/English)."""
    if not text:
        return 0
    return max(1, int(round(len(text) / 3.6)))


def estimate_model_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    m = str(model or "").strip().lower()
    if (
        not m
        or m.endswith(":free")
        or m == "openrouter/free"
        or m.startswith(("local_", "zero_token", "ollama/", "@cf/", "openai/gpt-oss-"))
    ):
        return 0.0
    in_rate, out_rate = MODEL_PRICING_PER_1M.get(model, (0.20, 0.80))
    return round((input_tokens * in_rate + output_tokens * out_rate) / 1_000_000.0, 6)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()


def _today_uz() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d")


def _month_uz() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%Y-%m")


class SmartCacheStore:
    """SQLite-backed Smart Cache, Sync Cursor, Spec Store, and Admin Telemetry DB."""

    def __init__(self, db_path: str = "data/v5_cache.db") -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._conn() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS v5_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS query_cache (
                    cache_key TEXT PRIMARY KEY,
                    catalog_ver INTEGER NOT NULL,
                    price_ver INTEGER NOT NULL,
                    level INTEGER NOT NULL DEFAULT 0,
                    provider TEXT NOT NULL DEFAULT 'local_nlu',
                    response_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    hits INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS product_specs_cache (
                    product_hash TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    sku TEXT NOT NULL,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    specs_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS analog_cache (
                    query_sig TEXT PRIMARY KEY,
                    catalog_ver INTEGER NOT NULL,
                    price_ver INTEGER NOT NULL,
                    target_name TEXT NOT NULL,
                    analogs_json TEXT NOT NULL,
                    provider TEXT NOT NULL DEFAULT 'local_rules',
                    created_at REAL NOT NULL,
                    hits INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS sync_state (
                    source_key TEXT PRIMARY KEY,
                    file_hash TEXT NOT NULL DEFAULT '',
                    last_post_id INTEGER NOT NULL DEFAULT 0,
                    item_hashes_json TEXT NOT NULL DEFAULT '{}',
                    last_items_json TEXT NOT NULL DEFAULT '[]',
                    stats_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS telemetry_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    day_uz TEXT NOT NULL,
                    month_uz TEXT NOT NULL,
                    ts REAL NOT NULL,
                    user_id TEXT NOT NULL DEFAULT '',
                    query_type TEXT NOT NULL DEFAULT 'price_search',
                    level INTEGER NOT NULL DEFAULT 0,
                    provider TEXT NOT NULL DEFAULT 'local_nlu',
                    model TEXT NOT NULL DEFAULT 'local_nlu',
                    cache_hit INTEGER NOT NULL DEFAULT 0,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    baseline_tokens INTEGER NOT NULL DEFAULT 0,
                    saved_tokens INTEGER NOT NULL DEFAULT 0,
                    cost_usd REAL NOT NULL DEFAULT 0.0,
                    latency_ms REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'ok'
                );

                CREATE INDEX IF NOT EXISTS idx_tel_day ON telemetry_events(day_uz);
                CREATE INDEX IF NOT EXISTS idx_tel_month ON telemetry_events(month_uz);
                CREATE INDEX IF NOT EXISTS idx_qcache_ver ON query_cache(catalog_ver, price_ver);
                """
            )
            for k, default in (("catalog_ver", "1"), ("price_ver", "1")):
                conn.execute("INSERT OR IGNORE INTO v5_meta(key, value) VALUES (?, ?)", (k, default))

    # ------------------------------------------------------------------
    # Version management (cache invalidation on new price list / rate)
    # ------------------------------------------------------------------
    def get_versions(self) -> Tuple[int, int]:
        with self._lock, self._conn() as conn:
            rows = conn.execute("SELECT key, value FROM v5_meta WHERE key IN ('catalog_ver', 'price_ver')").fetchall()
            m = {r["key"]: int(r["value"]) for r in rows}
            return m.get("catalog_ver", 1), m.get("price_ver", 1)

    def invalidate_catalog_cache(self, reason: str = "price_sync") -> int:
        """Called whenever new prices/stocks arrive; immediately invalidates stale price caches."""
        with self._lock, self._conn() as conn:
            cur = conn.execute("SELECT value FROM v5_meta WHERE key='catalog_ver'").fetchone()
            new_ver = (int(cur["value"]) if cur else 1) + 1
            conn.execute("INSERT OR REPLACE INTO v5_meta(key, value) VALUES ('catalog_ver', ?)", (str(new_ver),))
            conn.execute("INSERT OR REPLACE INTO v5_meta(key, value) VALUES ('last_invalidation_reason', ?)", (reason,))
            # Prune outdated query_cache and analog_cache rows so stale prices can never be served
            conn.execute("DELETE FROM query_cache WHERE catalog_ver < ?", (new_ver,))
            conn.execute("DELETE FROM analog_cache WHERE catalog_ver < ?", (new_ver,))
            return new_ver

    def invalidate_price_cache(self, reason: str = "rate_or_margin_change") -> int:
        """Called whenever USD rate, markup, or currency display changes."""
        with self._lock, self._conn() as conn:
            cur = conn.execute("SELECT value FROM v5_meta WHERE key='price_ver'").fetchone()
            new_ver = (int(cur["value"]) if cur else 1) + 1
            conn.execute("INSERT OR REPLACE INTO v5_meta(key, value) VALUES ('price_ver', ?)", (str(new_ver),))
            conn.execute("INSERT OR REPLACE INTO v5_meta(key, value) VALUES ('last_price_invalidation', ?)", (reason,))
            conn.execute("DELETE FROM query_cache WHERE price_ver < ?", (new_ver,))
            conn.execute("DELETE FROM analog_cache WHERE price_ver < ?", (new_ver,))
            return new_ver

    # ------------------------------------------------------------------
    # Query Response Cache
    # ------------------------------------------------------------------
    def make_query_key(self, normalized_query: str, scope: str = "customer", currency: str = "UZS") -> str:
        cver, pver = self.get_versions()
        raw = f"v5|{scope}|{currency.upper()}|c{cver}|p{pver}|{normalized_query.strip().lower()}"
        return sha256_text(raw)[:32]

    def get_query_cache(self, cache_key: str, max_age_seconds: int = 3600 * 6) -> Optional[Dict[str, Any]]:
        cver, pver = self.get_versions()
        now = time.time()
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT response_json, created_at, level, provider FROM query_cache "
                "WHERE cache_key=? AND catalog_ver=? AND price_ver=?",
                (cache_key, cver, pver),
            ).fetchone()
            if not row:
                return None
            if now - float(row["created_at"]) > max_age_seconds:
                conn.execute("DELETE FROM query_cache WHERE cache_key=?", (cache_key,))
                return None
            conn.execute("UPDATE query_cache SET hits = hits + 1 WHERE cache_key=?", (cache_key,))
            try:
                data = json.loads(row["response_json"])
                if isinstance(data, dict):
                    data["_cached_level"] = int(row["level"])
                    data["_cached_provider"] = str(row["provider"])
                return data
            except Exception:
                return None

    def set_query_cache(
        self,
        cache_key: str,
        payload: Dict[str, Any],
        level: int = 0,
        provider: str = "local_nlu",
    ) -> None:
        cver, pver = self.get_versions()
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO query_cache"
                "(cache_key, catalog_ver, price_ver, level, provider, response_json, created_at, hits) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
                (cache_key, cver, pver, int(level), provider, json.dumps(payload, ensure_ascii=False), time.time()),
            )
            # Keep cache bounded to 4000 freshest entries
            conn.execute(
                "DELETE FROM query_cache WHERE cache_key NOT IN "
                "(SELECT cache_key FROM query_cache ORDER BY created_at DESC LIMIT 4000)"
            )

    # ------------------------------------------------------------------
    # Persistent Product Technical Specs Cache (no redundant spec parsing)
    # ------------------------------------------------------------------
    def get_product_specs(self, product_hash: str) -> Optional[Tuple[str, Dict[str, Any]]]:
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT category, specs_json FROM product_specs_cache WHERE product_hash=?",
                (product_hash,),
            ).fetchone()
            if not row:
                return None
            try:
                return str(row["category"]), json.loads(row["specs_json"])
            except Exception:
                return None

    def set_product_specs_bulk(self, rows: List[Tuple[str, str, str, str, str, Dict[str, Any]]]) -> int:
        if not rows:
            return 0
        now = time.time()
        with self._lock, self._conn() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO product_specs_cache"
                "(product_hash, source, sku, name, category, specs_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(h, src, sku, name, cat, json.dumps(sp, ensure_ascii=False), now) for h, src, sku, name, cat, sp in rows],
            )
        return len(rows)

    def count_cached_specs(self) -> int:
        with self._lock, self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM product_specs_cache").fetchone()
            return int(row["c"]) if row else 0

    # ------------------------------------------------------------------
    # Technical Analog Cache
    # ------------------------------------------------------------------
    def get_analog_cache(self, query_sig: str) -> Optional[Dict[str, Any]]:
        cver, pver = self.get_versions()
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT target_name, analogs_json, provider FROM analog_cache "
                "WHERE query_sig=? AND catalog_ver=? AND price_ver=?",
                (query_sig, cver, pver),
            ).fetchone()
            if not row:
                return None
            conn.execute("UPDATE analog_cache SET hits = hits + 1 WHERE query_sig=?", (query_sig,))
            try:
                return {
                    "target_name": str(row["target_name"]),
                    "analogs": json.loads(row["analogs_json"]),
                    "provider": str(row["provider"]),
                    "cache_hit": True,
                }
            except Exception:
                return None

    def set_analog_cache(
        self,
        query_sig: str,
        target_name: str,
        analogs: List[Dict[str, Any]],
        provider: str = "local_rules",
    ) -> None:
        cver, pver = self.get_versions()
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO analog_cache"
                "(query_sig, catalog_ver, price_ver, target_name, analogs_json, provider, created_at, hits) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
                (
                    query_sig,
                    cver,
                    pver,
                    target_name,
                    json.dumps(analogs, ensure_ascii=False),
                    provider,
                    time.time(),
                ),
            )

    # ------------------------------------------------------------------
    # Delta Price List Sync State (File Hash + Telegram last_post_id)
    # ------------------------------------------------------------------
    def get_sync_state(self, source_key: str) -> Dict[str, Any]:
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT file_hash, last_post_id, item_hashes_json, last_items_json, stats_json, updated_at "
                "FROM sync_state WHERE source_key=?",
                (source_key,),
            ).fetchone()
            if not row:
                return {
                    "file_hash": "",
                    "last_post_id": 0,
                    "item_hashes": {},
                    "last_items": [],
                    "stats": {},
                    "updated_at": "",
                }
            return {
                "file_hash": str(row["file_hash"] or ""),
                "last_post_id": int(row["last_post_id"] or 0),
                "item_hashes": json.loads(row["item_hashes_json"] or "{}"),
                "last_items": json.loads(row["last_items_json"] or "[]"),
                "stats": json.loads(row["stats_json"] or "{}"),
                "updated_at": str(row["updated_at"] or ""),
            }

    def save_sync_state(
        self,
        source_key: str,
        *,
        file_hash: Optional[str] = None,
        last_post_id: Optional[int] = None,
        item_hashes: Optional[Dict[str, str]] = None,
        last_items: Optional[List[Dict[str, Any]]] = None,
        stats: Optional[Dict[str, Any]] = None,
        updated_at: Optional[str] = None,
    ) -> None:
        cur = self.get_sync_state(source_key)
        f_hash = cur["file_hash"] if file_hash is None else file_hash
        post_id = cur["last_post_id"] if last_post_id is None else max(int(last_post_id), cur["last_post_id"])
        i_hashes = cur["item_hashes"] if item_hashes is None else item_hashes
        l_items = cur["last_items"] if last_items is None else last_items
        st = cur["stats"] if stats is None else stats
        upd = updated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO sync_state"
                "(source_key, file_hash, last_post_id, item_hashes_json, last_items_json, stats_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    source_key,
                    f_hash,
                    post_id,
                    json.dumps(i_hashes, ensure_ascii=False),
                    json.dumps(l_items, ensure_ascii=False),
                    json.dumps(st, ensure_ascii=False),
                    upd,
                ),
            )

    def get_all_sync_stats(self) -> Dict[str, Any]:
        with self._lock, self._conn() as conn:
            rows = conn.execute("SELECT source_key, file_hash, last_post_id, stats_json, updated_at FROM sync_state").fetchall()
            out: Dict[str, Any] = {}
            for r in rows:
                out[str(r["source_key"])] = {
                    "file_hash": str(r["file_hash"] or "")[:12],
                    "last_post_id": int(r["last_post_id"] or 0),
                    "stats": json.loads(r["stats_json"] or "{}"),
                    "updated_at": str(r["updated_at"] or ""),
                }
            return out

    # ------------------------------------------------------------------
    # Telemetry & Admin Monitoring
    # ------------------------------------------------------------------
    def record_telemetry(
        self,
        *,
        user_id: str = "",
        query_type: str = "price_search",
        level: int = 0,
        provider: str = "local_nlu",
        model: str = "local_nlu",
        cache_hit: bool = False,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost_usd: Optional[float] = None,
        latency_ms: float = 0.0,
        status: str = "ok",
    ) -> None:
        base_in, base_out = NAIVE_BASELINE_TOKENS.get(query_type, NAIVE_BASELINE_TOKENS["other"])
        baseline_tokens = base_in + base_out
        actual_tokens = max(0, int(input_tokens)) + max(0, int(output_tokens))
        saved_tokens = max(0, baseline_tokens - actual_tokens)
        calc_cost = estimate_model_cost(model, input_tokens, output_tokens) if cost_usd is None else float(cost_usd)

        with self._lock, self._conn() as conn:
            conn.execute(
                """
                INSERT INTO telemetry_events
                (day_uz, month_uz, ts, user_id, query_type, level, provider, model, cache_hit,
                 input_tokens, output_tokens, baseline_tokens, saved_tokens, cost_usd, latency_ms, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _today_uz(),
                    _month_uz(),
                    time.time(),
                    str(user_id or "")[:64],
                    str(query_type or "other")[:40],
                    int(level),
                    str(provider or "local_nlu")[:64],
                    str(model or "local_nlu")[:80],
                    1 if cache_hit else 0,
                    int(input_tokens),
                    int(output_tokens),
                    int(baseline_tokens),
                    int(saved_tokens),
                    round(calc_cost, 6),
                    round(float(latency_ms), 2),
                    str(status or "ok")[:40],
                ),
            )

    def get_cost_totals(self, day_uz: Optional[str] = None, month_uz: Optional[str] = None) -> Dict[str, Any]:
        day = day_uz or _today_uz()
        month = month_uz or _month_uz()
        with self._lock, self._conn() as conn:
            d_row = conn.execute(
                "SELECT COALESCE(SUM(cost_usd),0) AS c, COALESCE(SUM(input_tokens + output_tokens),0) AS t "
                "FROM telemetry_events WHERE day_uz=?",
                (day,),
            ).fetchone()
            m_row = conn.execute(
                "SELECT COALESCE(SUM(cost_usd),0) AS c, COALESCE(SUM(input_tokens + output_tokens),0) AS t "
                "FROM telemetry_events WHERE month_uz=?",
                (month,),
            ).fetchone()
            return {
                "daily_cost_usd": round(float(d_row["c"]), 6),
                "daily_tokens": int(d_row["t"]),
                "monthly_cost_usd": round(float(m_row["c"]), 6),
                "monthly_tokens": int(m_row["t"]),
            }

    def get_user_ai_calls_today(self, user_id: str) -> int:
        if not user_id:
            return 0
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM telemetry_events WHERE day_uz=? AND user_id=? AND level > 0 AND cache_hit = 0",
                (_today_uz(), str(user_id)),
            ).fetchone()
            return int(row["c"]) if row else 0

    def get_monitoring_report(
        self,
        day_uz: Optional[str] = None,
        daily_cost_limit_usd: float = 1.0,
        monthly_cost_limit_usd: float = 15.0,
    ) -> Dict[str, Any]:
        """Return all 9 Admin Monitoring metrics + per-model breakdown + sync & cache stats."""
        day = day_uz or _today_uz()
        month = day[:7]
        with self._lock, self._conn() as conn:
            agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_req,
                    SUM(CASE WHEN level = 0 OR cache_hit = 1 THEN 1 ELSE 0 END) AS non_ai_req,
                    SUM(CASE WHEN level > 0 AND cache_hit = 0 THEN 1 ELSE 0 END) AS ai_calls,
                    SUM(CASE WHEN level = 1 AND cache_hit = 0 THEN 1 ELSE 0 END) AS level1_calls,
                    SUM(CASE WHEN level = 2 AND cache_hit = 0 THEN 1 ELSE 0 END) AS level2_calls,
                    COALESCE(SUM(input_tokens), 0) AS in_tok,
                    COALESCE(SUM(output_tokens), 0) AS out_tok,
                    COALESCE(SUM(baseline_tokens), 0) AS base_tok,
                    COALESCE(SUM(saved_tokens), 0) AS saved_tok,
                    COALESCE(SUM(cost_usd), 0.0) AS day_cost,
                    SUM(CASE WHEN cache_hit = 1 THEN 1 ELSE 0 END) AS cache_hits,
                    AVG(latency_ms) AS avg_lat,
                    AVG(CASE WHEN level = 0 OR cache_hit = 1 THEN latency_ms END) AS l0_lat,
                    AVG(CASE WHEN level > 0 AND cache_hit = 0 THEN latency_ms END) AS ai_lat
                FROM telemetry_events
                WHERE day_uz = ?
                """,
                (day,),
            ).fetchone()

            month_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS m_req,
                    COALESCE(SUM(cost_usd), 0.0) AS m_cost,
                    COALESCE(SUM(input_tokens + output_tokens), 0) AS m_tok,
                    COALESCE(SUM(saved_tokens), 0) AS m_saved
                FROM telemetry_events
                WHERE month_uz = ?
                """,
                (month,),
            ).fetchone()

            model_rows = conn.execute(
                """
                SELECT
                    model,
                    provider,
                    level,
                    COUNT(*) AS calls,
                    COALESCE(SUM(input_tokens), 0) AS in_tok,
                    COALESCE(SUM(output_tokens), 0) AS out_tok,
                    COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
                    AVG(latency_ms) AS avg_lat
                FROM telemetry_events
                WHERE day_uz = ?
                GROUP BY model, provider, level
                ORDER BY calls DESC
                """,
                (day,),
            ).fetchall()

            qcache_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM query_cache").fetchone()["c"])
            acache_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM analog_cache").fetchone()["c"])
            scache_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM product_specs_cache").fetchone()["c"])

        total_req = int(agg["total_req"] or 0)
        non_ai_req = int(agg["non_ai_req"] or 0)
        ai_calls = int(agg["ai_calls"] or 0)
        cache_hits = int(agg["cache_hits"] or 0)
        cache_misses = max(0, total_req - cache_hits)
        in_tok = int(agg["in_tok"] or 0)
        out_tok = int(agg["out_tok"] or 0)
        base_tok = int(agg["base_tok"] or 0)
        saved_tok = int(agg["saved_tok"] or 0)
        day_cost = round(float(agg["day_cost"] or 0.0), 6)
        month_cost = round(float(month_row["m_cost"] or 0.0), 6)
        cver, pver = self.get_versions()

        non_ai_pct = round((non_ai_req / total_req * 100.0), 1) if total_req > 0 else 100.0
        cache_hit_rate = round((cache_hits / total_req * 100.0), 1) if total_req > 0 else 0.0
        savings_pct = round((saved_tok / base_tok * 100.0), 1) if base_tok > 0 else 0.0

        cost_by_model = [
            {
                "model": str(r["model"]),
                "provider": str(r["provider"]),
                "level": int(r["level"]),
                "calls": int(r["calls"]),
                "input_tokens": int(r["in_tok"]),
                "output_tokens": int(r["out_tok"]),
                "cost_usd": round(float(r["cost_usd"] or 0.0), 6),
                "avg_latency_ms": round(float(r["avg_lat"] or 0.0), 1),
            }
            for r in model_rows
        ]

        return {
            "date": day,
            "month": month,
            "daily_requests": total_req,
            "non_ai_requests": non_ai_req,
            "non_ai_pct": non_ai_pct,
            "ai_calls": ai_calls,
            "level1_calls": int(agg["level1_calls"] or 0),
            "level2_calls": int(agg["level2_calls"] or 0),
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
            "baseline_tokens": base_tok,
            "saved_tokens": saved_tok,
            "token_savings_pct": savings_pct,
            "daily_cost_usd": day_cost,
            "monthly_cost_usd": month_cost,
            "monthly_requests": int(month_row["m_req"] or 0),
            "monthly_saved_tokens": int(month_row["m_saved"] or 0),
            "daily_cost_limit_usd": daily_cost_limit_usd,
            "monthly_cost_limit_usd": monthly_cost_limit_usd,
            "cache_hits": cache_hits,
            "cache_misses": cache_misses,
            "cache_hit_rate_pct": cache_hit_rate,
            "avg_latency_ms": round(float(agg["avg_lat"] or 0.0), 1),
            "level0_avg_latency_ms": round(float(agg["l0_lat"] or 0.0), 1),
            "ai_avg_latency_ms": round(float(agg["ai_lat"] or 0.0), 1),
            "cost_by_model": cost_by_model,
            "cache_entries": {
                "query_cache": qcache_cnt,
                "analog_cache": acache_cnt,
                "product_specs_cache": scache_cnt,
                "catalog_ver": cver,
                "price_ver": pver,
            },
            "sync_state": self.get_all_sync_stats(),
        }


class APIGuard:
    """
    Protects AI APIs and server resources:
      - Per-user sliding window request limit (requests/minute)
      - Per-user daily AI call limit
      - Daily & monthly cost limits + daily token limit
      - In-flight request coalescing (deduplicates identical concurrent requests)
      - Zero infinite retries (MAX_RETRIES = 1)
      - Graceful fallback to local search when AI quota/budget is reached
    """

    MAX_RETRIES = 1

    def __init__(self, cache_store: SmartCacheStore) -> None:
        self.cache = cache_store
        self.user_rpm_limit = int(os.environ.get("USER_RATE_LIMIT_PER_MIN", "30"))
        self.user_daily_ai_limit = int(os.environ.get("USER_AI_LIMIT_PER_DAY", "40"))
        self.daily_cost_limit_usd = float(os.environ.get("DAILY_AI_COST_LIMIT_USD", "1.0"))
        self.monthly_cost_limit_usd = float(os.environ.get("MONTHLY_AI_COST_LIMIT_USD", "15.0"))
        self.daily_token_limit = int(os.environ.get("DAILY_AI_TOKEN_LIMIT", "500000"))

        self._lock = threading.RLock()
        self._user_hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._inflight: Dict[str, asyncio.Future] = {}
        self.coalesced_count: int = 0
        self.rate_limited_count: int = 0
        self.budget_fallback_count: int = 0

    def check_user_rate_limit(self, user_id: str) -> Tuple[bool, str]:
        """Allow up to user_rpm_limit requests per 60 seconds per user."""
        if not user_id or self.user_rpm_limit <= 0:
            return True, "ok"
        now = time.time()
        with self._lock:
            if len(self._user_hits) > 1000:
                stale_keys = [
                    uid for uid, hits in self._user_hits.items()
                    if not hits or (now - hits[-1]) > 120.0
                ]
                for uid in stale_keys:
                    self._user_hits.pop(uid, None)
            dq = self._user_hits[str(user_id)]
            while dq and now - dq[0] > 60.0:
                dq.popleft()
            if len(dq) >= self.user_rpm_limit:
                self.rate_limited_count += 1
                return False, "user_rate_limit_exceeded"
            dq.append(now)
            return True, "ok"

    def allow_ai_call(self, user_id: str = "", estimated_cost_usd: float = 0.0) -> Tuple[bool, str]:
        """Check whether an AI API call is allowed under user/daily/monthly limits.
        When False is returned, callers MUST fall back to Level 0 local search."""
        totals = self.cache.get_cost_totals()
        if self.daily_cost_limit_usd > 0 and (totals["daily_cost_usd"] + estimated_cost_usd) > self.daily_cost_limit_usd:
            self.budget_fallback_count += 1
            return False, "daily_cost_limit_reached"
        if self.monthly_cost_limit_usd > 0 and (totals["monthly_cost_usd"] + estimated_cost_usd) > self.monthly_cost_limit_usd:
            self.budget_fallback_count += 1
            return False, "monthly_cost_limit_reached"
        if self.daily_token_limit > 0 and totals["daily_tokens"] >= self.daily_token_limit:
            self.budget_fallback_count += 1
            return False, "daily_token_limit_reached"
        if user_id and self.user_daily_ai_limit > 0:
            used = self.cache.get_user_ai_calls_today(str(user_id))
            if used >= self.user_daily_ai_limit:
                self.budget_fallback_count += 1
                return False, "user_daily_ai_limit_reached"
        return True, "ok"

    async def coalesce(self, key: str, coro_factory: Callable[[], Awaitable[Any]]) -> Tuple[Any, bool]:
        """Merge concurrent identical requests so only 1 execution runs.
        Returns (result, was_coalesced)."""
        existing = self._inflight.get(key)
        if existing is not None and not existing.done():
            self.coalesced_count += 1
            return await asyncio.shield(existing), True

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._inflight[key] = fut
        try:
            res = await coro_factory()
            if not fut.done():
                fut.set_result(res)
            return res, False
        except Exception as exc:
            if not fut.done():
                fut.set_exception(exc)
            raise
        finally:
            if self._inflight.get(key) is fut:
                del self._inflight[key]

    def status_summary(self) -> Dict[str, Any]:
        totals = self.cache.get_cost_totals()
        return {
            "user_rpm_limit": self.user_rpm_limit,
            "user_daily_ai_limit": self.user_daily_ai_limit,
            "daily_cost_limit_usd": self.daily_cost_limit_usd,
            "monthly_cost_limit_usd": self.monthly_cost_limit_usd,
            "daily_token_limit": self.daily_token_limit,
            "daily_cost_used_usd": totals["daily_cost_usd"],
            "monthly_cost_used_usd": totals["monthly_cost_usd"],
            "daily_tokens_used": totals["daily_tokens"],
            "coalesced_requests": self.coalesced_count,
            "rate_limited_requests": self.rate_limited_count,
            "budget_fallbacks": self.budget_fallback_count,
            "max_retries": self.MAX_RETRIES,
        }
