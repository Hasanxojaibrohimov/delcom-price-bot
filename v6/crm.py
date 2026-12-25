"""
Mini CRM — Customer Profiles, 5 Customer Categories, 7-Stage Order Pipeline,
Commercial Proposals History, and Privacy / Retention / Deletion Controls.

Section 8 requirements:
  - Customer fields: telegram_id, name, phone (only when customer provides it),
    first_seen_at, last_seen_at, requested_products, calculated_configs,
    commercial_proposals, orders, purchase_history, customer_category.
  - 5 Customer categories: yangi, doimiy, ulgurji, korporativ, vip
  - 7 Order statuses:
      * yangi (Yangi)
      * narx_hisoblandi (Narx hisoblandi)
      * tasdiqlash_kutilmoqda (Mijoz tasdiqlashi kutilmoqda)
      * tasdiqlandi (Buyurtma tasdiqlandi)
      * tayyorlanmoqda (Tayyorlanmoqda)
      * yetkazildi (Yetkazildi)
      * bekor_qilindi (Bekor qilindi)
  - Real orders require explicit customer confirmation (customer_confirmed=True).
  - Data protection: retention window cleanup & full customer deletion/anonymization.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from v6.db import V6Database, tashkent_today, utc_now_iso

CUSTOMER_CATEGORIES = ("yangi", "doimiy", "ulgurji", "korporativ", "vip")

CRM_ORDER_STATUSES = (
    "yangi",
    "narx_hisoblandi",
    "tasdiqlash_kutilmoqda",
    "tasdiqlandi",
    "tayyorlanmoqda",
    "yetkazildi",
    "bekor_qilindi",
)

CRM_ORDER_LABELS_UZ: Dict[str, str] = {
    "yangi": "Yangi",
    "narx_hisoblandi": "Narx hisoblandi",
    "tasdiqlash_kutilmoqda": "Mijoz tasdiqlashi kutilmoqda",
    "tasdiqlandi": "Buyurtma tasdiqlandi",
    "tayyorlanmoqda": "Tayyorlanmoqda",
    "yetkazildi": "Yetkazildi",
    "bekor_qilindi": "Bekor qilindi",
}

PHONE_UZ_RE = re.compile(r"(?:\+?998[\s\-]?\d{2}[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}|\b(?:90|91|93|94|95|97|98|99|33|50|77|88)[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}\b)")


def extract_phone_if_provided(text: str) -> str:
    m = PHONE_UZ_RE.search(str(text or ""))
    return m.group(0).strip() if m else ""


class MiniCRM:
    def __init__(self, db: V6Database) -> None:
        self.db = db

    def touch_customer(
        self,
        telegram_id: str,
        name: str = "",
        username: str = "",
        phone: str = "",
        requested_product: str = "",
        config_summary: Optional[Dict[str, Any]] = None,
        notify_consent: Optional[bool] = None,
    ) -> Dict[str, Any]:
        tid = str(telegram_id or "").strip()
        if not tid:
            return {}
        now = utc_now_iso()

        with self.db.conn() as c:
            row = c.execute("SELECT * FROM crm_customers WHERE telegram_id=?", (tid,)).fetchone()
            if row is None:
                req_list = [requested_product[:160]] if requested_product else []
                cfg_list = [config_summary] if config_summary else []
                c.execute(
                    """
                    INSERT INTO crm_customers
                      (telegram_id, name, username, phone, category, first_seen_at, last_seen_at,
                       requested_products_json, configs_json, proposals_json, orders_count,
                       total_spent_uzs, notify_consent, retention_days, notes)
                    VALUES (?, ?, ?, ?, 'yangi', ?, ?, ?, ?, '[]', 0, 0, ?, 365, '')
                    """,
                    (
                        tid,
                        name[:120],
                        username.lstrip("@")[:64],
                        phone[:40],
                        now,
                        now,
                        json.dumps(req_list, ensure_ascii=False),
                        json.dumps(cfg_list, ensure_ascii=False),
                        1 if notify_consent else 0,
                    ),
                )
            else:
                cur = dict(row)
                req_list = json.loads(cur.get("requested_products_json") or "[]")
                if requested_product:
                    req_list.append(requested_product[:160])
                    req_list = req_list[-30:]
                cfg_list = json.loads(cur.get("configs_json") or "[]")
                if config_summary:
                    cfg_list.append({**config_summary, "ts": now})
                    cfg_list = cfg_list[-15:]
                new_name = name[:120] if name else cur["name"]
                new_user = username.lstrip("@")[:64] if username else cur["username"]
                new_phone = phone[:40] if phone else cur["phone"]
                new_consent = (1 if notify_consent else 0) if notify_consent is not None else int(cur["notify_consent"])
                c.execute(
                    """
                    UPDATE crm_customers
                    SET name=?, username=?, phone=?, last_seen_at=?,
                        requested_products_json=?, configs_json=?, notify_consent=?
                    WHERE telegram_id=?
                    """,
                    (
                        new_name,
                        new_user,
                        new_phone,
                        now,
                        json.dumps(req_list, ensure_ascii=False),
                        json.dumps(cfg_list, ensure_ascii=False),
                        new_consent,
                        tid,
                    ),
                )
            updated = c.execute("SELECT * FROM crm_customers WHERE telegram_id=?", (tid,)).fetchone()
        return self._row_to_customer(dict(updated))

    def get_customer(self, telegram_id: str) -> Optional[Dict[str, Any]]:
        with self.db.conn() as c:
            row = c.execute("SELECT * FROM crm_customers WHERE telegram_id=?", (str(telegram_id),)).fetchone()
        return self._row_to_customer(dict(row)) if row else None

    def list_customers(self, category: Optional[str] = None, q: str = "", limit: int = 200) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if category and category in CUSTOMER_CATEGORIES:
            clauses.append("category = ?")
            params.append(category)
        if q.strip():
            like = f"%{q.strip()}%"
            clauses.append("(name LIKE ? OR phone LIKE ? OR telegram_id LIKE ? OR username LIKE ?)")
            params.extend([like, like, like, like])
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, min(500, int(limit))))
        with self.db.conn() as c:
            rows = c.execute(
                f"SELECT * FROM crm_customers {where} ORDER BY last_seen_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_customer(dict(r)) for r in rows]

    def update_customer(self, telegram_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        cur = self.get_customer(telegram_id)
        if not cur:
            return None
        cat = updates.get("category", cur["category"])
        if cat not in CUSTOMER_CATEGORIES:
            cat = cur["category"]
        disc = updates.get("custom_discount_pct", cur.get("custom_discount_pct"))
        if disc in ("", None):
            disc = None
        else:
            disc = max(0.0, min(50.0, float(disc)))
        ret_days = int(updates.get("retention_days") or cur.get("retention_days") or 365)
        notes = str(updates.get("notes") if "notes" in updates else cur.get("notes", ""))[:1000]
        phone = str(updates.get("phone") if "phone" in updates else cur.get("phone", ""))[:40]
        consent = int(bool(updates["notify_consent"])) if "notify_consent" in updates else int(cur.get("notify_consent", 0))

        with self.db.conn() as c:
            c.execute(
                """
                UPDATE crm_customers
                SET category=?, custom_discount_pct=?, retention_days=?, notes=?, phone=?, notify_consent=?
                WHERE telegram_id=?
                """,
                (cat, disc, max(7, min(3650, ret_days)), notes, phone, consent, str(telegram_id)),
            )
            row = c.execute("SELECT * FROM crm_customers WHERE telegram_id=?", (str(telegram_id),)).fetchone()
        return self._row_to_customer(dict(row)) if row else None

    def delete_customer_data(self, telegram_id: str) -> Dict[str, Any]:
        """Full privacy deletion of a customer's profile, session memory, and anonymizing orders."""
        tid = str(telegram_id)
        with self.db.conn() as c:
            cur = c.execute("DELETE FROM crm_customers WHERE telegram_id=?", (tid,))
            c.execute("DELETE FROM customer_sessions WHERE session_id=? OR customer_id=?", (tid, tid))
            c.execute(
                "UPDATE crm_orders SET customer_name='Oʻchirilgan mijoz', phone='', telegram_id='deleted' WHERE telegram_id=?",
                (tid,),
            )
        return {"ok": cur.rowcount > 0, "telegram_id": tid}

    def purge_expired_customers(self) -> int:
        """Delete customers whose last_seen_at exceeded their configured retention_days."""
        now = datetime.now(timezone.utc)
        deleted = 0
        with self.db.conn() as c:
            rows = c.execute("SELECT telegram_id, last_seen_at, retention_days FROM crm_customers").fetchall()
            for r in rows:
                try:
                    last_dt = datetime.strptime(r["last_seen_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                    if (now - last_dt).days > int(r["retention_days"] or 365):
                        c.execute("DELETE FROM crm_customers WHERE telegram_id=?", (r["telegram_id"],))
                        c.execute("DELETE FROM customer_sessions WHERE session_id=?", (r["telegram_id"],))
                        deleted += 1
                except Exception:
                    continue
        return deleted

    def record_proposal(self, telegram_id: str, title: str, total_uzs: int, items_count: int) -> None:
        tid = str(telegram_id or "").strip()
        if not tid:
            return
        self.touch_customer(tid)
        now = utc_now_iso()
        with self.db.conn() as c:
            row = c.execute("SELECT proposals_json FROM crm_customers WHERE telegram_id=?", (tid,)).fetchone()
            props = json.loads(row["proposals_json"] or "[]") if row else []
            props.append({"title": title[:120], "total_uzs": int(total_uzs), "items_count": int(items_count), "ts": now})
            props = props[-20:]
            c.execute(
                "UPDATE crm_customers SET proposals_json=?, last_seen_at=? WHERE telegram_id=?",
                (json.dumps(props, ensure_ascii=False), now, tid),
            )

    # --- 7-Stage CRM Orders ---
    def create_order(
        self,
        telegram_id: str,
        customer_name: str,
        items: List[Dict[str, Any]],
        sell_uzs: int,
        cost_uzs: int = 0,
        discount_uzs: int = 0,
        phone: str = "",
        status: str = "yangi",
        customer_confirmed: bool = False,
        source: str = "telegram",
        note: str = "",
    ) -> Dict[str, Any]:
        if status not in CRM_ORDER_STATUSES:
            status = "yangi"
        # Security Rule (Section 18): Real confirmed order requires explicit customer confirmation!
        if status in ("tasdiqlandi", "tayyorlanmoqda", "yetkazildi") and not customer_confirmed:
            status = "tasdiqlash_kutilmoqda"

        now = utc_now_iso()
        profit_uzs = max(0, int(sell_uzs) - int(cost_uzs))
        if telegram_id:
            self.touch_customer(telegram_id, name=customer_name, phone=phone)

        with self.db.conn() as c:
            mx = c.execute("SELECT COALESCE(MAX(id), 0) FROM crm_orders").fetchone()[0]
            order_no = f"DC-{2001 + int(mx)}"
            cur = c.execute(
                """
                INSERT INTO crm_orders
                  (order_no, telegram_id, customer_name, phone, status, items_json,
                   cost_uzs, sell_uzs, profit_uzs, discount_uzs, customer_confirmed, source, note, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order_no,
                    str(telegram_id or ""),
                    customer_name[:120],
                    phone[:40],
                    status,
                    json.dumps(items, ensure_ascii=False),
                    int(cost_uzs),
                    int(sell_uzs),
                    profit_uzs,
                    int(discount_uzs),
                    1 if customer_confirmed else 0,
                    source[:32],
                    note[:500],
                    now,
                    now,
                ),
            )
            oid = cur.lastrowid
            if status in ("tasdiqlandi", "yetkazildi") and telegram_id:
                self._increment_customer_spend(c, str(telegram_id), int(sell_uzs))
            saved = c.execute("SELECT * FROM crm_orders WHERE id=?", (oid,)).fetchone()
        return self._row_to_order(dict(saved))

    def update_order_status(
        self,
        order_id: int,
        new_status: str,
        customer_confirmed: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        if new_status not in CRM_ORDER_STATUSES:
            return None
        now = utc_now_iso()
        with self.db.conn() as c:
            row = c.execute("SELECT * FROM crm_orders WHERE id=?", (int(order_id),)).fetchone()
            if not row:
                return None
            prev = dict(row)
            conf = int(bool(customer_confirmed)) if customer_confirmed is not None else int(prev["customer_confirmed"])
            # Promote customer to 'doimiy' on >= 2 confirmed/delivered orders
            c.execute(
                "UPDATE crm_orders SET status=?, customer_confirmed=?, updated_at=? WHERE id=?",
                (new_status, conf, now, int(order_id)),
            )
            if (
                prev["status"] not in ("tasdiqlandi", "yetkazildi")
                and new_status in ("tasdiqlandi", "yetkazildi")
                and prev["telegram_id"]
            ):
                self._increment_customer_spend(c, prev["telegram_id"], int(prev["sell_uzs"]))
            updated = c.execute("SELECT * FROM crm_orders WHERE id=?", (int(order_id),)).fetchone()
        return self._row_to_order(dict(updated))

    def _increment_customer_spend(self, c, telegram_id: str, sell_uzs: int) -> None:
        c.execute(
            """
            UPDATE crm_customers
            SET orders_count = orders_count + 1,
                total_spent_uzs = total_spent_uzs + ?,
                category = CASE
                    WHEN category = 'yangi' AND (orders_count + 1) >= 2 THEN 'doimiy'
                    ELSE category
                END
            WHERE telegram_id=?
            """,
            (int(sell_uzs), telegram_id),
        )

    def list_orders(self, status: Optional[str] = None, telegram_id: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if status and status in CRM_ORDER_STATUSES:
            clauses.append("status = ?")
            params.append(status)
        if telegram_id:
            clauses.append("telegram_id = ?")
            params.append(str(telegram_id))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, min(500, int(limit))))
        with self.db.conn() as c:
            rows = c.execute(f"SELECT * FROM crm_orders {where} ORDER BY id DESC LIMIT ?", params).fetchall()
        return [self._row_to_order(dict(r)) for r in rows]

    def dashboard_kpis(self) -> Dict[str, Any]:
        today_prefix = tashkent_today()
        with self.db.conn() as c:
            today_customers = c.execute(
                "SELECT COUNT(*) FROM crm_customers WHERE substr(last_seen_at, 1, 10) = ?", (today_prefix,)
            ).fetchone()[0]
            total_customers = c.execute("SELECT COUNT(*) FROM crm_customers").fetchone()[0]
            confirmed_sales = c.execute(
                "SELECT COALESCE(SUM(sell_uzs), 0), COALESCE(SUM(profit_uzs), 0), COUNT(*) FROM crm_orders WHERE status IN ('tasdiqlandi', 'tayyorlanmoqda', 'yetkazildi')"
            ).fetchone()
            potential_sales = c.execute(
                "SELECT COALESCE(SUM(sell_uzs), 0), COUNT(*) FROM crm_orders WHERE status IN ('yangi', 'narx_hisoblandi', 'tasdiqlash_kutilmoqda')"
            ).fetchone()
            # Top sold products from confirmed/delivered orders
            sold_rows = c.execute(
                "SELECT items_json FROM crm_orders WHERE status IN ('tasdiqlandi', 'tayyorlanmoqda', 'yetkazildi') ORDER BY id DESC LIMIT 300"
            ).fetchall()

        sold_counts: Dict[str, int] = {}
        for r in sold_rows:
            try:
                for it in json.loads(r["items_json"] or "[]"):
                    nm = str(it.get("name") or "").strip()
                    if nm:
                        sold_counts[nm] = sold_counts.get(nm, 0) + int(it.get("qty") or 1)
            except Exception:
                continue
        top_sold = sorted(
            [{"name": k, "qty": v} for k, v in sold_counts.items()],
            key=lambda x: -x["qty"],
        )[:10]

        return {
            "today_customers": int(today_customers),
            "total_customers": int(total_customers),
            "confirmed_orders_count": int(confirmed_sales[2] or 0),
            "confirmed_sales_uzs": int(confirmed_sales[0] or 0),
            "real_profit_uzs": int(confirmed_sales[1] or 0),
            "potential_orders_count": int(potential_sales[1] or 0),
            "potential_sales_uzs": int(potential_sales[0] or 0),
            "top_sold_products": top_sold,
        }

    @staticmethod
    def _row_to_customer(r: Dict[str, Any]) -> Dict[str, Any]:
        r["requested_products"] = json.loads(r.pop("requested_products_json", "[]") or "[]")
        r["configs"] = json.loads(r.pop("configs_json", "[]") or "[]")
        r["proposals"] = json.loads(r.pop("proposals_json", "[]") or "[]")
        r["notify_consent"] = bool(r.get("notify_consent", 0))
        return r

    @staticmethod
    def _row_to_order(r: Dict[str, Any]) -> Dict[str, Any]:
        r["items"] = json.loads(r.pop("items_json", "[]") or "[]")
        r["customer_confirmed"] = bool(r.get("customer_confirmed", 0))
        r["status_label_uz"] = CRM_ORDER_LABELS_UZ.get(r["status"], r["status"])
        return r
