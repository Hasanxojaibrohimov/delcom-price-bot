"""
Smart Stock — Real Quantity Verification & Multi-Supplier Split Aggregation.

Rules (Section 11):
  - Checks exact requested quantity (e.g., "15 dona TP-Link switch"), not just price.
  - If one supplier lacks enough stock, computes a combined multi-supplier fulfillment plan.
  - If stock quantity is unconfirmed (only text "Bor" without numeric qty) or the price
    list is stale (> stale_warn_days), explicitly returns "Ombordan aniqlashtiriladi".
  - NEVER exposes supplier names to customer-facing replies.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from catalog import SUPPLIER_PRIORITY, TASHKENT_TZ, CatalogStore, Product, format_int, normalize_key


@dataclass
class SupplierAllocation:
    supplier: str
    product_name: str
    sku: str
    allocated_qty: int
    available_qty: Optional[int]
    unit_cost_uzs: int
    price_date: str
    confirmed: bool


@dataclass
class StockCheckResult:
    requested_qty: int
    confirmed_qty: int
    status: str  # "confirmed" | "multi_supplier" | "unconfirmed" | "insufficient"
    customer_status_uz: str
    allocations: List[SupplierAllocation] = field(default_factory=list)
    total_cost_uzs: int = 0
    is_stale: bool = False

    def customer_summary(self) -> Dict[str, Any]:
        """Strictly customer-safe stock summary (zero supplier names)."""
        return {
            "requested_qty": self.requested_qty,
            "status": self.status,
            "label_uz": self.customer_status_uz,
            "confirmed": self.status in ("confirmed", "multi_supplier"),
        }

    def admin_summary(self) -> Dict[str, Any]:
        return {
            "requested_qty": self.requested_qty,
            "confirmed_qty": self.confirmed_qty,
            "status": self.status,
            "is_stale": self.is_stale,
            "total_cost_uzs": self.total_cost_uzs,
            "allocations": [a.__dict__ for a in self.allocations],
        }


def parse_numeric_stock(stock_str: str) -> Optional[int]:
    s = str(stock_str or "").strip().lower()
    if not s or s in ("bor", "есть", "yes", "ok", "mavjud", "+"):
        return None
    if s in ("yo'q", "yoq", "нет", "out", "none"):
        return 0
    m = re.search(r"(\d+)", s)
    if m:
        return int(m.group(1))
    return None


def is_date_fresh_for_stock(date_str: str, max_confirmed_days: int = 7) -> bool:
    m = re.search(r"(\d{4}-\d{2}-\d{2})", str(date_str or ""))
    if not m:
        return False
    try:
        dt = datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=TASHKENT_TZ)
        age = (datetime.now(TASHKENT_TZ) - dt).days
        return age <= max_confirmed_days
    except ValueError:
        return False


class SmartStockEngine:
    def __init__(self, store: CatalogStore, max_confirmed_days: int = 7) -> None:
        self.store = store
        self.max_confirmed_days = max_confirmed_days

    def _cost_uzs(self, p: Product) -> int:
        if p.currency.upper() == "UZS":
            return int(round(p.price))
        return int(round(p.price * self.store.usd_rate))

    def find_equivalent_offers(self, target: Product) -> List[Product]:
        """Find all fresh supplier offers matching the same product across DELCOM/Age/FortPro/R23."""
        t_key = normalize_key(target.name)
        t_sku = normalize_key(target.sku) if target.sku and not target.sku.startswith(("DEL-", "FP-", "AGE-", "R23-")) else ""
        t_tokens = [w for w in re.findall(r"[a-z0-9а-яё]+", target.name.lower()) if len(w) >= 2]
        t_num_tokens = [w for w in t_tokens if re.search(r"\d", w)]

        matches: List[Product] = []
        seen_sup_sku = set()
        for p in self.store.fresh_products():
            sig = (p.source.lower(), p.sku, normalize_key(p.name)[:36])
            if sig in seen_sup_sku:
                continue
            p_key = normalize_key(p.name)
            same = False
            if p_key == t_key:
                same = True
            elif t_sku and len(t_sku) >= 5 and t_sku == normalize_key(p.sku):
                same = True
            elif t_num_tokens and all(nt in p.compact_text for nt in t_num_tokens):
                # Check brand & high overlap
                if target.brand and p.brand and target.brand.lower() == p.brand.lower():
                    overlap = sum(1 for w in t_tokens if w in p.search_text)
                    if overlap >= max(2, int(len(t_tokens) * 0.7)):
                        same = True
            if same:
                seen_sup_sku.add(sig)
                matches.append(p)

        if not matches:
            matches = [target]

        # Order: Delcom first, then cheapest cost UZS
        matches.sort(
            key=lambda p: (
                0 if p.source.lower() == "delcom" else 1,
                SUPPLIER_PRIORITY.get(p.source.lower(), 5),
                self._cost_uzs(p),
            )
        )
        return matches

    def check_stock(self, target: Product, requested_qty: int = 1) -> StockCheckResult:
        qty_needed = max(1, int(requested_qty))
        offers = self.find_equivalent_offers(target)

        confirmed_offers: List[Tuple[Product, int, int]] = []
        unconfirmed_fresh_offers: List[Tuple[Product, int]] = []
        stale_offers: List[Product] = []

        for p in offers:
            fresh = is_date_fresh_for_stock(p.date, self.max_confirmed_days)
            num_stock = parse_numeric_stock(p.stock)
            cost_u = self._cost_uzs(p)
            if not fresh:
                stale_offers.append(p)
                continue
            if num_stock is not None:
                if num_stock > 0:
                    confirmed_offers.append((p, num_stock, cost_u))
            else:
                if str(p.stock or "").strip().lower() not in ("yo'q", "yoq", "нет", "out", "0"):
                    unconfirmed_fresh_offers.append((p, cost_u))

        # Case 1: Single supplier has confirmed stock >= qty_needed
        for p, avail, cost_u in confirmed_offers:
            if avail >= qty_needed:
                alloc = SupplierAllocation(
                    supplier=p.source,
                    product_name=p.name,
                    sku=p.sku,
                    allocated_qty=qty_needed,
                    available_qty=avail,
                    unit_cost_uzs=cost_u,
                    price_date=p.date,
                    confirmed=True,
                )
                return StockCheckResult(
                    requested_qty=qty_needed,
                    confirmed_qty=qty_needed,
                    status="confirmed",
                    customer_status_uz=f"✅ Mavjud ({qty_needed} dona tasdiqlangan)",
                    allocations=[alloc],
                    total_cost_uzs=cost_u * qty_needed,
                )

        # Case 2: Multi-supplier aggregation can fulfill qty_needed!
        total_confirmed = sum(avail for _, avail, _ in confirmed_offers)
        if total_confirmed >= qty_needed and len(confirmed_offers) >= 2:
            remaining = qty_needed
            allocs: List[SupplierAllocation] = []
            tot_cost = 0
            for p, avail, cost_u in confirmed_offers:
                if remaining <= 0:
                    break
                take = min(avail, remaining)
                allocs.append(
                    SupplierAllocation(
                        supplier=p.source,
                        product_name=p.name,
                        sku=p.sku,
                        allocated_qty=take,
                        available_qty=avail,
                        unit_cost_uzs=cost_u,
                        price_date=p.date,
                        confirmed=True,
                    )
                )
                tot_cost += take * cost_u
                remaining -= take
            return StockCheckResult(
                requested_qty=qty_needed,
                confirmed_qty=qty_needed,
                status="multi_supplier",
                customer_status_uz=f"✅ Mavjud ({qty_needed} dona yig'ma yetkazib berish orqali)",
                allocations=allocs,
                total_cost_uzs=tot_cost,
            )

        # Case 3: Confirmed stock exists, but less than requested (e.g. only 7 available when 15 requested)
        if total_confirmed > 0 and not unconfirmed_fresh_offers:
            allocs = [
                SupplierAllocation(
                    supplier=p.source,
                    product_name=p.name,
                    sku=p.sku,
                    allocated_qty=avail,
                    available_qty=avail,
                    unit_cost_uzs=cost_u,
                    price_date=p.date,
                    confirmed=True,
                )
                for p, avail, cost_u in confirmed_offers
            ]
            return StockCheckResult(
                requested_qty=qty_needed,
                confirmed_qty=total_confirmed,
                status="insufficient",
                customer_status_uz=(
                    f"⚠️ Hozircha {total_confirmed} dona tasdiqlangan "
                    f"(qolgan {qty_needed - total_confirmed} dona — Ombordan aniqlashtiriladi)"
                ),
                allocations=allocs,
                total_cost_uzs=sum(a.allocated_qty * a.unit_cost_uzs for a in allocs),
            )

        # Case 4: Stock is unconfirmed ("Bor" without count) OR from stale price list -> NEVER claim confirmed!
        is_stale = (not confirmed_offers and not unconfirmed_fresh_offers and bool(stale_offers))
        fallback_p = unconfirmed_fresh_offers[0][0] if unconfirmed_fresh_offers else (stale_offers[0] if stale_offers else target)
        fallback_cost = self._cost_uzs(fallback_p)
        alloc = SupplierAllocation(
            supplier=fallback_p.source,
            product_name=fallback_p.name,
            sku=fallback_p.sku,
            allocated_qty=qty_needed,
            available_qty=None,
            unit_cost_uzs=fallback_cost,
            price_date=fallback_p.date,
            confirmed=False,
        )
        return StockCheckResult(
            requested_qty=qty_needed,
            confirmed_qty=total_confirmed,
            status="unconfirmed",
            customer_status_uz="📦 Ombordan aniqlashtiriladi",
            allocations=[alloc],
            total_cost_uzs=fallback_cost * qty_needed,
            is_stale=is_stale,
        )

    def format_admin_allocation(self, res: StockCheckResult) -> str:
        lines = [f"📦 Ostatka tekshiruvi (so'ralgan: {res.requested_qty} dona, holat: {res.status}):"]
        for a in res.allocations:
            av = f"{a.available_qty} dona" if a.available_qty is not None else "noma'lum (Bor)"
            lines.append(
                f"   • [{a.supplier}] {a.allocated_qty} dona (bor: {av}) · "
                f"{format_int(a.unit_cost_uzs)} so'm/dona · sana: {a.price_date or 'nomaʼlum'}"
            )
        return "\n".join(lines)
