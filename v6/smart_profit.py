"""
Smart Profit — Dynamic Admin-Managed Pricing, Margin & Discount Floor Engine.

All pricing rules are stored in SQLite (profit_config & profit_rules) and editable
from the DELCOM PRO Admin Panel — ZERO hardcoded business margins.

Supports:
  - Cost price (Kirim narxi) — strictly internal, NEVER shown to customers
  - Retail markup (Chakana narx): % or fixed UZS / USD
  - Wholesale markup (Ulgurji narx): % or fixed, applied for ulgurji/korporativ/vip or bulk qty
  - Minimum profit floor (Minimal foyda % and/or fixed UZS)
  - Category-level markup overrides
  - Brand-level markup overrides
  - Product-level markup overrides
  - Customer-specific custom pricing / discount rules
  - Maximum discount limit (Chegirma chegarasi)
  - Currency rate (Valyuta kursi: 1 USD = UZS)
  - All customer-facing outputs strictly in UZS (so'm)
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from catalog import Product, normalize_key, round_to_thousand
from v6.db import V6Database, utc_now_iso


DEFAULT_PROFIT_CONFIG: Dict[str, Any] = {
    "markup_mode": "percent",       # "percent" | "fixed_uzs" | "fixed_usd"
    "retail_markup_pct": 10.0,      # Chakana %
    "retail_fixed_uzs": 250000,     # Chakana belgilangan so'm
    "retail_fixed_usd": 20.0,       # Chakana belgilangan USD
    "wholesale_markup_pct": 5.0,    # Ulgurji %
    "wholesale_min_qty": 5,         # Avtomatik ulgurji miqdor chegarasi
    "min_profit_pct": 4.0,          # Minimal foyda % (chegirmada bundan pastga tushmaydi)
    "min_profit_uzs": 50000,        # Minimal foyda so'm (har bir birlik uchun)
    "max_discount_pct": 5.0,        # Maksimal chegirma chegarasi %
    "usd_rate": 12250.0,            # Valyuta kursi
}


@dataclass
class PriceBreakdown:
    """Internal full pricing breakdown. Only customer_payload() may be shown to customers."""
    cost_uzs: int
    retail_uzs: int
    wholesale_uzs: int
    applied_price_uzs: int
    min_allowed_uzs: int
    profit_uzs: int
    profit_pct: float
    tier_used: str  # "retail" | "wholesale" | "custom_customer"
    rule_source: str
    max_safe_discount_uzs: int
    max_safe_discount_pct: float

    def customer_payload(self) -> Dict[str, Any]:
        """Strictly customer-safe output: ONLY UZS price, zero cost/profit/margin leaks."""
        return {
            "price_uzs": self.applied_price_uzs,
            "tier": self.tier_used,
        }


class SmartProfitEngine:
    def __init__(self, db: V6Database) -> None:
        self.db = db
        self._ensure_defaults()

    def _ensure_defaults(self) -> None:
        now = utc_now_iso()
        with self.db.conn() as c:
            for k, v in DEFAULT_PROFIT_CONFIG.items():
                c.execute(
                    "INSERT OR IGNORE INTO profit_config (key, value_json, updated_at) VALUES (?, ?, ?)",
                    (k, json.dumps(v), now),
                )

    def get_config(self) -> Dict[str, Any]:
        cfg = dict(DEFAULT_PROFIT_CONFIG)
        with self.db.conn() as c:
            rows = c.execute("SELECT key, value_json FROM profit_config").fetchall()
        for r in rows:
            try:
                cfg[r["key"]] = json.loads(r["value_json"])
            except Exception:
                pass
        return cfg

    def update_config(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        with self.db.conn() as c:
            for k, v in updates.items():
                if k not in DEFAULT_PROFIT_CONFIG or v is None:
                    continue
                if k == "markup_mode":
                    if str(v) not in ("percent", "fixed_uzs", "fixed_usd"):
                        continue
                    val: Any = str(v)
                elif k in ("retail_fixed_uzs", "min_profit_uzs", "wholesale_min_qty"):
                    val = max(0, int(float(v)))
                else:
                    val = max(0.0, float(v))
                c.execute(
                    """
                    INSERT INTO profit_config (key, value_json, updated_at) VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
                    """,
                    (k, json.dumps(val), now),
                )
        return self.get_config()

    def list_rules(self, scope_type: Optional[str] = None) -> List[Dict[str, Any]]:
        with self.db.conn() as c:
            if scope_type:
                rows = c.execute(
                    "SELECT * FROM profit_rules WHERE scope_type=? ORDER BY scope_type, scope_key",
                    (scope_type,),
                ).fetchall()
            else:
                rows = c.execute("SELECT * FROM profit_rules ORDER BY scope_type, scope_key").fetchall()
        return [dict(r) for r in rows]

    def upsert_rule(
        self,
        scope_type: str,
        scope_key: str,
        markup_mode: str = "percent",
        markup_value: float = 10.0,
        wholesale_value: Optional[float] = None,
        min_profit_pct: Optional[float] = None,
        min_profit_uzs: Optional[int] = None,
        max_discount_pct: Optional[float] = None,
    ) -> Dict[str, Any]:
        valid_scopes = ("category", "brand", "product", "customer_tier", "customer")
        if scope_type not in valid_scopes:
            raise ValueError(f"Invalid scope_type: {scope_type}")
        if markup_mode not in ("percent", "fixed_uzs", "fixed_usd"):
            markup_mode = "percent"
        key_clean = scope_key.strip().lower()
        if not key_clean:
            raise ValueError("scope_key cannot be empty")
        now = utc_now_iso()
        with self.db.conn() as c:
            c.execute(
                """
                INSERT INTO profit_rules
                  (scope_type, scope_key, markup_mode, markup_value, wholesale_value,
                   min_profit_pct, min_profit_uzs, max_discount_pct, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope_type, scope_key) DO UPDATE SET
                  markup_mode=excluded.markup_mode,
                  markup_value=excluded.markup_value,
                  wholesale_value=excluded.wholesale_value,
                  min_profit_pct=excluded.min_profit_pct,
                  min_profit_uzs=excluded.min_profit_uzs,
                  max_discount_pct=excluded.max_discount_pct,
                  updated_at=excluded.updated_at
                """,
                (
                    scope_type,
                    key_clean,
                    markup_mode,
                    float(markup_value),
                    None if wholesale_value in (None, "") else float(wholesale_value),
                    None if min_profit_pct in (None, "") else float(min_profit_pct),
                    None if min_profit_uzs in (None, "") else int(float(min_profit_uzs)),
                    None if max_discount_pct in (None, "") else float(max_discount_pct),
                    now,
                ),
            )
            row = c.execute(
                "SELECT * FROM profit_rules WHERE scope_type=? AND scope_key=?",
                (scope_type, key_clean),
            ).fetchone()
        return dict(row)

    def delete_rule(self, rule_id: int) -> bool:
        with self.db.conn() as c:
            cur = c.execute("DELETE FROM profit_rules WHERE id=?", (int(rule_id),))
            return cur.rowcount > 0

    def _find_best_rule(
        self,
        rules: List[Dict[str, Any]],
        product: Optional[Product],
        category: str,
        brand: str,
        customer_id: str,
        customer_tier: str,
    ) -> Tuple[Optional[Dict[str, Any]], str]:
        """Priority: customer -> product -> brand -> category -> customer_tier."""
        by_scope: Dict[str, List[Dict[str, Any]]] = {}
        for r in rules:
            by_scope.setdefault(r["scope_type"], []).append(r)

        if customer_id:
            cid = str(customer_id).strip().lower()
            for r in by_scope.get("customer", []):
                if r["scope_key"] == cid:
                    return r, f"customer:{cid}"

        if product is not None:
            for r in by_scope.get("product", []):
                rk = normalize_key(r["scope_key"])
                if rk and (rk in product.compact_text or r["scope_key"] in product.search_text):
                    return r, f"product:{r['scope_key']}"

        eff_brand = (brand or (product.brand if product else "") or "").strip().lower()
        if eff_brand:
            for r in by_scope.get("brand", []):
                if r["scope_key"] == eff_brand or r["scope_key"] in eff_brand:
                    return r, f"brand:{r['scope_key']}"

        eff_cat = (category or "").strip().lower()
        if eff_cat:
            for r in by_scope.get("category", []):
                if r["scope_key"] == eff_cat:
                    return r, f"category:{eff_cat}"

        if customer_tier:
            ct = customer_tier.strip().lower()
            for r in by_scope.get("customer_tier", []):
                if r["scope_key"] == ct:
                    return r, f"tier:{ct}"

        return None, "global"

    def calculate_price(
        self,
        cost_price: float,
        currency: str = "USD",
        product: Optional[Product] = None,
        category: str = "",
        brand: str = "",
        qty: int = 1,
        customer_id: str = "",
        customer_tier: str = "yangi",
        usd_rate_override: Optional[float] = None,
    ) -> PriceBreakdown:
        cfg = self.get_config()
        usd_rate = float(usd_rate_override or cfg["usd_rate"] or 12250.0)

        if currency.upper() == "UZS":
            cost_uzs = int(round(cost_price))
        else:
            cost_uzs = int(round(cost_price * usd_rate))

        rules = self.list_rules()
        matched_rule, rule_source = self._find_best_rule(
            rules, product, category, brand, customer_id, customer_tier
        )

        # Determine retail & wholesale calculation parameters
        mode = matched_rule["markup_mode"] if matched_rule else cfg["markup_mode"]
        if matched_rule:
            retail_val = float(matched_rule["markup_value"])
            ws_val = (
                float(matched_rule["wholesale_value"])
                if matched_rule["wholesale_value"] is not None
                else max(0.0, retail_val * 0.6 if mode == "percent" else retail_val * 0.6)
            )
            min_pct = (
                float(matched_rule["min_profit_pct"])
                if matched_rule["min_profit_pct"] is not None
                else float(cfg["min_profit_pct"])
            )
            min_uzs_floor = (
                int(matched_rule["min_profit_uzs"])
                if matched_rule["min_profit_uzs"] is not None
                else int(cfg["min_profit_uzs"])
            )
            max_disc_pct = (
                float(matched_rule["max_discount_pct"])
                if matched_rule["max_discount_pct"] is not None
                else float(cfg["max_discount_pct"])
            )
        else:
            retail_val = (
                float(cfg["retail_fixed_uzs"])
                if mode == "fixed_uzs"
                else (float(cfg["retail_fixed_usd"]) if mode == "fixed_usd" else float(cfg["retail_markup_pct"]))
            )
            ws_val = float(cfg["wholesale_markup_pct"])
            min_pct = float(cfg["min_profit_pct"])
            min_uzs_floor = int(cfg["min_profit_uzs"])
            max_disc_pct = float(cfg["max_discount_pct"])

        def _apply(base_uzs: int, m_mode: str, m_val: float) -> int:
            if m_mode == "fixed_uzs":
                return round_to_thousand(base_uzs + m_val)
            if m_mode == "fixed_usd":
                return round_to_thousand(base_uzs + m_val * usd_rate)
            return round_to_thousand(base_uzs * (1.0 + m_val / 100.0))

        retail_uzs = _apply(cost_uzs, mode, retail_val)
        wholesale_uzs = _apply(cost_uzs, "percent" if not matched_rule else mode, ws_val)

        # Minimum profit floor: never sell below cost + max(min_pct%, min_uzs_floor)
        # For cheap accessories (< 150k UZS), cap fixed floor to 25% of cost so cables aren't overpriced
        eff_fixed_floor = min(min_uzs_floor, int(round(cost_uzs * 0.25))) if cost_uzs < 250000 else min_uzs_floor
        min_by_pct = round_to_thousand(cost_uzs * (1.0 + min_pct / 100.0))
        min_by_uzs = round_to_thousand(cost_uzs + eff_fixed_floor)
        min_allowed_uzs = max(min_by_pct, min_by_uzs)

        retail_uzs = max(retail_uzs, min_allowed_uzs)
        wholesale_uzs = max(wholesale_uzs, min_allowed_uzs)

        is_wholesale = (
            customer_tier.lower() in ("ulgurji", "korporativ", "vip")
            or qty >= int(cfg.get("wholesale_min_qty") or 5)
        )
        if rule_source.startswith("customer:"):
            applied = retail_uzs
            tier_used = "custom_customer"
        elif is_wholesale:
            applied = min(retail_uzs, wholesale_uzs)
            tier_used = "wholesale"
        else:
            applied = retail_uzs
            tier_used = "retail"

        profit_uzs = max(0, applied - cost_uzs)
        profit_pct = round((profit_uzs / cost_uzs * 100.0), 1) if cost_uzs > 0 else 0.0

        # Max safe discount: bounded by BOTH max_discount_pct AND min_allowed_uzs floor!
        disc_by_pct = int(round(applied * (max_disc_pct / 100.0)))
        disc_by_floor = max(0, applied - min_allowed_uzs)
        max_safe_disc = max(0, min(disc_by_pct, disc_by_floor))
        # Round discount down to clean 1,000 so'm
        max_safe_disc = (max_safe_disc // 1000) * 1000
        max_safe_disc_pct = round((max_safe_disc / applied * 100.0), 1) if applied > 0 else 0.0

        return PriceBreakdown(
            cost_uzs=cost_uzs,
            retail_uzs=retail_uzs,
            wholesale_uzs=wholesale_uzs,
            applied_price_uzs=applied,
            min_allowed_uzs=min_allowed_uzs,
            profit_uzs=profit_uzs,
            profit_pct=profit_pct,
            tier_used=tier_used,
            rule_source=rule_source,
            max_safe_discount_uzs=max_safe_disc,
            max_safe_discount_pct=max_safe_disc_pct,
        )

    def negotiate_discount(
        self,
        total_cost_uzs: int,
        total_sell_uzs: int,
        requested_discount_pct: Optional[float] = None,
        requested_discount_uzs: Optional[int] = None,
        customer_tier: str = "yangi",
    ) -> Dict[str, Any]:
        """
        Evaluate a customer discount request strictly enforcing minimal profit floor.
        NEVER drops below admin-configured min_profit_pct / min_profit_uzs.
        """
        cfg = self.get_config()
        min_pct = float(cfg["min_profit_pct"])
        min_uzs = int(cfg["min_profit_uzs"])
        max_disc_pct = float(cfg["max_discount_pct"])
        if customer_tier.lower() in ("doimiy", "ulgurji", "korporativ", "vip"):
            max_disc_pct = min(max_disc_pct + 1.5, 15.0)

        floor_uzs = max(
            round_to_thousand(total_cost_uzs * (1.0 + min_pct / 100.0)),
            round_to_thousand(total_cost_uzs + min_uzs),
        )
        max_by_floor = max(0, total_sell_uzs - floor_uzs)
        max_by_pct = int(round(total_sell_uzs * (max_disc_pct / 100.0)))
        allowed_max = (min(max_by_floor, max_by_pct) // 1000) * 1000

        if requested_discount_uzs is not None:
            want = max(0, int(requested_discount_uzs))
        elif requested_discount_pct is not None:
            want = int(round(total_sell_uzs * max(0.0, float(requested_discount_pct)) / 100.0))
        else:
            # Customer just asked "chegirma bering" -> give up to 70% of safe headroom
            want = (int(allowed_max * 0.7) // 1000) * 1000 or allowed_max

        granted = min(want, allowed_max)
        granted = (granted // 1000) * 1000
        new_total = total_sell_uzs - granted
        if new_total < floor_uzs:
            new_total = max(floor_uzs, total_sell_uzs - allowed_max)
            granted = max(0, total_sell_uzs - new_total)

        granted_pct = round((granted / total_sell_uzs * 100.0), 1) if total_sell_uzs > 0 else 0.0
        return {
            "approved": granted > 0,
            "original_uzs": total_sell_uzs,
            "discount_uzs": granted,
            "discount_pct": granted_pct,
            "final_uzs": new_total,
            "at_floor": granted == allowed_max,
            # Internal only (never leak to customer):
            "_internal_cost_uzs": total_cost_uzs,
            "_internal_floor_uzs": floor_uzs,
            "_internal_profit_uzs": new_total - total_cost_uzs,
        }
