"""
Aidelcom Mini App & Admin Panel HTTP API Routes (aiohttp).

Mounted directly onto the existing bot.py aiohttp application so the Mini App
shares the live CatalogStore, markup/USD rate settings, and active Telethon
connection for instant Telegram order alerts.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

import aiohttp
from aiohttp import web

from catalog import (
    CatalogStore,
    format_int,
    is_router_product,
    normalize_hardware_query,
    resolve_canonical_query_alias,
)
try:
    from rapidfuzz import fuzz as _rf_fuzz
except Exception:
    _rf_fuzz = None
from miniapp_db import (
    ALL_BUILDER_SLOTS,
    CATEGORIES,
    CORE_SLOTS,
    MiniAppStorage,
    VALID_ORDER_STATUSES,
    build_auto_presets,
    build_catalog_items,
    check_build_compatibility,
)

logger = logging.getLogger("delcom-miniapp")

WEB_DIR = Path(__file__).resolve().parent / "web"
STATIC_DIR = WEB_DIR / "static"


class MiniAppContext:
    def __init__(
        self,
        store: CatalogStore,
        storage: MiniAppStorage,
        tg_client: Any = None,
        sync_callback: Optional[Callable[[], Awaitable[Dict[str, int]]]] = None,
        bot_api_key: str = "",
        cards_db: Any = None,
        card_worker: Any = None,
        zero_search: Any = None,
        api_guard: Any = None,
        r23_upload_callback: Optional[Callable[[bytes, str], Dict[str, Any]]] = None,
    ) -> None:
        self.store = store
        self.storage = storage
        self.tg_client = tg_client
        self.sync_callback = sync_callback
        self.bot_api_key = bot_api_key
        self.cards_db = cards_db
        self.card_worker = card_worker
        self.zero_search = zero_search
        self.api_guard = api_guard
        self.r23_upload_callback = r23_upload_callback
        self._mutation_ver = 0
        self._cache_key: Optional[tuple] = None
        self._cached_public_items: List[Dict[str, Any]] = []
        self._cached_by_id: Dict[str, Dict[str, Any]] = {}
        self._cached_presets: List[Dict[str, Any]] = []
        self._admin_cache_key: Optional[tuple] = None
        self._cached_admin_items: List[Dict[str, Any]] = []

    def bump_version(self) -> None:
        self._mutation_ver += 1
        if self.zero_search is not None:
            self.zero_search.invalidate_index()

    def _state_key(self) -> tuple:
        counts = self.store.counts()
        return (
            self._mutation_ver,
            counts.get("total", 0),
            tuple(sorted((self.store.last_sync or {}).items())),
            self.store.usd_rate,
            self.store.markup_percent,
            self.store.currency_display,
        )

    def get_public_catalog(self) -> tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
        key = self._state_key()
        if self._cache_key != key:
            items = build_catalog_items(self.store, self.storage, include_admin_fields=False, include_hidden=False)
            by_id = {it["id"]: it for it in items}
            presets = build_auto_presets(items)
            self._cached_public_items = items
            self._cached_by_id = by_id
            self._cached_presets = presets
            self._cache_key = key
        return self._cached_public_items, self._cached_by_id, self._cached_presets

    def get_admin_catalog(self) -> List[Dict[str, Any]]:
        key = self._state_key()
        if self._admin_cache_key != key:
            self._cached_admin_items = build_catalog_items(
                self.store, self.storage, include_admin_fields=True, include_hidden=True
            )
            self._admin_cache_key = key
        return self._cached_admin_items

    def check_admin_auth(self, request: web.Request) -> bool:
        import hmac

        settings = self.storage.get_settings()
        pin = (settings.get("admin_pin") or os.environ.get("ADMIN_PIN") or "").strip()
        hdr_pin = (request.headers.get("X-Admin-Pin") or "").strip()
        if pin and hdr_pin and hmac.compare_digest(hdr_pin.encode(), pin.encode()):
            return True
        if self.bot_api_key:
            auth = request.headers.get("Authorization", "")
            key = request.headers.get("X-API-Key", "")
            if hmac.compare_digest(auth.encode(), f"Bearer {self.bot_api_key}".encode()) or hmac.compare_digest(key.encode(), self.bot_api_key.encode()):
                return True
        return False

    async def notify_order_telegram(self, order: Dict[str, Any]) -> None:
        """Send instant formatted order notification to Telegram (Saved Messages and/or Bot API)."""
        lines = [
            f"🛒 YANGI BUYURTMA #{order['order_no']}",
            "━━━━━━━━━━━━━━",
            f"👤 Mijoz: {order.get('customer_name') or 'Mehmon'}"
            + (f" (@{order['tg_username']})" if order.get("tg_username") else ""),
            f"📞 Telefon: {order['phone']}",
        ]
        if order.get("address"):
            lines.append(f"📍 Manzil: {order['address']}")
        if order.get("location_lat") is not None and order.get("location_lng") is not None:
            lat, lng = order["location_lat"], order["location_lng"]
            lines.append(f"🗺 Xarita: https://maps.google.com/?q={lat},{lng}")
        if order.get("note"):
            lines.append(f"📝 Izoh: {order['note']}")
        lines.append(
            "🛠 Yig'ish + Windows: " + ("Bepul qo'shilgan ✅" if order.get("include_assembly") else "Kerak emas")
        )
        lines.append("\n📦 Mahsulotlar:")
        for idx, it in enumerate(order.get("items") or [], 1):
            qty = int(it.get("qty", 1))
            line_uzs = int(it.get("price_uzs", 0)) * qty
            lines.append(f"{idx}. {qty}× {it['name']} — {format_int(line_uzs)} so'm")
        lines.append("━━━━━━━━━━━━━━")
        lines.append(
            f"💰 JAMI: {format_int(order['total_uzs'])} so'm (${order['total_usd']:g} · kurs {int(order['usd_rate'])})"
        )
        text = "\n".join(lines)

        # 1. Telethon active session -> Saved Messages ("me")
        if self.tg_client is not None:
            try:
                if self.tg_client.is_connected():
                    await self.tg_client.send_message("me", text)
                    logger.info("Sent order %s notification to Telegram Saved Messages", order["order_no"])
            except Exception as exc:
                logger.error("Failed sending Telethon order notification: %s", exc)

        # 2. Optional Telegram Bot API -> configured admin_chat_id
        settings = self.storage.get_settings()
        bot_token = (settings.get("tg_bot_token") or os.environ.get("TG_BOT_TOKEN") or "").strip()
        chat_id = (settings.get("admin_chat_id") or os.environ.get("ADMIN_CHAT_ID") or "").strip()
        if bot_token and chat_id:
            url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.post(
                        url,
                        json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
                        timeout=aiohttp.ClientTimeout(total=10),
                    ) as resp:
                        if resp.status == 200:
                            logger.info("Sent order %s via Bot API to chat %s", order["order_no"], chat_id)
                        else:
                            body = await resp.text()
                            logger.warning("Bot API notify status=%s body=%s", resp.status, body[:200])
            except Exception as exc:
                logger.error("Failed Bot API order notification: %s", exc)


def _public_settings(store: CatalogStore, storage: MiniAppStorage) -> Dict[str, Any]:
    s = storage.get_settings()
    return {
        "store_name": s.get("store_name", "Aidelcom"),
        "phone_1": s.get("phone_1", ""),
        "phone_2": s.get("phone_2", ""),
        "work_hours": s.get("work_hours", "Har kuni 10:00 - 20:00"),
        "work_hours_ru": s.get("work_hours_ru", "Ежедневно 10:00 - 20:00"),
        "telegram_handle": s.get("telegram_handle", "@delcomuz"),
        "store_address_uz": s.get("store_address_uz", ""),
        "store_address_ru": s.get("store_address_ru", ""),
        "installment_months": int(s.get("installment_months") or 12),
        "installment_markup_pct": float(s.get("installment_markup_pct") or 24),
        "usd_rate": store.usd_rate,
        "markup_percent": store.markup_percent,
        "currency_display": store.currency_display,
    }


def _select_popular(items: List[Dict[str, Any]], limit: int = 20) -> List[Dict[str, Any]]:
    featured = [i for i in items if i.get("featured") and i.get("in_stock")]
    if len(featured) >= limit:
        return featured[:limit]
    seen = {i["id"] for i in featured}
    out = list(featured)
    preferred_cats = ["gpu", "cpu", "mb", "ram", "ssd", "monitor", "case", "psu", "cooler", "keyboard", "mouse", "headset"]
    by_cat: Dict[str, List[Dict[str, Any]]] = {c: [] for c in preferred_cats}
    for it in items:
        if it["id"] in seen or not it.get("in_stock"):
            continue
        if it["category"] in by_cat and it["price_usd"] >= 15:
            by_cat[it["category"]].append(it)
    for c in preferred_cats:
        by_cat[c].sort(key=lambda x: x["price_usd"])
    # Round-robin pick mid-range popular parts across categories
    idx_map = {c: max(0, len(by_cat[c]) // 3) for c in preferred_cats}
    while len(out) < limit:
        added = False
        for c in preferred_cats:
            arr = by_cat[c]
            pos = idx_map[c]
            if pos < len(arr):
                out.append(arr[pos])
                idx_map[c] = pos + 1
                added = True
                if len(out) >= limit:
                    break
        if not added:
            break
    return out[:limit]


def register_miniapp_routes(app: web.Application, ctx: MiniAppContext) -> None:
    # -----------------------------------------------------------------------
    # HTML & Static Assets
    # -----------------------------------------------------------------------
    async def serve_index(_request: web.Request) -> web.StreamResponse:
        return web.FileResponse(WEB_DIR / "index.html")

    async def serve_admin(_request: web.Request) -> web.StreamResponse:
        return web.FileResponse(WEB_DIR / "admin.html")

    app.router.add_get("/", serve_index)
    app.router.add_get("/app", serve_index)
    app.router.add_get("/app/", serve_index)
    app.router.add_get("/admin", serve_admin)
    app.router.add_get("/admin/", serve_admin)
    if STATIC_DIR.exists():
        app.router.add_static("/static/", path=str(STATIC_DIR), name="static")

    # -----------------------------------------------------------------------
    # Public Mini App API
    # -----------------------------------------------------------------------
    async def api_bootstrap(_request: web.Request) -> web.Response:
        items, by_id, presets = ctx.get_public_catalog()
        cat_counts: Dict[str, int] = {}
        for it in items:
            cat_counts[it["category"]] = cat_counts.get(it["category"], 0) + 1

        categories_out = [
            {**c, "count": cat_counts.get(c["id"], 0)}
            for c in CATEGORIES
            if cat_counts.get(c["id"], 0) > 0 or c["id"] in CORE_SLOTS
        ]

        # Builder pools (sorted: featured desc, in_stock desc, price asc)
        builder_pool: Dict[str, List[Dict[str, Any]]] = {s: [] for s in ALL_BUILDER_SLOTS}
        for it in items:
            cat = it["category"]
            if cat in builder_pool and it.get("builder_eligible"):
                builder_pool[cat].append(it)
        for s, arr in builder_pool.items():
            arr.sort(key=lambda x: (not x.get("featured", False), not x.get("in_stock", True), x["price_usd"]))

        # Enrich presets with resolved item objects + compatibility/FPS
        presets_out = []
        for pr in presets:
            resolved = {k: by_id.get(v) for k, v in pr["slots"].items()}
            comp = check_build_compatibility(resolved)
            presets_out.append(
                {
                    **pr,
                    "parts": resolved,
                    "compatibility": comp,
                }
            )

        return web.json_response(
            {
                "ok": True,
                "settings": _public_settings(ctx.store, ctx.storage),
                "total_products": len(items),
                "categories": categories_out,
                "presets": presets_out,
                "builder_pool": builder_pool,
                "popular": _select_popular(items, limit=20),
            }
        )

    async def api_products(request: web.Request) -> web.Response:
        items, _by_id, _presets = ctx.get_public_catalog()
        q = (request.query.get("q") or "").strip().lower()
        cat = (request.query.get("category") or "all").strip().lower()
        in_stock_only = request.query.get("in_stock") in ("1", "true", "yes")
        builder_slot = (request.query.get("builder_slot") or "").strip().lower()
        sort_by = (request.query.get("sort") or "recommended").strip().lower()
        page = max(1, int(request.query.get("page") or 1))
        limit = min(100, max(1, int(request.query.get("limit") or 24)))

        filtered = items
        if builder_slot and builder_slot in ALL_BUILDER_SLOTS:
            filtered = [i for i in filtered if i["category"] == builder_slot and i.get("builder_eligible")]
        elif cat and cat != "all":
            filtered = [i for i in filtered if i["category"] == cat]

        if in_stock_only:
            filtered = [i for i in filtered if i.get("in_stock")]

        if q:
            alias_info = resolve_canonical_query_alias(q)
            q_norm = str(alias_info.get("canonical_query") or normalize_hardware_query(q)).strip()
            q_is_router = alias_info.get("category") == "router"
            raw_tokens = [t for t in re.split(r"\s+", q_norm) if t]
            # Drop generic "wifi"/"router" tokens when filtering already-verified router products so
            # queries like "wifi router" or "vayfay roter" match all routers even if title lacks "wi-fi".
            filter_tokens = [
                t for t in raw_tokens
                if not (q_is_router and t in ("wifi", "router"))
            ]

            def _item_hay(it: Dict[str, Any]) -> str:
                base = f"{it['name']} {it['brand']} {it.get('description', '')}"
                hay = normalize_hardware_query(base)
                if is_router_product(base):
                    hay = f"{hay} router wifi"
                return hay

            pool = [i for i in filtered if is_router_product(f"{i['name']} {i.get('description', '')}")] if q_is_router else filtered

            def _strict_match(it: Dict[str, Any]) -> bool:
                hay = _item_hay(it)
                toks_to_check = filter_tokens if q_is_router else raw_tokens
                if not toks_to_check:
                    return True
                return all(
                    (t in hay) or (re.sub(r"[^a-z0-9]", "", t) and re.sub(r"[^a-z0-9]", "", t) in re.sub(r"[^a-z0-9]", "", hay))
                    for t in toks_to_check
                )

            strict_hits = [i for i in pool if _strict_match(i)]
            if strict_hits:
                filtered = strict_hits
            elif _rf_fuzz is not None and raw_tokens:
                # Zero-token RapidFuzz typo rescue (e.g. "arher ax73", "mikrotek hap", "logitec g102")
                q_digits = [re.sub(r"[^0-9]", "", t) for t in raw_tokens if re.search(r"\d", t)]
                fuzzy_scored = []
                for it in pool:
                    hay = _item_hay(it)
                    if q_digits and not any(d in hay for d in q_digits if d):
                        continue
                    sc = max(
                        _rf_fuzz.token_set_ratio(q_norm, hay),
                        _rf_fuzz.partial_ratio(q_norm, hay) * 0.92,
                    )
                    if sc >= 72.0:
                        fuzzy_scored.append((sc, it))
                fuzzy_scored.sort(key=lambda x: (-x[0], not x[1].get("in_stock", True), x[1]["price_uzs"]))
                filtered = [it for _, it in fuzzy_scored]
            else:
                filtered = []

        if sort_by == "price_asc":
            filtered = sorted(filtered, key=lambda x: (not x["in_stock"], x["price_uzs"]))
        elif sort_by == "price_desc":
            filtered = sorted(filtered, key=lambda x: (not x["in_stock"], -x["price_uzs"]))
        else:
            filtered = sorted(
                filtered,
                key=lambda x: (
                    not x.get("featured", False),
                    not x.get("in_stock", True),
                    0 if x["category"] != "other" else 1,
                    x["price_uzs"],
                ),
            )

        total = len(filtered)
        pages = max(1, (total + limit - 1) // limit)
        start = (page - 1) * limit
        page_items = filtered[start : start + limit]
        return web.json_response(
            {
                "ok": True,
                "total": total,
                "page": page,
                "pages": pages,
                "items": page_items,
            }
        )

    async def api_product_detail(request: web.Request) -> web.Response:
        pid = request.match_info["id"]
        items, by_id, _ = ctx.get_public_catalog()
        prod = by_id.get(pid)
        if not prod:
            return web.json_response({"ok": False, "error": "Not found"}, status=404)
        similar = [
            i for i in items
            if i["id"] != pid and i["category"] == prod["category"] and i["in_stock"]
        ]
        similar.sort(key=lambda x: abs(x["price_usd"] - prod["price_usd"]))
        return web.json_response({"ok": True, "product": prod, "similar": similar[:6]})

    async def api_compatibility(request: web.Request) -> web.Response:
        body = await request.json()
        slots = body.get("slots") or {}
        _, by_id, _ = ctx.get_public_catalog()
        resolved = {k: by_id.get(v) if isinstance(v, str) else None for k, v in slots.items()}
        res = check_build_compatibility(resolved)
        return web.json_response({"ok": True, **res})

    async def api_create_order(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)

        phone = str(body.get("phone") or "").strip()
        digits = re.sub(r"\D", "", phone)
        if len(digits) < 9:
            return web.json_response(
                {"ok": False, "error": "Telefon raqamingizni to'liq kiriting"},
                status=400,
            )

        raw_items = body.get("items") or []
        if not isinstance(raw_items, list) or not raw_items:
            return web.json_response({"ok": False, "error": "Savatcha bo'sh"}, status=400)

        _, by_id, _ = ctx.get_public_catalog()
        resolved_items = []
        total_uzs = 0
        total_usd = 0.0

        for entry in raw_items:
            pid = str(entry.get("id") or "")
            qty = max(1, min(99, int(entry.get("qty") or 1)))
            prod = by_id.get(pid)
            if not prod:
                continue
            line_uzs = int(prod["price_uzs"]) * qty
            line_usd = round(float(prod["price_usd"]) * qty, 2)
            total_uzs += line_uzs
            total_usd += line_usd
            resolved_items.append(
                {
                    "id": prod["id"],
                    "name": prod["name"],
                    "category": prod["category"],
                    "qty": qty,
                    "price_uzs": int(prod["price_uzs"]),
                    "price_usd": float(prod["price_usd"]),
                }
            )

        if not resolved_items:
            return web.json_response({"ok": False, "error": "Mahsulotlar topilmadi"}, status=400)

        order = ctx.storage.create_order(
            {
                "customer_name": str(body.get("customer_name") or "").strip()[:120],
                "tg_user_id": str(body.get("tg_user_id") or "").strip()[:64],
                "tg_username": str(body.get("tg_username") or "").lstrip("@").strip()[:64],
                "client_token": str(body.get("client_token") or "").strip()[:80],
                "lang": "ru" if body.get("lang") == "ru" else "uz",
                "phone": phone[:40],
                "address": str(body.get("address") or "").strip()[:300],
                "location_lat": body.get("location_lat"),
                "location_lng": body.get("location_lng"),
                "note": str(body.get("note") or "").strip()[:500],
                "items": resolved_items,
                "total_uzs": total_uzs,
                "total_usd": round(total_usd, 1),
                "usd_rate": ctx.store.usd_rate,
                "markup_percent": ctx.store.markup_percent,
                "include_assembly": bool(body.get("include_assembly", True)),
            }
        )

        # Fire Telegram alert asynchronously without blocking HTTP response
        asyncio.create_task(ctx.notify_order_telegram(order))
        return web.json_response({"ok": True, "order": order}, status=201)

    async def api_my_orders(request: web.Request) -> web.Response:
        tg_user_id = (request.query.get("tg_user_id") or "").strip()
        client_token = (request.query.get("client_token") or "").strip()
        if not tg_user_id and not client_token:
            return web.json_response({"ok": True, "orders": []})
        orders = ctx.storage.list_orders(
            tg_user_id=tg_user_id or None,
            client_token=client_token or None,
            limit=50,
        )
        return web.json_response({"ok": True, "orders": orders})

    # -----------------------------------------------------------------------
    # Admin API
    # -----------------------------------------------------------------------
    async def api_admin_auth_status(request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "pin_required": True,
                "authorized": ctx.check_admin_auth(request),
            }
        )

    async def api_admin_login(request: web.Request) -> web.Response:
        body = await request.json()
        settings = ctx.storage.get_settings()
        pin = (settings.get("admin_pin") or os.environ.get("ADMIN_PIN") or "").strip()
        entered = str(body.get("pin") or "").strip()
        import hmac
        if pin and hmac.compare_digest(entered.encode(), pin.encode()):
            return web.json_response({"ok": True})
        return web.json_response({"ok": False, "error": "PIN noto'g'ri"}, status=401)

    async def api_admin_overview(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        orders = ctx.storage.list_orders(limit=500)
        products = ctx.get_admin_catalog()
        visible = sum(1 for p in products if not p.get("hidden"))
        out_of_stock = sum(1 for p in products if not p.get("in_stock"))
        cats_present = len({p["category"] for p in products})
        return web.json_response(
            {
                "ok": True,
                "orders_kpi": {
                    "total": len(orders),
                    "new": sum(1 for o in orders if o["status"] == "new"),
                    "delivered": sum(1 for o in orders if o["status"] == "delivered"),
                    "total_uzs": sum(int(o["total_uzs"]) for o in orders if o["status"] != "cancelled"),
                },
                "products_kpi": {
                    "total": len(products),
                    "visible": visible,
                    "out_of_stock": out_of_stock,
                    "categories": cats_present,
                    "usd_rate": ctx.store.usd_rate,
                    "markup_percent": ctx.store.markup_percent,
                },
                "last_sync": ctx.store.last_sync,
                "counts": ctx.store.counts(),
            }
        )

    async def api_admin_orders(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        status = (request.query.get("status") or "").strip()
        orders = ctx.storage.list_orders(status=status if status in VALID_ORDER_STATUSES else None, limit=300)
        return web.json_response({"ok": True, "orders": orders})

    async def api_admin_update_order(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        oid = int(request.match_info["id"])
        body = await request.json()
        updated = ctx.storage.update_order_status(oid, str(body.get("status") or ""))
        if not updated:
            return web.json_response({"ok": False, "error": "Invalid order or status"}, status=400)
        return web.json_response({"ok": True, "order": updated})

    async def api_admin_delete_order(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        oid = int(request.match_info["id"])
        ok = ctx.storage.delete_order(oid)
        return web.json_response({"ok": ok})

    async def api_admin_products(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        items = ctx.get_admin_catalog()
        q = (request.query.get("q") or "").strip().lower()
        cat = (request.query.get("category") or "all").strip().lower()
        source = (request.query.get("source") or "all").strip().lower()
        stock = (request.query.get("stock") or "all").strip().lower()
        page = max(1, int(request.query.get("page") or 1))
        limit = min(100, max(1, int(request.query.get("limit") or 40)))

        filtered = items
        if cat and cat != "all":
            filtered = [i for i in filtered if i["category"] == cat]
        if source and source != "all":
            filtered = [i for i in filtered if (i.get("source") or "").lower() == source]
        if stock == "in":
            filtered = [i for i in filtered if i["in_stock"]]
        elif stock == "out":
            filtered = [i for i in filtered if not i["in_stock"]]
        elif stock == "hidden":
            filtered = [i for i in filtered if i.get("hidden")]
        elif stock == "featured":
            filtered = [i for i in filtered if i.get("featured")]
        if q:
            tokens = [t for t in re.split(r"\s+", q) if t]
            filtered = [
                i for i in filtered
                if all(t in f"{i['name']} {i['brand']} {i.get('sku', '')}".lower() for t in tokens)
            ]

        total = len(filtered)
        pages = max(1, (total + limit - 1) // limit)
        start = (page - 1) * limit
        return web.json_response(
            {
                "ok": True,
                "total": total,
                "page": page,
                "pages": pages,
                "items": filtered[start : start + limit],
                "categories": CATEGORIES,
            }
        )

    async def api_admin_create_product(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await request.json()
        if not str(body.get("name") or "").strip() or not body.get("price_usd"):
            return web.json_response({"ok": False, "error": "Nom va USD narx shart"}, status=400)
        created = ctx.storage.create_custom_product(body)
        ctx.bump_version()
        return web.json_response({"ok": True, "product": created}, status=201)

    async def api_admin_update_product(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        pid = request.match_info["id"]
        body = await request.json()
        if pid.startswith("c_"):
            res = ctx.storage.update_custom_product(pid, body)
            if not res:
                return web.json_response({"ok": False, "error": "Not found"}, status=404)
        else:
            res = ctx.storage.upsert_override(pid, body)
        ctx.bump_version()
        return web.json_response({"ok": True, "override": res})

    async def api_admin_delete_product(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        pid = request.match_info["id"]
        if pid.startswith("c_"):
            ok = ctx.storage.delete_custom_product(pid)
        else:
            ctx.storage.upsert_override(pid, {"hidden": True})
            ok = True
        ctx.bump_version()
        return web.json_response({"ok": ok})

    async def api_admin_get_settings(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        s = ctx.storage.get_settings()
        # Mask sensitive tokens slightly while showing whether configured
        return web.json_response(
            {
                "ok": True,
                "settings": {
                    **s,
                    "tg_bot_token_set": bool(s.get("tg_bot_token") or os.environ.get("TG_BOT_TOKEN")),
                    "tg_bot_token": "",
                    "admin_pin_set": bool(s.get("admin_pin") or os.environ.get("ADMIN_PIN")),
                    "admin_pin": "",
                    "usd_rate": ctx.store.usd_rate,
                    "markup_percent": ctx.store.markup_percent,
                    "currency_display": ctx.store.currency_display,
                    "auto_reply_enabled": ctx.store.auto_reply_enabled,
                },
            }
        )

    async def api_admin_update_settings(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await request.json()

        # 1. Live CatalogStore settings (shared with Telegram auto-reply bot!)
        store_changed = False
        if "usd_rate" in body and body["usd_rate"] not in (None, ""):
            val = float(body["usd_rate"])
            if val > 1000:
                ctx.store.usd_rate = val
                store_changed = True
        if "markup_percent" in body and body["markup_percent"] not in (None, ""):
            val = float(body["markup_percent"])
            if 0 <= val <= 300:
                ctx.store.markup_percent = val
                store_changed = True
        if "currency_display" in body and str(body["currency_display"]).lower() in ("usd", "uzs", "ikkalasi"):
            mode = str(body["currency_display"]).strip()
            ctx.store.currency_display = mode.capitalize() if mode.lower() == "ikkalasi" else mode.upper()
            store_changed = True
        if "auto_reply_enabled" in body:
            ctx.store.auto_reply_enabled = bool(body["auto_reply_enabled"])
            store_changed = True
        if store_changed:
            ctx.store.save_state()

        # 2. Mini App settings in SQLite
        allowed_keys = {
            "store_name",
            "phone_1",
            "phone_2",
            "work_hours",
            "work_hours_ru",
            "telegram_handle",
            "store_address_uz",
            "store_address_ru",
            "installment_months",
            "installment_markup_pct",
            "admin_chat_id",
        }
        db_updates = {k: body[k] for k in allowed_keys if k in body}
        if "admin_pin" in body and body["admin_pin"] is not None:
            # Allow explicitly clearing PIN with "__CLEAR__" or setting a new non-empty PIN
            if body["admin_pin"] == "__CLEAR__":
                db_updates["admin_pin"] = ""
            elif str(body["admin_pin"]).strip():
                db_updates["admin_pin"] = str(body["admin_pin"]).strip()
        if "tg_bot_token" in body and str(body["tg_bot_token"]).strip():
            db_updates["tg_bot_token"] = str(body["tg_bot_token"]).strip()

        if db_updates:
            ctx.storage.update_settings(db_updates)

        ctx.bump_version()
        return web.json_response({"ok": True})

    async def api_admin_sync(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        if not ctx.sync_callback:
            return web.json_response({"ok": False, "error": "Sync not connected in local mode"}, status=400)
        counts = await ctx.sync_callback()
        ctx.bump_version()
        return web.json_response({"ok": True, "counts": counts, "last_sync": ctx.store.last_sync})

    # -----------------------------------------------------------------------
    # AIDelcom V5 — Smart Product Cards, Zero Token Search & Admin Image Mgmt
    # -----------------------------------------------------------------------
    async def api_serve_card(request: web.Request) -> web.StreamResponse:
        if ctx.cards_db is None:
            return web.Response(status=404, text="Cards DB unavailable")
        pid = request.match_info["id"].removesuffix(".jpg")
        rec = ctx.cards_db.get_by_id(pid)
        if not rec or not rec.get("is_ready_verified") or not os.path.exists(rec["card_path"]):
            return web.Response(status=404, text="Card not found")
        resp = web.FileResponse(rec["card_path"])
        resp.headers["Cache-Control"] = "public, max-age=3600"
        return resp

    async def api_serve_priced_card(request: web.Request) -> web.StreamResponse:
        if ctx.cards_db is None:
            return web.Response(status=404, text="Cards DB unavailable")
        from card_renderer import render_live_product_card

        pid = request.match_info["id"]
        rec = ctx.cards_db.get_by_id(pid)
        if not rec or not rec.get("is_ready_verified") or not os.path.exists(rec["card_path"]):
            return web.Response(status=404, text="Card not found")
        live_uzs = ctx.zero_search.get_live_price_uzs(rec) if ctx.zero_search else int(rec.get("price_uzs") or 0)
        img_bytes = await asyncio.to_thread(render_live_product_card, rec, live_uzs)
        return web.Response(body=img_bytes, content_type="image/jpeg", headers={"Cache-Control": "no-cache"})

    async def api_v1_card_search(request: web.Request) -> web.Response:
        if ctx.zero_search is None:
            return web.json_response({"ok": False, "error": "Zero token search unavailable"}, status=503)
        q = (request.query.get("q") or "").strip()
        if not q:
            return web.json_response({"ok": False, "error": "Missing query q"}, status=400)
        zt = ctx.zero_search.process_message(q, session_id="", include_admin=False, is_bot_api=True)
        payload: Dict[str, Any] = {
            "ok": True,
            "query": q,
            "mode": zt.mode,
            "tokens_used": zt.tokens_used,
            "latency_ms": round(zt.latency_ms, 2),
            "has_verified_card": zt.has_verified_card,
            "caption": zt.caption,
            "text_reply": zt.text_reply,
        }
        if zt.product:
            p = zt.product
            payload["product"] = {
                "product_id": p["product_id"],
                "brand": p["brand"],
                "model": p["model"],
                "display_name": p["display_name"],
                "category": p["category"],
                "specs": p["specs"],
                "price_uzs": ctx.zero_search.get_live_price_uzs(p),
                "stock_status": p["stock_status"],
                "in_stock": p["in_stock"],
                "has_verified_card": zt.has_verified_card,
                "card_url": f"/api/cards/{p['product_id']}.jpg" if zt.has_verified_card else None,
                "priced_card_url": f"/api/cards/{p['product_id']}/priced.jpg" if zt.has_verified_card else None,
                "file_id_cached": bool(p.get("telegram_file_id") or p.get("telethon_file_id")),
            }
        if zt.candidates:
            payload["candidates"] = [
                {
                    "product_id": c["product_id"],
                    "display_name": c["display_name"],
                    "price_uzs": int(c.get("price_uzs") or 0),
                    "has_verified_card": bool(c.get("is_ready_verified")),
                    "card_url": f"/api/cards/{c['product_id']}.jpg" if c.get("is_ready_verified") else None,
                }
                for c in zt.candidates
            ]
        return web.json_response(payload)

    async def api_admin_cards_stats(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        if ctx.cards_db is None:
            return web.json_response({"ok": False, "error": "Cards DB unavailable"}, status=503)
        stats = ctx.cards_db.get_stats()
        worker = ctx.card_worker.status_dict() if ctx.card_worker is not None else {"running": False}
        return web.json_response({"ok": True, "stats": stats, "worker": worker, "catalog_counts": ctx.store.counts()})

    async def api_admin_cards_list(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        if ctx.cards_db is None:
            return web.json_response({"ok": False, "error": "Cards DB unavailable"}, status=503)
        q = (request.query.get("q") or "").strip()
        status = (request.query.get("status") or "all").strip().lower()
        cat = (request.query.get("category") or "all").strip().lower()
        page = max(1, int(request.query.get("page") or 1))
        limit = min(80, max(1, int(request.query.get("limit") or 24)))
        data = ctx.cards_db.list_admin_cards(q=q, status=status, category=cat, page=page, limit=limit)
        for it in data["items"]:
            it["card_url"] = f"/api/cards/{it['product_id']}.jpg?v={it.get('card_sha256', '')[:8]}" if it.get("is_ready_verified") else ""
        return web.json_response({"ok": True, **data})

    async def api_admin_card_replace_image(request: web.Request) -> web.Response:
        """Admin manual image replacement: accepts multipart file upload OR JSON {image_url}."""
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        if ctx.cards_db is None:
            return web.json_response({"ok": False, "error": "Cards DB unavailable"}, status=503)

        import hashlib
        from card_renderer import analyze_image_cleanliness, render_product_card
        from image_finder import download_image_bytes

        pid = request.match_info["id"]
        prod = ctx.cards_db.get_by_id(pid)
        if not prod:
            return web.json_response({"ok": False, "error": "Product not found"}, status=404)

        raw_bytes: Optional[bytes] = None
        orig_url = "admin_manual_upload"

        ctype = (request.content_type or "").lower()
        if "multipart/" in ctype:
            reader = await request.multipart()
            while True:
                part = await reader.next()
                if part is None:
                    break
                if part.name in ("file", "image"):
                    raw_bytes = await part.read(decode=False)
                elif part.name == "image_url":
                    u = (await part.text()).strip()
                    if u.startswith("http"):
                        orig_url = u
        else:
            body = await request.json()
            u = str(body.get("image_url") or "").strip()
            if u.startswith("http"):
                orig_url = u
                async with aiohttp.ClientSession() as session:
                    raw_bytes = await download_image_bytes(session, u)

        if not raw_bytes and orig_url.startswith("http"):
            async with aiohttp.ClientSession() as session:
                raw_bytes = await download_image_bytes(session, orig_url)

        if not raw_bytes or len(raw_bytes) < 1000:
            return web.json_response({"ok": False, "error": "Rasm fayli yoki URL yuklab bo'lmadi"}, status=400)

        check = await asyncio.to_thread(analyze_image_cleanliness, raw_bytes)
        if check.get("w", 0) < 200 or check.get("h", 0) < 200:
            return web.json_response(
                {"ok": False, "error": f"Rasm sifati juda past ({check.get('w')}x{check.get('h')})"},
                status=400,
            )

        card_path = os.path.join(ctx.cards_db.cards_dir, f"{pid}.jpg")
        raw_sha = hashlib.sha256(raw_bytes).hexdigest()
        card_bytes, card_sha = await asyncio.to_thread(
            render_product_card,
            raw_bytes,
            prod.get("brand") or "",
            prod.get("display_name") or "",
            prod.get("category_label") or "",
            prod.get("specs") or [],
            card_path,
            None,
        )
        ctx.cards_db.save_verified_card(
            product_id=pid,
            original_image_url=orig_url,
            image_source="admin_manual",
            image_sha256=raw_sha,
            card_path=card_path,
            card_sha256=card_sha,
            card_size_bytes=len(card_bytes),
            verification_score=1.0,
            verification_notes="admin_manual_verified",
            verified_state="admin_approved",
        )
        ctx.bump_version()
        return web.json_response(
            {
                "ok": True,
                "product_id": pid,
                "card_url": f"/api/cards/{pid}.jpg?v={card_sha[:8]}",
                "size_bytes": len(card_bytes),
            }
        )

    async def api_admin_card_flag(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        if ctx.cards_db is None:
            return web.json_response({"ok": False, "error": "Cards DB unavailable"}, status=503)
        pid = request.match_info["id"]
        try:
            body = await request.json()
        except Exception:
            body = {}
        reason = str(body.get("reason") or "Admin tomonidan noto'g'ri rasm deb belgilandi")
        ok = ctx.cards_db.flag_wrong_image(pid, reason=reason)
        ctx.bump_version()
        return web.json_response({"ok": ok})

    async def api_admin_cards_queue_start(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        if ctx.cards_db is None:
            return web.json_response({"ok": False, "error": "Cards DB unavailable"}, status=503)
        sync_res = ctx.cards_db.sync_from_catalog(ctx.store)
        if ctx.card_worker is not None:
            ctx.card_worker.start()
            ctx.card_worker.trigger_now()
        ctx.bump_version()
        return web.json_response({"ok": True, "sync": sync_res})

    async def api_admin_monitoring(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        day_str = (request.query.get("date") or "").strip() or None
        daily_lim = float(ctx.api_guard.daily_cost_limit_usd) if ctx.api_guard is not None else 1.0
        monthly_lim = float(ctx.api_guard.monthly_cost_limit_usd) if ctx.api_guard is not None else 15.0
        mon = ctx.store.cache_store.get_monitoring_report(
            day_uz=day_str,
            daily_cost_limit_usd=daily_lim,
            monthly_cost_limit_usd=monthly_lim,
        )
        guard_info = ctx.api_guard.status_summary() if ctx.api_guard is not None else {}
        return web.json_response(
            {
                "ok": True,
                "monitoring": mon,
                "api_guard": guard_info,
                "counts": ctx.store.counts(),
                "freshness": ctx.store.freshness_report(),
            }
        )

    async def api_admin_upload_r23(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        import base64
        from datetime import datetime, timezone
        from catalog import diff_source_products, parse_r23_xls_with_report

        raw_bytes = b""
        filename = "r23_latest.xls"
        ctype = (request.content_type or "").lower()
        if "multipart/" in ctype:
            reader = await request.multipart()
            while True:
                part = await reader.next()
                if part is None:
                    break
                if part.name == "file" or part.filename:
                    filename = part.filename or filename
                    raw_bytes = await part.read(decode=False)
                    break
        else:
            try:
                body = await request.json()
                filename = str(body.get("filename") or filename)
                b64 = str(body.get("content_b64") or "")
                if b64:
                    raw_bytes = base64.b64decode(b64)
            except Exception:
                return web.json_response({"ok": False, "error": "Invalid upload payload"}, status=400)

        if not raw_bytes:
            return web.json_response({"ok": False, "error": "Fayl bo'sh yoki topilmadi"}, status=400)

        if ctx.r23_upload_callback:
            result = ctx.r23_upload_callback(raw_bytes, filename)
        else:
            prev_items = list(ctx.store.by_source.get("r23", []))
            items, report = parse_r23_xls_with_report(raw_bytes, filename=filename)
            diff = diff_source_products(prev_items, items)
            if items:
                ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                ctx.store.set_source_products("r23", items, ts)
                ctx.store.r23_last_report = {**report, "diff": diff}
            result = {"ok": bool(items), "report": report, "diff": diff, "counts": ctx.store.counts()}

        if ctx.cards_db is not None:
            ctx.cards_db.sync_from_catalog(ctx.store)
        ctx.bump_version()
        return web.json_response(result)

    async def api_admin_compare(request: web.Request) -> web.Response:
        if not ctx.check_admin_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        q = (request.query.get("q") or "").strip()
        only_dup = request.query.get("duplicates_only") in ("1", "true", "yes")
        only_in_stock = request.query.get("in_stock", "1") not in ("0", "false", "no")
        try:
            limit = max(1, min(int(request.query.get("limit") or "25"), 100))
        except ValueError:
            limit = 25
        groups = ctx.store.compare_suppliers(
            query=q,
            only_in_stock=only_in_stock,
            only_duplicates=only_dup,
            limit=limit,
        )
        cheapest = ctx.store.find_cheapest_available(q) if q else None
        return web.json_response(
            {
                "ok": True,
                "query": q,
                "count": len(groups),
                "cheapest_available": cheapest,
                "comparisons": groups,
            }
        )

    app.router.add_get("/api/cards/{id}.jpg", api_serve_card)
    app.router.add_get("/api/cards/{id}/priced.jpg", api_serve_priced_card)
    app.router.add_get("/api/v1/card-search", api_v1_card_search)

    app.router.add_get("/api/admin/cards/stats", api_admin_cards_stats)
    app.router.add_get("/api/admin/cards/list", api_admin_cards_list)
    app.router.add_post("/api/admin/cards/{id}/image", api_admin_card_replace_image)
    app.router.add_post("/api/admin/cards/{id}/flag", api_admin_card_flag)
    app.router.add_post("/api/admin/cards/queue/start", api_admin_cards_queue_start)
    app.router.add_get("/api/miniapp/bootstrap", api_bootstrap)
    app.router.add_get("/api/miniapp/products", api_products)
    app.router.add_get("/api/miniapp/products/{id}", api_product_detail)
    app.router.add_post("/api/miniapp/compatibility", api_compatibility)
    app.router.add_post("/api/miniapp/orders", api_create_order)
    app.router.add_get("/api/miniapp/orders", api_my_orders)

    app.router.add_get("/api/admin/auth-status", api_admin_auth_status)
    app.router.add_post("/api/admin/login", api_admin_login)
    app.router.add_get("/api/admin/overview", api_admin_overview)
    app.router.add_get("/api/admin/monitoring", api_admin_monitoring)
    app.router.add_get("/api/admin/orders", api_admin_orders)
    app.router.add_patch("/api/admin/orders/{id}", api_admin_update_order)
    app.router.add_delete("/api/admin/orders/{id}", api_admin_delete_order)
    app.router.add_get("/api/admin/products", api_admin_products)
    app.router.add_post("/api/admin/products", api_admin_create_product)
    app.router.add_patch("/api/admin/products/{id}", api_admin_update_product)
    app.router.add_delete("/api/admin/products/{id}", api_admin_delete_product)
    app.router.add_get("/api/admin/settings", api_admin_get_settings)
    app.router.add_patch("/api/admin/settings", api_admin_update_settings)
    app.router.add_post("/api/admin/sync", api_admin_sync)
    app.router.add_post("/api/admin/upload-r23", api_admin_upload_r23)
    app.router.add_get("/api/admin/compare", api_admin_compare)
