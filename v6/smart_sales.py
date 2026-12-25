"""
Smart Sales — 100% Local Cross-Sell & Accessory Recommendation Engine (0 AI Tokens).

Section 7 requirements:
  - Printer   -> mos kartrij, toner, qog'oz
  - Noutbuk   -> sumka, sichqoncha, sovitkich
  - Kompyuter -> monitor, klaviatura, sichqoncha
  - Router    -> LAN kabel, switch
  - UPS       -> mos akkumulyator
  - Monitor   -> HDMI yoki DisplayPort kabel
  - IP telefon -> mos adapter yoki PoE switch
  - Compatibility rules persisted in SQLite (`cross_sell_rules`).
  - Presented politely as OPTIONAL suggestions (all prices in so'm only).
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from catalog import CatalogStore, Product, format_int, strip_supplier_artifacts
from v6.db import V6Database

CATEGORY_DETECTORS = [
    ("printer", re.compile(r"(принтер|\bprinter\b|\bmfu\b|мфу|laserjet|pixma|ecotank|epson\s+l\d|canon\s+mf|hp\s+laser)", re.I)),
    ("ip_phone", re.compile(r"(ip[- ]?телефон|\bip[- ]?phone\b|yealink|grandstream|fanvil|cisco\s+ip)", re.I)),
    ("ups", re.compile(r"(\bups\b|ибп|источник\s+бесперебойного|apc\s+back|powercom|eaton)", re.I)),
    ("router", re.compile(r"(роутер|\brouter\b|wi-?fi\s+роутер|archer\s+[ac]|mikrotik\s+hap|keenetic|deco\s+[emx])", re.I)),
    ("laptop", re.compile(r"(ноутбук|\blaptop\b|\bnotebook\b|\bmacbook\b|\bvivobook\b|\bthinkpad\b|\bideapad\b|\bvictus\b|\blegion\b)", re.I)),
    ("monitor", re.compile(r"(монитор|\bmonitor\b|\b2[247][\"”]\s*(ips|va|fhd|qhd))", re.I)),
    ("pc", re.compile(r"(kompyuter|sborka|sistemnik|desktop|i[3579]-1\d{3}|ryzen\s*[3579]|rtx\s*\d{4})", re.I)),
]


def detect_cross_sell_category(text: str) -> Optional[str]:
    for cat, pat in CATEGORY_DETECTORS:
        if pat.search(text):
            return cat
    return None


class SmartSalesEngine:
    def __init__(self, db: V6Database, store: CatalogStore) -> None:
        self.db = db
        self.store = store

    def list_rules(self) -> List[Dict[str, Any]]:
        with self.db.conn() as c:
            rows = c.execute("SELECT * FROM cross_sell_rules ORDER BY priority ASC, source_category ASC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["target_keywords"] = json.loads(d.pop("target_keywords_json", "[]") or "[]")
            d["enabled"] = bool(d.get("enabled", 1))
            out.append(d)
        return out

    def upsert_rule(self, source_category: str, target_keywords: List[str], label_uz: str, enabled: bool = True) -> Dict[str, Any]:
        cat = source_category.strip().lower()
        with self.db.conn() as c:
            c.execute(
                """
                INSERT INTO cross_sell_rules (source_category, target_keywords_json, label_uz, priority, enabled)
                VALUES (?, ?, ?, 1, ?)
                ON CONFLICT(source_category) DO UPDATE SET
                  target_keywords_json=excluded.target_keywords_json,
                  label_uz=excluded.label_uz,
                  enabled=excluded.enabled
                """,
                (cat, json.dumps(target_keywords, ensure_ascii=False), label_uz[:160], 1 if enabled else 0),
            )
            row = c.execute("SELECT * FROM cross_sell_rules WHERE source_category=?", (cat,)).fetchone()
        d = dict(row)
        d["target_keywords"] = json.loads(d.pop("target_keywords_json", "[]") or "[]")
        d["enabled"] = bool(d["enabled"])
        return d

    def recommend_for_product(
        self,
        product_text: str,
        category_override: Optional[str] = None,
        exclude_categories: Optional[List[str]] = None,
        max_items: int = 3,
    ) -> Dict[str, Any]:
        """Find matching real in-stock accessories locally (0 AI tokens, prices in UZS)."""
        cat = (category_override or detect_cross_sell_category(product_text) or "").lower()
        if not cat:
            return {"category": "", "label_uz": "", "suggestions": []}

        with self.db.conn() as c:
            row = c.execute(
                "SELECT * FROM cross_sell_rules WHERE source_category=? AND enabled=1",
                (cat,),
            ).fetchone()
        if not row:
            return {"category": cat, "label_uz": "", "suggestions": []}

        keywords: List[str] = json.loads(row["target_keywords_json"] or "[]")
        excl = {e.lower() for e in (exclude_categories or [])}
        fresh = self.store.fresh_products()

        suggestions: List[Dict[str, Any]] = []
        used_names = set()
        for kw in keywords:
            if len(suggestions) >= max_items:
                break
            kw_low = kw.lower()
            if any(ex in kw_low for ex in excl):
                continue
            matches = [
                p for p in fresh
                if kw_low in p.search_text and strip_supplier_artifacts(p.name).lower() not in used_names
            ]
            if not matches:
                continue
            # Prefer affordable, reliable accessory in stock
            matches.sort(key=lambda p: (0 if p.source.lower() == "delcom" else 1, p.price if p.currency == "USD" else p.price / self.store.usd_rate))
            best = matches[0]
            clean = strip_supplier_artifacts(best.name)
            used_names.add(clean.lower())
            _usd, uzs = self.store.compute_unit_prices(best.price, best.currency, product=best)
            suggestions.append(
                {
                    "keyword": kw,
                    "name": clean,
                    "price_uzs": uzs,
                    "price_formatted": f"{format_int(uzs)} so'm",
                }
            )

        return {
            "category": cat,
            "label_uz": row["label_uz"],
            "suggestions": suggestions,
        }

    def format_optional_upsell_text(
        self,
        product_text: str,
        category_override: Optional[str] = None,
        exclude_categories: Optional[List[str]] = None,
    ) -> str:
        rec = self.recommend_for_product(
            product_text,
            category_override=category_override,
            exclude_categories=exclude_categories,
            max_items=3,
        )
        sugs = rec.get("suggestions") or []
        if not sugs:
            return ""
        lines = [f"\n💡 Qo'shimcha taklif (ixtiyoriy — {rec['label_uz']}):"]
        for s in sugs:
            lines.append(f"   • {s['name']} — {s['price_formatted']}")
        return "\n".join(lines)
