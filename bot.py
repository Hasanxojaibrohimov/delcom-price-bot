"""
Delcom Price Agent — 24/7 Live Telegram Personal Auto-Reply Bot (Railway)

Uses existing Railway environment variables:
  - TG_API_ID
  - TG_API_HASH
  - TG_SESSION (Telethon StringSession)
  - MARKUP_PERCENT (default: 10)
  - USD_RATE (default: 12900)
  - CURRENCY_DISPLAY (default: Ikkalasi)
  - BOT_API_KEY (optional, protects HTTP /api/* sync endpoints)
  - PORT (default: 8080, for Railway health & FortPro daily sync webhook)

Automatic live data sources:
  1. @delcomuz Telegram channel (direct MTProto sync every hour)
  2. @agecomputer Telegram channel (latest pinned Price of Age Computers.xlsx + recent posts)
  3. FortPro Gmail CSVs (bundled latest CSVs + daily HTTP push / Saved Messages file drop)
"""

from __future__ import annotations

import asyncio
import base64
import glob
import logging
import os
import random
import re
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

from aiohttp import web
from dotenv import load_dotenv
from telethon import TelegramClient, events, utils as tg_utils
from telethon.sessions import StringSession

from ai_router import FreeAIRouter
from card_renderer import stamp_price_on_existing_card
from catalog import (
    CatalogStore,
    Product,
    apply_admin_setting_command,
    format_freshness_lines,
    format_int,
    format_profit_report,
    normalize_key,
    parse_age_xlsx,
    parse_fortpro_csv,
    parse_r23_price_file,
    parse_telegram_price_post,
    strip_supplier_artifacts,
)
from image_finder import CardQueueWorker, index_telegram_photos_via_telethon
from pc_builder import (
    MAX_BUDGET_USD,
    MIN_BUDGET_USD,
    build_pc_for_budget,
    format_customer_build,
)
from product_cards_db import ProductCardsDB
from tg_bot_api import TelegramBotAPIRunner
from zero_token_search import ZeroTokenSearchEngine

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("delcom-price-bot")

TG_API_ID = int(os.environ.get("TG_API_ID") or os.environ.get("TELEGRAM_API_ID") or "0")
TG_API_HASH = (os.environ.get("TG_API_HASH") or os.environ.get("TELEGRAM_API_HASH") or "").strip()
TG_SESSION = (os.environ.get("TG_SESSION") or "").strip()
BOT_API_KEY = (os.environ.get("BOT_API_KEY") or "").strip()
PORT = int(os.environ.get("PORT", "8080"))

DATA_DIR = os.environ.get("DATA_DIR", "data")
PUBLIC_BASE_URL = (os.environ.get("PUBLIC_BASE_URL") or "https://delcom-ai-agent-production.up.railway.app").rstrip("/")
SYNC_INTERVAL_SECONDS = int(os.environ.get("SYNC_INTERVAL_SECONDS", "3600"))
OWNER_SILENCE_SECONDS = int(os.environ.get("OWNER_SILENCE_SECONDS", "0"))
CHAT_COOLDOWN_SECONDS = int(os.environ.get("CHAT_COOLDOWN_SECONDS", "2"))
MIN_TYPING_DELAY = float(os.environ.get("MIN_TYPING_DELAY", "0.8"))
MAX_TYPING_DELAY = float(os.environ.get("MAX_TYPING_DELAY", "1.8"))

SEED_MANIFEST_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data_seed", "verified_images_seed.json")

store = CatalogStore(state_path=os.path.join(DATA_DIR, "state.json"))
cards_db = ProductCardsDB(
    db_path=os.path.join(DATA_DIR, "product_cards.db"),
    cards_dir=os.path.join(DATA_DIR, "cards"),
)
zero_search = ZeroTokenSearchEngine(store=store, cards_db=cards_db, public_base_url=PUBLIC_BASE_URL)
card_worker: Optional[CardQueueWorker] = None
tg_bot_runner: Optional[TelegramBotAPIRunner] = None
ai_router = FreeAIRouter()
last_owner_reply: Dict[int, float] = {}
last_bot_reply: Dict[int, float] = {}
tg_connected = False
tg_user_name = ""


def utc_now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def load_fortpro_from_disk() -> int:
    os.makedirs(DATA_DIR, exist_ok=True)
    csv_files = sorted(glob.glob(os.path.join(DATA_DIR, "fortpro_*.csv")))
    items: List[Product] = []
    seen = set()
    for path in csv_files:
        try:
            with open(path, "rb") as f:
                parsed = parse_fortpro_csv(f.read())
            for prod in parsed:
                k = normalize_key(f"{prod.name}|{prod.currency}")
                if k not in seen:
                    seen.add(k)
                    items.append(prod)
        except Exception as exc:
            logger.error("Failed parsing FortPro CSV %s: %s", path, exc)
    store.set_source_products("fortpro", items, utc_now_str())
    logger.info("Loaded %d FortPro products from %d CSV file(s)", len(items), len(csv_files))
    return len(items)


def load_r23_from_disk() -> int:
    os.makedirs(DATA_DIR, exist_ok=True)
    r23_files = sorted(
        glob.glob(os.path.join(DATA_DIR, "r23_*.csv"))
        + glob.glob(os.path.join(DATA_DIR, "r23_*.xlsx"))
    )
    items: List[Product] = []
    seen = set()
    for path in r23_files:
        try:
            with open(path, "rb") as f:
                parsed = parse_r23_price_file(f.read(), filename=os.path.basename(path))
            for prod in parsed:
                k = normalize_key(f"{prod.name}|{prod.currency}")
                if k not in seen:
                    seen.add(k)
                    items.append(prod)
        except Exception as exc:
            logger.error("Failed parsing R23 file %s: %s", path, exc)
    if items or r23_files:
        store.set_source_products("r23", items, utc_now_str())
        logger.info("Loaded %d R23 products from %d file(s)", len(items), len(r23_files))
    return len(items)


