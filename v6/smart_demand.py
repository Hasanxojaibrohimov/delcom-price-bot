"""
Smart Demand — Tracking Unfound Products, Demand Scoring, and Restock Alerts.

Section 9 requirements:
  - Logs every real product request not found in the live catalog.
  - Tracks request frequency & unique customers requesting each missing product.
  - Ranks high-demand items profitable to stock in the warehouse.
  - When a new price list introduces a previously missing product:
      * Notifies admin automatically.
      * Prepares/sends notifications to customers ONLY if they gave notify_consent=True.
"""

from __future__ import annotations

import json
from datetime import datetime
from v6 import daily_sales
from typing import Any, Dict, List, Optional

from catalog import CatalogStore, Product, format_int, normalize_key, strip_supplier_artifacts
from miniapp_db import classify_product
from v6.db import V6Database, utc_now_iso


class SmartDemandTracker:
    def __init__(self, db: V6Database, store: CatalogStore) -> None:
        self.db = db
        daily_sales.setup(db)
        self.store = store

    def record_missing_product(
        self,
        query: str,
        telegram_id: str = "",
        customer_name: str = "",
        notify_consent: bool = False,
    ) -> Optional[Dict[str, Any]]:
        clean = self.store._extract_query(query)
        if not clean or len(clean) < 3:
            return None
        nkey = normalize_key(clean)[:60]
        if not nkey:
            return None

        now = utc_now_iso()
        cat = classify_product(clean)
        requester = {
            "telegram_id": str(telegram_id or ""),
            "name": str(customer_name or "")[:80],
            "notify_consent": bool(notify_consent),
            "ts": now,
        }

        with self.db.conn() as c:
            row = c.execute("SELECT * FROM demand_requests WHERE normalized_key=?", (nkey,)).fetchone()
            if row is None:
                reqs = [requester] if telegram_id else []
                c.execute(
                    """
                    INSERT INTO demand_requests
                      (normalized_key, display_query, category, request_count, requesters_json,
                       status, first_requested_at, last_requested_at)
                    VALUES (?, ?, ?, 1, ?, 'open', ?, ?)
                    """,
                    (nkey, clean[:140], cat, json.dumps(reqs, ensure_ascii=False), now, now),
                )
            else:
                cur = dict(row)
                reqs: List[Dict[str, Any]] = json.loads(cur.get("requesters_json") or "[]")
                if telegram_id:
                    existing = next((r for r in reqs if r.get("telegram_id") == str(telegram_id)), None)
                    if existing:
                        existing["ts"] = now
                        if notify_consent:
                            existing["notify_consent"] = True
                    else:
                        reqs.append(requester)
                c.execute(
                    """
                    UPDATE demand_requests
                    SET request_count = request_count + 1,
                        requesters_json = ?,
                        last_requested_at = ?,
                        status = CASE WHEN status = 'notified' THEN 'open' ELSE status END
                    WHERE normalized_key=?
                    """,
                    (json.dumps(reqs[-100:], ensure_ascii=False), now, nkey),
                )
            daily_sales.count_request(c, nkey, clean, datetime.now(daily_sales.TASHKENT_TZ))
            saved = c.execute("SELECT * FROM demand_requests WHERE normalized_key=?", (nkey,)).fetchone()
        return self._row_to_demand(dict(saved))

    def set_customer_notify_consent(self, demand_id: int, telegram_id: str, consent: bool = True) -> bool:
        with self.db.conn() as c:
            row = c.execute("SELECT requesters_json FROM demand_requests WHERE id=?", (int(demand_id),)).fetchone()
            if not row:
                return False
            reqs = json.loads(row["requesters_json"] or "[]")
            found = False
            for r in reqs:
                if r.get("telegram_id") == str(telegram_id):
                    r["notify_consent"] = bool(consent)
                    found = True
            if not found:
                reqs.append({"telegram_id": str(telegram_id), "name": "", "notify_consent": bool(consent), "ts": utc_now_iso()})
            c.execute(
                "UPDATE demand_requests SET requesters_json=? WHERE id=?",
                (json.dumps(reqs, ensure_ascii=False), int(demand_id)),
            )
        return True

    def list_demands(self, status: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        with self.db.conn() as c:
            if status in ("open", "matched", "notified"):
                rows = c.execute(
                    "SELECT * FROM demand_requests WHERE status=? ORDER BY request_count DESC, last_requested_at DESC LIMIT ?",
                    (status, max(1, min(300, int(limit)))),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM demand_requests ORDER BY request_count DESC, last_requested_at DESC LIMIT ?",
                    (max(1, min(300, int(limit))),),
                ).fetchall()
        return [self._row_to_demand(dict(r)) for r in rows]

    def check_restock_matches(self) -> List[Dict[str, Any]]:
        """
        Scan all 'open' demand requests against the updated live CatalogStore.
        Returns newly matched items along with consenting customers to notify!
        """
        open_demands = self.list_demands(status="open", limit=200)
        newly_matched: List[Dict[str, Any]] = []

        for d in open_demands:
            q = d["display_query"]
            tokens = [w for w in q.split() if len(w) >= 2]
            if not tokens:
                continue
            hits = self.store._search(q, tokens, limit=1)
            if not hits:
                continue
            prod = hits[0]
            clean_name = strip_supplier_artifacts(prod.name)
            _u, sell_uzs = self.store.compute_unit_prices(prod.price, prod.currency, product=prod)
            consenting = [
                r for r in d.get("requesters", [])
                if r.get("notify_consent") and r.get("telegram_id")
            ]

            with self.db.conn() as c:
                c.execute(
                    """
                    UPDATE demand_requests
                    SET status='matched', matched_product_id=?, matched_product_name=?
                    WHERE id=?
                    """,
                    (prod.sku, clean_name, d["id"]),
                )

            newly_matched.append(
                {
                    "demand_id": d["id"],
                    "requested_query": q,
                    "request_count": d["request_count"],
                    "unique_customers": d["unique_customers"],
                    "matched_product": clean_name,
                    "matched_source": prod.source,
                    "sell_uzs": sell_uzs,
                    "price_formatted": f"{format_int(sell_uzs)} so'm",
                    "consenting_customers": consenting,
                }
            )
        return newly_matched

    def mark_notified(self, demand_id: int) -> None:
        with self.db.conn() as c:
            c.execute("UPDATE demand_requests SET status='notified' WHERE id=?", (int(demand_id),))

    def get_summary(self) -> Dict[str, Any]:
        all_d = self.list_demands(limit=200)
        open_d = [d for d in all_d if d["status"] == "open"]
        matched_d = [d for d in all_d if d["status"] == "matched"]
        return {
            "total_tracked": len(all_d),
            "open_count": len(open_d),
            "matched_count": len(matched_d),
            "top_demanded": open_d[:15],
            "stock_recommendations": [
                {
                    "query": d["display_query"],
                    "category": d["category"],
                    "requests": d["request_count"],
                    "unique_customers": d["unique_customers"],
                    "priority": "Yuqori 🔥" if d["request_count"] >= 3 or d["unique_customers"] >= 2 else "O'rta",
                }
                for d in open_d[:10]
            ],
        }

    @staticmethod
    def _row_to_demand(r: Dict[str, Any]) -> Dict[str, Any]:
        reqs = json.loads(r.pop("requesters_json", "[]") or "[]")
        unique_ids = {x.get("telegram_id") for x in reqs if x.get("telegram_id")}
        r["requesters"] = reqs
        r["unique_customers"] = max(len(unique_ids), 1 if r["request_count"] > 0 else 0)
        r["consenting_count"] = sum(1 for x in reqs if x.get("notify_consent"))
        return r