def load_age_fallback_from_disk() -> int:
    for fname in ("age_latest.xlsx", "age_fallback.xlsx"):
        path = os.path.join(DATA_DIR, fname)
        if os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    items = parse_age_xlsx(f.read(), file_date=fname)
                if items:
                    store.set_source_products("age_xlsx", items, utc_now_str())
                    logger.info("Loaded %d Age Computers products from %s", len(items), fname)
                    return len(items)
            except Exception as exc:
                logger.error("Failed parsing Age Excel %s: %s", path, exc)
    return 0


def sync_cards_incremental() -> Dict[str, int]:
    """Incrementally sync new products & update live UZS prices/stock without rebuilding existing cards."""
    res = cards_db.sync_from_catalog(store)
    zero_search.invalidate_index()
    if card_worker is not None and res.get("new_queued", 0) > 0:
        card_worker.trigger_now()
    logger.info(
        "V5 Cards incremental sync: unique=%d new_queued=%d updated=%d",
        res["unique_total"],
        res["new_queued"],
        res["updated"],
    )
    return res


async def send_telethon_product_card(
    client: TelegramClient,
    chat_id: int,
    product: Dict[str, object],
    caption: str,
    reply_to: Optional[int] = None,
    include_price_in_image: bool = False,
) -> bool:
    """
    Send a verified 1080x1080 DELCOM product card via Telethon using Telegram media cache
    so we never re-upload bytes or re-render cards on repeat requests.
    Falls back cleanly to text-only if image is missing or unverified.
    """
    pid = str(product["product_id"])
    card_path = str(product.get("card_path") or "")
    is_verified = bool(product.get("is_ready_verified")) and bool(card_path) and os.path.exists(card_path)

    if not is_verified:
        await client.send_message(chat_id, caption, reply_to=reply_to)
        return False

    # On-demand live UZS price badge stamped into image via Python Pillow
    if include_price_in_image:
        live_uzs = zero_search.get_live_price_uzs(product)
        priced_bytes = await asyncio.to_thread(stamp_price_on_existing_card, card_path, live_uzs)
        priced_bytes_io = __import__("io").BytesIO(priced_bytes)
        priced_bytes_io.name = f"{pid}_priced.jpg"
        await client.send_file(chat_id, priced_bytes_io, caption=caption, reply_to=reply_to)
        return True

    # 1. Reuse cached Telegram media reference (0 upload bytes, 0 AI tokens!)
    cache_peer = str(product.get("telethon_cache_peer") or "").strip()
    cache_mid = product.get("telethon_cache_msg_id")
    if cache_peer and cache_mid:
        try:
            peer_arg: object = int(cache_peer) if cache_peer.lstrip("-").isdigit() else cache_peer
            cached_msg = await client.get_messages(peer_arg, ids=int(cache_mid))
            if cached_msg and getattr(cached_msg, "media", None):
                await client.send_file(chat_id, cached_msg.media, caption=caption, reply_to=reply_to)
                cards_db.record_file_id_hit(bytes_saved=int(product.get("card_size_bytes") or 75000))
                return True
        except Exception as exc:
            logger.debug("Telethon media cache refresh needed for %s: %s", pid, exc)

    # 2. First-time upload -> save packed file_id & media reference permanently!
    sent = await client.send_file(chat_id, card_path, caption=caption, reply_to=reply_to)
    try:
        packed = tg_utils.pack_bot_file_id(sent.media) if getattr(sent, "media", None) else ""
        cards_db.save_telethon_cache(pid, packed or "", str(chat_id), int(sent.id))
    except Exception as exc:
        logger.debug("Failed saving telethon file_id cache for %s: %s", pid, exc)
    return True


async def sync_telegram_channel_posts(
    client: TelegramClient,
    channel: str,
    source_name: str,
    store_key: str,
    limit: int = 200,
) -> int:
    items: List[Product] = []
    seen = set()
    try:
        async for msg in client.iter_messages(channel, limit=limit):
            text = (msg.message or "").strip()
            if not text:
                continue
            dt = msg.date.strftime("%Y-%m-%d") if msg.date else ""
            prod = parse_telegram_price_post(text, msg.id, dt, source_name, channel)
            if not prod:
                continue
            k = normalize_key(prod.name)
            if k in seen:
                continue
            seen.add(k)
            items.append(prod)
        store.set_source_products(store_key, items, utc_now_str())
        logger.info("Synced %d priced products from @%s", len(items), channel)
    except Exception as exc:
        logger.error("Failed syncing @%s: %s", channel, exc)
    return len(items)


async def sync_age_pinned_excel(client: TelegramClient) -> int:
    """Download the latest pinned or recent .xlsx price list directly from @agecomputer."""
    try:
        from telethon.tl.types import InputMessagePinned

        candidate = None
        try:
            pinned = await client.get_messages("agecomputer", ids=InputMessagePinned())
            if pinned and pinned.document and pinned.file and pinned.file.name and pinned.file.name.lower().endswith(".xlsx"):
                candidate = pinned
        except Exception:
            pass

        if candidate is None:
            async for msg in client.iter_messages("agecomputer", limit=120):
                if msg.document and msg.file and msg.file.name and msg.file.name.lower().endswith(".xlsx"):
                    candidate = msg
                    break

        if candidate is not None:
            logger.info("Downloading latest Age Excel from @agecomputer: %s", candidate.file.name)
            raw_bytes = await candidate.download_media(bytes)
            if raw_bytes:
                os.makedirs(DATA_DIR, exist_ok=True)
                with open(os.path.join(DATA_DIR, "age_latest.xlsx"), "wb") as f:
                    f.write(raw_bytes)
                dt = candidate.date.strftime("%Y-%m-%d") if candidate.date else ""
                items = parse_age_xlsx(raw_bytes, file_date=dt)
                if items:
                    store.set_source_products("age_xlsx", items, utc_now_str())
                    logger.info("Synced %d Age Computers products from @agecomputer Excel (%s)", len(items), dt)
                    return len(items)
    except Exception as exc:
        logger.error("Failed downloading pinned Excel from @agecomputer: %s", exc)

    if not store.by_source.get("age_xlsx"):
        return load_age_fallback_from_disk()
    return len(store.by_source.get("age_xlsx", []))


async def sync_all(client: TelegramClient) -> Dict[str, int]:
    load_fortpro_from_disk()
    load_r23_from_disk()
    await sync_telegram_channel_posts(client, "delcomuz", "Delcom", "delcom", limit=250)
    await sync_age_pinned_excel(client)
    await sync_telegram_channel_posts(client, "agecomputer", "Age Computers", "age_tg", limit=150)
    # Index channel photos for Priority #1 real product images
    await index_telegram_photos_via_telethon(client, cards_db, "delcomuz", limit=300)
    await index_telegram_photos_via_telethon(client, cards_db, "agecomputer", limit=400)
    sync_cards_incremental()
    c = store.counts()
    logger.info("Full sync complete: %s", c)
    return c


async def periodic_sync_loop(client: TelegramClient) -> None:
    while True:
        await asyncio.sleep(SYNC_INTERVAL_SECONDS)
        try:
            await sync_all(client)
        except Exception as exc:
            logger.error("Periodic sync error: %s", exc)


# ============================================================================
# HTTP HEALTH, UNIFIED PUBLIC API v1 (Website / Telegram / ChatGPT) & SYNC API
# ============================================================================

def check_api_auth(request: web.Request) -> bool:
    if not BOT_API_KEY:
        return False
    auth = request.headers.get("Authorization", "")
    key = request.headers.get("X-API-Key", "")
    return auth == f"Bearer {BOT_API_KEY}" or key == BOT_API_KEY


from miniapp_db import MiniAppStorage
from miniapp_routes import MiniAppContext, register_miniapp_routes

miniapp_storage = MiniAppStorage(db_path=os.path.join(DATA_DIR, "miniapp.db"))


@web.middleware
async def cors_middleware(request: web.Request, handler) -> web.StreamResponse:
    if request.method == "OPTIONS":
        resp: web.StreamResponse = web.Response(status=204)
    else:
        resp = await handler(request)
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-API-Key, X-Telegram-Init-Data"
    return resp


def build_openapi_spec() -> Dict[str, object]:
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "AIDelcom Unified Hardware Pricing & PC Builder API",
            "version": "2.0.0",
            "description": (
                "Yagona mahsulotlar bazasi va avtomatik kompyuter yig'ish algoritmi "
                "(Website, Telegram Bot va ChatGPT Actions uchun mijoz-xavfsiz API)."
            ),
        },
        "servers": [{"url": PUBLIC_BASE_URL}],
        "paths": {
            "/api/v1/products": {
                "get": {
                    "operationId": "searchProducts",
                    "summary": "Kompyuter qismlari narxini qidirish (mijoz narxi, USD va UZS)",
                    "parameters": [
                        {"name": "q", "in": "query", "required": True, "schema": {"type": "string"}},
                        {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer", "default": 5}},
                    ],
                    "responses": {"200": {"description": "Mos mahsulotlar ro'yxati (faqat sotuv narxi)"}},
                }
            },
            "/api/v1/quote": {
                "post": {
                    "operationId": "calculateQuote",
                    "summary": "Erkin matn bo'yicha narx hisoblash, budjet sborka, tahrirlash va narxsiz chiqarish",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["text"],
                                    "properties": {
                                        "text": {"type": "string", "description": "Masalan: '800$ ga kompyuter xisoplab ber' yoki 'RTX 5060 qo'y'"},
                                        "session_id": {"type": "string", "description": "Oldingi konfiguratsiyani eslab qolish uchun chat/sessiya ID"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {"200": {"description": "Mijozga tayyor konfiguratsiya yoki narx javobi"}},
                }
            },
            "/api/v1/build": {
                "post": {
                    "operationId": "buildPcForBudget",
                    "summary": "$500-$5000 budjetga 20+ variant ichidan eng unumdor mos PC yig'ish",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["budget_usd"],
                                    "properties": {
                                        "budget_usd": {"type": "number", "minimum": 500, "maximum": 5000},
                                        "role": {"type": "string", "enum": ["gaming", "office", "design", "render", "universal"], "default": "universal"},
                                        "with_monitor": {"type": "boolean", "default": False},
                                        "with_keyboard": {"type": "boolean", "default": False},
                                        "with_mouse": {"type": "boolean", "default": False},
                                        "prefer_platform": {"type": "string", "enum": ["intel", "amd"]},
                                        "session_id": {"type": "string"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {"200": {"description": "Strukturaviy mijoz-xavfsiz PC konfiguratsiyasi"}},
                }
            },
        },
    }


def build_web_app(client: Optional[TelegramClient] = None) -> web.Application:
    app = web.Application(middlewares=[cors_middleware], client_max_size=15 * 1024 * 1024)

    async def health(_request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "service": "delcom-price-bot",
                "version": "5.0.0",
                "telegram_connected": tg_connected,
                "bot_api_active": bool(tg_bot_runner and tg_bot_runner.active),
                "auto_reply_enabled": store.auto_reply_enabled,
                "admin_notify_enabled": store.admin_notify_enabled,
                "markup_mode": store.markup_mode,
                "markup_percent": store.markup_percent,
                "markup_fixed_usd": store.markup_fixed_usd,
                "product_margins": store.product_margins,
                "usd_rate": store.usd_rate,
                "currency_display": store.currency_display,
                "ai_router_providers": ai_router.active_providers(),
                "counts": store.counts(),
                "v5_cards": cards_db.get_stats(),
                "freshness": store.freshness_report(),
                "profit_today": store.get_profit_summary(),
                "last_sync": store.last_sync,
            }
        )

    async def openapi_json(_request: web.Request) -> web.Response:
        return web.json_response(build_openapi_spec())

    async def api_v1_products(request: web.Request) -> web.Response:
        q = (request.query.get("q") or "").strip()
        try:
            limit = int(request.query.get("limit") or "5")
        except ValueError:
            limit = 5
        items = store.search_public(q, limit=limit)
        return web.json_response(
            {
                "ok": True,
                "query": q,
                "count": len(items),
                "usd_rate": store.usd_rate,
                "items": items,
            }
        )

    async def api_v1_quote(request: web.Request) -> web.Response:
        body = await request.json()
        text = str(body.get("text", "")).strip()
        sid = str(body.get("session_id") or "").strip()
        record_profit = bool(body.get("record_profit", True))

        # Strict customer security: never allow dot-commands on public endpoint
        if text.startswith("."):
            return web.json_response(
                {"ok": True, "should_reply": False, "reason": "admin_command_blocked", "matches_count": 0, "reply": ""}
            )

        routed = await ai_router.route_async(text, store.usd_rate, has_session=store.has_session(sid))
        # Always include_admin=False on public unified API v1!
        res = store.handle_query(
            text,
            include_admin=False,
            routed_intent=routed,
            session_id=sid or None,
            record_profit=record_profit,
        )
        safe_keys = (
            "should_reply",
            "reason",
            "reply",
            "matches_count",
            "is_budget_build",
            "is_config",
            "is_no_price",
            "role",
            "budget_usd",
            "total_sell_usd",
            "total_sell_uzs",
            "compatible",
            "candidates_evaluated",
            "chosen_vendor",
            "router_provider",
        )
        safe_payload = {k: res[k] for k in safe_keys if k in res}
        if sid:
            safe_payload["session_id"] = sid
        return web.json_response({"ok": True, **safe_payload})

    async def api_v1_build(request: web.Request) -> web.Response:
        body = await request.json()
        try:
            budget = float(body.get("budget_usd", 0))
        except (TypeError, ValueError):
            return web.json_response({"ok": False, "error": "Invalid budget_usd"}, status=400)
        if budget < MIN_BUDGET_USD or budget > MAX_BUDGET_USD:
            return web.json_response(
                {"ok": False, "error": f"Budget must be between ${int(MIN_BUDGET_USD)} and ${int(MAX_BUDGET_USD)}"},
                status=400,
            )

        role = str(body.get("role", "universal")).lower()
        if role not in ("gaming", "office", "design", "render", "universal"):
            role = "universal"
        with_monitor = bool(body.get("with_monitor", False))
        with_keyboard = bool(body.get("with_keyboard", False))
        with_mouse = bool(body.get("with_mouse", False))
        prefer_platform = body.get("prefer_platform")
        if prefer_platform not in ("intel", "amd"):
            prefer_platform = None
        sid = str(body.get("session_id") or "").strip()
        record_profit = bool(body.get("record_profit", True))

        build = build_pc_for_budget(
            store,
            budget_usd=budget,
            role=role,
            with_monitor=with_monitor,
            with_keyboard=with_keyboard,
            with_mouse=with_mouse,
            prefer_platform=prefer_platform,
            router_provider="api_v1",
        )
        if build is None:
            return web.json_response({"ok": False, "error": "No compatible build found in current catalog"}, status=404)

        if sid:
            store.chat_sessions[sid] = build
        if record_profit:
            store.record_quote(
                sid,
                f"API build ${int(budget)} {role}",
                build.total_cost_usd,
                build.total_sell_usd,
                build.total_cost_uzs,
                build.total_sell_uzs,
                kind="api_build",
            )

        public_parts = [
            {
                "slot": slot,
                "name": strip_supplier_artifacts(part.product.name),
                "qty": qty,
                "price_usd": part.sell_usd,
                "price_uzs": part.sell_uzs,
            }
            for slot, part, qty in build.parts
        ]
        return web.json_response(
            {
                "ok": True,
                "budget_usd": build.budget_usd,
                "role": build.role,
                "with_monitor": build.with_monitor,
                "with_keyboard": build.with_keyboard,
                "with_mouse": build.with_mouse,
                "compatible": build.compatible,
                "compatibility_notes": build.compatibility_notes,
                "candidates_evaluated": build.candidates_evaluated,
                "chosen_vendor": build.chosen_vendor,
                "total_sell_usd": build.total_sell_usd,
                "total_sell_uzs": build.total_sell_uzs,
                "parts": public_parts,
                "reply": format_customer_build(build),
                "session_id": sid or None,
            }
        )

    async def api_search(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await request.json()
        text = str(body.get("text", ""))
        include_admin = bool(body.get("admin", False))
        sid = str(body.get("session_id") or "").strip() or None
        record_profit = bool(body.get("record_profit", False))
        routed = await ai_router.route_async(text, store.usd_rate, has_session=store.has_session(sid))
        res = store.handle_query(
            text,
            include_admin=include_admin,
            routed_intent=routed,
            session_id=sid,
            record_profit=record_profit,
        )
        return web.json_response({"ok": True, **res})

    async def api_profit(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        day_str = (request.query.get("date") or "").strip() or None
        return web.json_response({"ok": True, **store.get_profit_summary(day_str=day_str)})

    async def api_settings(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await request.json()
        if "markup_mode" in body and body["markup_mode"] in ("percent", "fixed"):
            store.markup_mode = str(body["markup_mode"])
        if "markup_percent" in body:
            store.markup_percent = float(body["markup_percent"])
        if "markup_fixed_usd" in body:
            store.markup_fixed_usd = float(body["markup_fixed_usd"])
        if "product_margins" in body and isinstance(body["product_margins"], dict):
            store.product_margins = body["product_margins"]
        if "usd_rate" in body:
            store.usd_rate = float(body["usd_rate"])
        if "currency_display" in body:
            store.currency_display = str(body["currency_display"])
        if "auto_reply_enabled" in body:
            store.auto_reply_enabled = bool(body["auto_reply_enabled"])
        if "admin_notify_enabled" in body:
            store.admin_notify_enabled = bool(body["admin_notify_enabled"])
        store.save_state()
        return web.json_response(
            {
                "ok": True,
                "markup_mode": store.markup_mode,
                "markup_percent": store.markup_percent,
                "markup_fixed_usd": store.markup_fixed_usd,
                "product_margins": store.product_margins,
                "usd_rate": store.usd_rate,
                "currency_display": store.currency_display,
                "auto_reply_enabled": store.auto_reply_enabled,
                "admin_notify_enabled": store.admin_notify_enabled,
            }
        )

    async def api_upload_fortpro(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await request.json()
        files = body.get("files") or []
        if not files:
            return web.json_response({"ok": False, "error": "No files provided"}, status=400)
        os.makedirs(DATA_DIR, exist_ok=True)
        for old in glob.glob(os.path.join(DATA_DIR, "fortpro_*.csv")):
            os.remove(old)
        for idx, item in enumerate(files, 1):
            raw = base64.b64decode(item["content_b64"])
            with open(os.path.join(DATA_DIR, f"fortpro_{idx}.csv"), "wb") as f:
                f.write(raw)
        count = load_fortpro_from_disk()
        sync_cards_incremental()
        return web.json_response({"ok": True, "fortpro_count": count, "counts": store.counts()})

    async def api_upload_r23(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await request.json()
        files = body.get("files") or []
        if not files:
            return web.json_response({"ok": False, "error": "No files provided"}, status=400)
        os.makedirs(DATA_DIR, exist_ok=True)
        for old in glob.glob(os.path.join(DATA_DIR, "r23_*")):
            os.remove(old)
        for idx, item in enumerate(files, 1):
            raw = base64.b64decode(item["content_b64"])
            ext = ".xlsx" if str(item.get("filename", "")).lower().endswith(".xlsx") else ".csv"
            with open(os.path.join(DATA_DIR, f"r23_{idx}{ext}"), "wb") as f:
                f.write(raw)
        count = load_r23_from_disk()
        sync_cards_incremental()
        return web.json_response({"ok": True, "r23_count": count, "counts": store.counts()})

    async def api_sync(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        if client is None:
            return web.json_response({"ok": False, "error": "Telegram client unavailable"}, status=503)
        counts = await sync_all(client)
        return web.json_response({"ok": True, "counts": counts, "freshness": store.freshness_report()})

    app.router.add_get("/health", health)
    app.router.add_get("/openapi.json", openapi_json)
    app.router.add_get("/api/v1/products", api_v1_products)
    app.router.add_post("/api/v1/quote", api_v1_quote)
    app.router.add_post("/api/v1/build", api_v1_build)
    app.router.add_post("/api/search", api_search)
    app.router.add_get("/api/profit", api_profit)
    app.router.add_post("/api/settings", api_settings)
    app.router.add_post("/api/fortpro", api_upload_fortpro)
    app.router.add_post("/api/r23", api_upload_r23)
    app.router.add_post("/api/sync", api_sync)

    miniapp_ctx = MiniAppContext(
        store=store,
        storage=miniapp_storage,
        tg_client=client,
        sync_callback=(lambda: sync_all(client)) if client is not None else None,
        bot_api_key=BOT_API_KEY,
        cards_db=cards_db,
        card_worker=card_worker,
        zero_search=zero_search,
    )
    register_miniapp_routes(app, miniapp_ctx)
    return app


# ============================================================================
# MAIN TELETHON USERBOT RUNTIME
# ============================================================================

async def main() -> None:
    global tg_connected, tg_user_name, card_worker, tg_bot_runner

    if not TG_API_ID or not TG_API_HASH or not TG_SESSION:
        raise SystemExit("ERROR: TG_API_ID, TG_API_HASH, and TG_SESSION must be set.")

    # Pre-load local baseline data immediately (Delcom/Age/FortPro/R23)
    load_fortpro_from_disk()
    load_r23_from_disk()
    load_age_fallback_from_disk()
    sync_cards_incremental()

    logger.info("Connecting to Telegram via StringSession...")
    client = TelegramClient(StringSession(TG_SESSION), TG_API_ID, TG_API_HASH)
    await client.connect()
    if not await client.is_user_authorized():
        raise SystemExit("ERROR: TG_SESSION is not authorized. Please regenerate StringSession.")

    me = await client.get_me()
    tg_connected = True
    tg_user_name = f"{me.first_name or ''} {me.last_name or ''}".strip()
    logger.info("Telegram authorized successfully! User ID=%s", me.id)

    # Initialize V5 background card worker & optional Bot API interactive runner
    card_worker = CardQueueWorker(
        cards_db=cards_db,
        tg_client=client,
        seed_manifest_path=SEED_MANIFEST_PATH,
        batch_size=20,
        per_item_delay=0.6,
    )

    async def _notify_admin_saved(text_msg: str) -> None:
        try:
            await client.send_message(me.id, text_msg)
        except Exception as exc:
            logger.debug("Admin notify error: %s", exc)

    tg_bot_runner = TelegramBotAPIRunner(
        store=store,
        storage=miniapp_storage,
        cards_db=cards_db,
        search_engine=zero_search,
        notify_admin_cb=_notify_admin_saved,
        public_base_url=PUBLIC_BASE_URL,
    )

    # Start HTTP health & FortPro/R23/Admin sync server
    web_app = build_web_app(client)
    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info("HTTP server listening on port %d", PORT)

    # Initial live sync from @delcomuz & @agecomputer + incremental card sync
    await sync_all(client)

    # Start background hourly sync, non-blocking V5 card worker, and optional Bot API runner
    sync_task = asyncio.create_task(periodic_sync_loop(client))
    card_worker.start()
    tg_bot_runner.start()

    # --- Saved Messages Admin Commands & Manual Takeover Tracker ---
    @client.on(events.NewMessage(outgoing=True))
    async def on_outgoing(event: events.NewMessage.Event) -> None:
        if not event.is_private:
            return

        # Saved Messages admin controls + direct CSV/XLSX upload (FortPro, Age, R23)
        if event.chat_id == me.id:
            if event.document and event.file and event.file.name:
                fname = event.file.name.lower()
                if "r23" in fname and (fname.endswith(".csv") or fname.endswith(".xlsx")):
                    raw = await event.download_media(bytes)
                    if raw:
                        os.makedirs(DATA_DIR, exist_ok=True)
                        ext = ".xlsx" if fname.endswith(".xlsx") else ".csv"
                        with open(os.path.join(DATA_DIR, f"r23_1{ext}"), "wb") as f:
                            f.write(raw)
                        total_r23 = load_r23_from_disk()
                        sres = sync_cards_incremental()
                        await event.reply(
                            f"✅ R23 prays yuklandi! Mahsulotlar: {total_r23}\n"
                            f"🆕 Yangi kartochkalar navbatiga qo'shildi: {sres['new_queued']}"
                        )
                    return
                if fname.endswith(".csv"):
                    raw = await event.download_media(bytes)
                    if raw:
                        os.makedirs(DATA_DIR, exist_ok=True)
                        parsed = parse_fortpro_csv(raw)
                        slot = "fortpro_2.csv" if any(p.currency == "UZS" for p in parsed) else "fortpro_1.csv"
                        with open(os.path.join(DATA_DIR, slot), "wb") as f:
                            f.write(raw)
                        total_fp = load_fortpro_from_disk()
                        sres = sync_cards_incremental()
                        await event.reply(
                            f"✅ FortPro fayl yuklandi! Jami FortPro: {total_fp}\n"
                            f"🆕 Yangi kartochka navbati: {sres['new_queued']} | Narx yangilandi: {sres['updated']}"
                        )
                    return
                if fname.endswith(".xlsx"):
                    raw = await event.download_media(bytes)
                    if raw:
                        os.makedirs(DATA_DIR, exist_ok=True)
                        with open(os.path.join(DATA_DIR, "age_latest.xlsx"), "wb") as f:
                            f.write(raw)
                        items = parse_age_xlsx(raw, file_date=datetime.now().strftime("%Y-%m-%d"))
                        store.set_source_products("age_xlsx", items, utc_now_str())
                        sres = sync_cards_incremental()
                        await event.reply(
                            f"✅ Age Excel yuklandi! Jami: {len(items)} ta.\n"
                            f"🆕 Yangi kartochka navbati: {sres['new_queued']} | Narx yangilandi: {sres['updated']}"
                        )
                    return

            text = (event.raw_text or "").strip()
            if not text.startswith("."):
                return
            low = text.lower()

            if low == ".cards":
                st = cards_db.get_stats()
                await event.reply(
                    f"🖼 AIDelcom V5 — Smart Product Cards holati:\n"
                    f"• Noyob mahsulotlar: {st['total_unique_products']}\n"
                    f"• Tayyor kartochkalar: {st['ready_cards']}\n"
                    f"• Tasdiqlangan haqiqiy rasm: {st['verified_real_images']}\n"
                    f"• Rasmi topilmagan: {st['missing_images']}\n"
                    f"• Ogohlantirishlar: {st['mismatch_warnings']}\n"
                    f"• Telegram file_id keshi: {st['telegram_file_id_cached']} (hit: {st['file_id_cache_hits']})\n"
                    f"• AI tokensiz so'rovlar: {st['zero_token_queries']} (AI token: {st['ai_tokens_total']})\n"
                    f"• O'rtacha tezlik: {st['avg_response_ms']} ms\n"
                    f"• Disk / RAM: {st['cards_disk_mb']} MB / {st['server_rss_mb']} MB (tejalgan trafik: {st['traffic_saved_mb']} MB)"
                )
                return

            if low.startswith(".card "):
                q = text[6:].strip()
                zt = zero_search.process_message(q, session_id=str(me.id), include_admin=True, is_bot_api=False)
                if zt.mode in ("single_card", "priced_card") and zt.product:
                    await send_telethon_product_card(
                        client,
                        me.id,
                        zt.product,
                        zt.caption,
                        reply_to=event.id,
                        include_price_in_image=zt.include_price_in_image,
                    )
                    if zt.admin_reply:
                        await client.send_message(me.id, zt.admin_reply)
                elif zt.mode == "disambiguate":
                    await event.reply(zt.text_reply)
                else:
                    await event.reply("⚠️ Ushbu model bo'yicha kartochka topilmadi.")
                return

            if low == ".bot on":
                store.auto_reply_enabled = True
                store.save_state()
                await event.reply("✅ Avto-javob YOQILDI.")
                return
            if low == ".bot off":
                store.auto_reply_enabled = False
                store.save_state()
                await event.reply("⏸️ Avto-javob O'CHIRILDI.")
                return
            if low == ".log on":
                store.admin_notify_enabled = True
                store.save_state()
                await event.reply("✅ Admin foyda/tannarx hisobotlari YOQILDI (Saved Messages'ga keladi).")
                return
            if low == ".log off":
                store.admin_notify_enabled = False
                store.save_state()
                await event.reply("⏸️ Admin foyda/tannarx hisobotlari O'CHIRILDI.")
                return
            if low == ".ai":
                provs = "\n".join(f"  • {p}" for p in ai_router.active_providers())
                await event.reply(
                    f"🧠 Bepul AI Router holati (pullik API yo'q):\n{provs}\n\n"
                    "⚡ Oddiy mahsulot qidirish va kartochka yuborish: 0 AI token (Zero Token Search)."
                )
                return
            if low == ".bot status":
                c = store.counts()
                prof = store.get_profit_summary()
                vst = cards_db.get_stats()
                await event.reply(
                    f"🤖 AIDelcom V5 Holat: {'YOQILGAN ✅' if store.auto_reply_enabled else 'OCHIRILGAN ⏸️'}\n"
                    f"🔐 Admin hisobot: {'YOQILGAN ✅' if store.admin_notify_enabled else 'OCHIRILGAN ⏸️'}\n"
                    f"📊 Jami baza: {c['total']} ta ({vst['total_unique_products']} noyob)\n"
                    f"🖼 Tayyor kartochkalar: {vst['verified_real_images']} | File ID kesh: {vst['telegram_file_id_cached']}\n"
                    f"⚡ Zero-token so'rovlar: {vst['zero_token_queries']} (o'rtacha {vst['avg_response_ms']} ms)\n"
                    f"{format_freshness_lines(store)}\n"
                    f"💰 Ustama: {store.margin_summary_str()}\n"
                    f"💵 USD kursi: {format_int(store.usd_rate)} so'm\n"
                    f"💱 Valyuta: {store.currency_display}\n"
                    f"📈 Bugungi takliflar: {prof['quotes_count']} ta (potensial foyda: ${format_int(prof['profit_usd'])})"
                )
                return
            if low == ".sync":
                await event.reply("🔄 Bazalar yangilanmoqda (@delcomuz, @agecomputer, FortPro, R23)...")
                c = await sync_all(client)
                await event.reply(
                    f"✅ Yangilandi! Jami: {c['total']} ta mahsulot\n"
                    f"{format_freshness_lines(store)}"
                )
                return

            # .rate, .margin, .profit today, .fresh, .ustama, .kurs, .valyuta
            cmd_reply = apply_admin_setting_command(text, store)
            if cmd_reply is not None:
                sync_cards_incremental()
                await event.reply(cmd_reply)
                return

            owner_sid = str(me.id)
            if low.startswith(".build ") or low.startswith(".build\n"):
                q = text[6:].strip()
                if not re.search(r"(kompyuter|sborka|yig|hisobla|xisopla|pc|пк|комп)", q, re.I):
                    q = f"{q} kompyuter yig'ib ber"
                routed = await ai_router.route_async(q, store.usd_rate, has_session=store.has_session(owner_sid))
                res = store.handle_query(q, include_admin=True, routed_intent=routed, session_id=owner_sid, record_profit=False)
                if res["should_reply"] and res["reply"]:
                    await event.reply(f"👤 Mijozga ko'rinadigan javob:\n\n{res['reply']}")
                    if res.get("admin_reply"):
                        await client.send_message(me.id, str(res["admin_reply"]))
                else:
                    await event.reply(f"⚠️ Konfiguratsiya topilmadi (sabab: {res.get('reason', 'nomaʼlum')}).")
                return
            if low.startswith(".admin ") or low.startswith(".admin\n"):
                q = text[6:].strip()
                routed = await ai_router.route_async(q, store.usd_rate, has_session=store.has_session(owner_sid))
                res = store.handle_query(q, include_admin=True, routed_intent=routed, session_id=owner_sid, record_profit=False)
                if res.get("admin_reply"):
                    await event.reply(str(res["admin_reply"]))
                else:
                    await event.reply(f"⚠️ Topilmadi (sabab: {res.get('reason', 'topilmadi')}).")
                return
            if low.startswith(".test ") or low.startswith(".test\n"):
                q = text[5:].strip()
                routed = await ai_router.route_async(q, store.usd_rate, has_session=store.has_session(owner_sid))
                res = store.handle_query(q, include_admin=True, routed_intent=routed, session_id=owner_sid, record_profit=False)
                if res["should_reply"] and res["reply"]:
                    await event.reply(f"🧪 Mijozga ketadigan javob:\n\n{res['reply']}")
                    if res.get("admin_reply"):
                        await client.send_message(me.id, str(res["admin_reply"]))
                else:
                    await event.reply(f"🧪 Javob yuborilmaydi (sabab: {res.get('reason', 'topilmadi')}).")
                return
            return

        # Track manual owner messages to customers (ignore our own auto-replies within 2.5s)
        now = time.time()
        if now - last_bot_reply.get(event.chat_id, 0) > 2.5:
            last_owner_reply[event.chat_id] = now

    # --- Incoming Personal DM Auto-Reply (V5 Zero Token Search First!) ---
    @client.on(events.NewMessage(incoming=True))
    async def on_incoming(event: events.NewMessage.Event) -> None:
        if not store.auto_reply_enabled:
            return
        if not event.is_private:
            return

        text = (event.raw_text or "").strip()
        if len(text) < 1:
            return

        # Strict security guard: NEVER accept or reply to admin dot-commands from strangers!
        if text.startswith("."):
            logger.warning("Blocked admin dot-command attempt from non-admin chat=%s: %s", event.chat_id, text[:60])
            return

        sender = await event.get_sender()
        if not sender or getattr(sender, "bot", False) or getattr(sender, "is_self", False):
            return

        chat_id = event.chat_id
        now = time.time()

        if OWNER_SILENCE_SECONDS > 0 and now - last_owner_reply.get(chat_id, 0) < OWNER_SILENCE_SECONDS:
            logger.info("Skipping chat %s (owner replied manually recently)", chat_id)
            return

        if now - last_bot_reply.get(chat_id, 0) < CHAT_COOLDOWN_SECONDS:
            logger.info("Skipping chat %s (cooldown)", chat_id)
            return

        sid = str(chat_id)
        cust_name = f"{getattr(sender, 'first_name', '') or ''} {getattr(sender, 'last_name', '') or ''}".strip() or str(chat_id)

        # === AIDelcom V5: ZERO TOKEN SEARCH PIPELINE (0 AI TOKENS!) ===
        zt = zero_search.process_message(
            text,
            session_id=sid,
            include_admin=store.admin_notify_enabled,
            is_bot_api=False,
        )

        if zt.mode == "ignore":
            return

        if zt.mode in ("single_card", "priced_card") and zt.product:
            last_bot_reply[chat_id] = time.time()
            await send_telethon_product_card(
                client,
                chat_id,
                zt.product,
                zt.caption,
                reply_to=event.id,
                include_price_in_image=zt.include_price_in_image,
            )
            logger.info(
                "V5 Zero-Token card reply chat=%s product=%s verified_img=%s latency=%.1fms tokens=0",
                chat_id,
                zt.product["product_id"],
                zt.has_verified_card,
                zt.latency_ms,
            )
            if store.admin_notify_enabled and zt.admin_reply:
                try:
                    header = f"👤 Mijoz: {cust_name} (ID: {chat_id})\n💬 So'rov: {text[:160]}\n\n"
                    await client.send_message(me.id, header + zt.admin_reply)
                except Exception as exc:
                    logger.warning("Failed sending admin V5 summary: %s", exc)
            return

        if zt.mode == "disambiguate" and zt.text_reply:
            last_bot_reply[chat_id] = time.time()
            await event.reply(zt.text_reply)
            logger.info("V5 Disambiguation sent to chat=%s (%d options, tokens=0)", chat_id, len(zt.candidates))
            return

        if zt.mode == "kit_album" and zt.album_products:
            last_bot_reply[chat_id] = time.time()
            files_to_send = [p["card_path"] for p in zt.album_products if p.get("card_path") and os.path.exists(p["card_path"])][:10]
            if files_to_send:
                await client.send_file(chat_id, files_to_send, caption=zt.caption, reply_to=event.id)
                logger.info("V5 Kit album sent to chat=%s (%d cards, tokens=0)", chat_id, len(files_to_send))
                return

        if zt.mode == "action_reply" and zt.text_reply:
            last_bot_reply[chat_id] = time.time()
            await event.reply(zt.text_reply)
            if zt.action_type == "order" and zt.product:
                try:
                    live_uzs = zero_search.get_live_price_uzs(zt.product)
                    miniapp_storage.create_order(
                        {
                            "customer_name": cust_name,
                            "tg_user_id": str(chat_id),
                            "tg_username": str(getattr(sender, "username", "") or ""),
                            "phone": "Telegram DM",
                            "items": [
                                {
                                    "id": zt.product["product_id"],
                                    "name": zt.product["display_name"],
                                    "category": zt.product["category"],
                                    "qty": 1,
                                    "price_uzs": live_uzs,
                                    "price_usd": float(zt.product.get("price_usd") or 0),
                                }
                            ],
                            "total_uzs": live_uzs,
                            "total_usd": float(zt.product.get("price_usd") or 0),
                            "usd_rate": store.usd_rate,
                            "markup_percent": store.markup_percent,
                            "include_assembly": False,
                        }
                    )
                except Exception as exc:
                    logger.warning("Order save error: %s", exc)
            if store.admin_notify_enabled and zt.admin_reply:
                try:
                    header = f"👤 Mijoz: {cust_name} (ID: {chat_id})\n💬 So'rov: {text[:160]}\n\n"
                    await client.send_message(me.id, header + zt.admin_reply)
                except Exception:
                    pass
            return

        # === Existing Multi-Item Table & Autonomous PC Builder Path ===
        if len(text) < 2:
            return
        routed = await ai_router.route_async(text, store.usd_rate, has_session=store.has_session(sid))
        res = store.handle_query(
            text,
            include_admin=store.admin_notify_enabled,
            routed_intent=routed,
            session_id=sid,
            record_profit=True,
        )
        logger.info(
            "Incoming DM chat=%s len=%d -> should_reply=%s reason=%s matches=%s router=%s",
            chat_id,
            len(text),
            res["should_reply"],
            res.get("reason", "matched"),
            res["matches_count"],
            res.get("router_provider", "local_nlu"),
        )
        if not res["should_reply"] or not res["reply"]:
            return

        async with client.action(chat_id, "typing"):
            await asyncio.sleep(random.uniform(MIN_TYPING_DELAY, MAX_TYPING_DELAY))

        last_bot_reply[chat_id] = time.time()
        await event.reply(str(res["reply"]))
        logger.info("Auto-replied to chat %s (%d matches)", chat_id, res["matches_count"])

        if store.admin_notify_enabled and res.get("admin_reply"):
            try:
                header = f"👤 Mijoz: {cust_name} (ID: {chat_id})\n💬 So'rov: {text[:160]}\n\n"
                await client.send_message(me.id, header + str(res["admin_reply"]))
            except Exception as exc:
                logger.warning("Failed sending admin P&L summary to Saved Messages: %s", exc)

    logger.info("AIDelcom V5 Auto-reply listener is LIVE! Waiting for incoming personal DMs...")
    try:
        await client.run_until_disconnected()
    finally:
        sync_task.cancel()
        if card_worker is not None:
            card_worker.stop()
        if tg_bot_runner is not None:
            tg_bot_runner.stop()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
