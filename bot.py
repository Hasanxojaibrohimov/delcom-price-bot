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
import json
from telethon import TelegramClient, events
from telethon.sessions import StringSession

from ai_router import FreeAIRouter
from catalog import (
    CatalogStore,
    Product,
    apply_admin_setting_command,
    diff_source_products,
    format_freshness_lines,
    format_int,
    format_profit_report,
    merge_delcom_products,
    normalize_key,
    parse_age_xlsx,
    parse_delcom_products_json,
    parse_fortpro_csv,
    parse_r23_xls_with_report,
    parse_telegram_price_post,
    strip_supplier_artifacts,
)
from delcom_sync import run_incremental_delcom_sync, seconds_until_next_1900_tashkent
from pc_builder import (
    MAX_BUDGET_USD,
    MIN_BUDGET_USD,
    build_pc_for_budget,
    format_customer_build,
)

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
BUNDLED_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bundled_data")
R23_XLS_URL = (os.environ.get("R23_XLS_URL") or "").strip()
SYNC_INTERVAL_SECONDS = int(os.environ.get("SYNC_INTERVAL_SECONDS", "3600"))
OWNER_SILENCE_SECONDS = int(os.environ.get("OWNER_SILENCE_SECONDS", "0"))
CHAT_COOLDOWN_SECONDS = int(os.environ.get("CHAT_COOLDOWN_SECONDS", "2"))
MIN_TYPING_DELAY = float(os.environ.get("MIN_TYPING_DELAY", "0.8"))
MAX_TYPING_DELAY = float(os.environ.get("MAX_TYPING_DELAY", "1.8"))

store = CatalogStore(state_path=os.path.join(DATA_DIR, "state.json"))
ai_router = FreeAIRouter()
last_owner_reply: Dict[int, float] = {}
last_bot_reply: Dict[int, float] = {}
tg_connected = False
tg_user_name = ""
active_miniapp_ctx = None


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


def ingest_r23_bytes(raw_bytes: bytes, filename: str = "r23_latest.xls", persist: bool = True) -> Dict[str, object]:
    """
    Parse an R23 .xls price list, compute diff against current R23 inventory,
    persist to DATA_DIR for restarts, and hot-reload CatalogStore + Mini App cache.
    """
    prev_items = list(store.by_source.get("r23", []))
    items, report = parse_r23_xls_with_report(raw_bytes, filename=filename)
    diff = diff_source_products(prev_items, items)

    if items:
        if persist:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(os.path.join(DATA_DIR, "r23_latest.xls"), "wb") as f:
                f.write(raw_bytes)
            with open(os.path.join(DATA_DIR, "r23_meta.json"), "w", encoding="utf-8") as mf:
                json.dump(
                    {
                        "filename": filename,
                        "detected_date": report.get("detected_date", ""),
                        "updated_at": utc_now_str(),
                    },
                    mf,
                    ensure_ascii=False,
                    indent=2,
                )
        store.set_source_products("r23", items, utc_now_str())
        store.r23_last_report = {**report, "diff": diff}
        if active_miniapp_ctx is not None:
            active_miniapp_ctx.bump_version()
        logger.info(
            "Loaded %d R23 products from %s (added=%d, updated=%d, removed=%d, skipped_no_price=%d)",
            len(items),
            filename,
            diff["added"],
            diff["updated"],
            diff["removed"],
            report.get("skipped_no_price", 0),
        )
    else:
        logger.warning("R23 import produced 0 valid products from %s: %s", filename, report.get("errors"))

    return {
        "ok": bool(items),
        "r23_count": len(items),
        "report": report,
        "diff": diff,
        "counts": store.counts(),
    }


def load_r23_from_disk() -> int:
    """Load latest R23 .xls from DATA_DIR (or seed from bundled_data on first boot)."""
    os.makedirs(DATA_DIR, exist_ok=True)
    target_path = os.path.join(DATA_DIR, "r23_latest.xls")
    meta_path = os.path.join(DATA_DIR, "r23_meta.json")
    chosen_path = ""
    chosen_filename = ""

    # Check if a newer .xls was dropped directly into DATA_DIR
    xls_candidates = sorted(
        glob.glob(os.path.join(DATA_DIR, "*.xls")),
        key=lambda p: os.path.getmtime(p),
        reverse=True,
    )
    if xls_candidates:
        chosen_path = xls_candidates[0]
        chosen_filename = os.path.basename(chosen_path)
        if os.path.abspath(chosen_path) == os.path.abspath(target_path) and os.path.exists(meta_path):
            try:
                with open(meta_path, "r", encoding="utf-8") as mf:
                    meta = json.load(mf)
                if meta.get("filename"):
                    chosen_filename = str(meta["filename"])
            except Exception:
                pass
    else:
        # Seed baseline R23 file from bundled_data on fresh deployment volume
        bundled_xls = sorted(glob.glob(os.path.join(BUNDLED_DATA_DIR, "r23_*.xls")))
        if bundled_xls:
            chosen_path = bundled_xls[-1]
            chosen_filename = os.path.basename(chosen_path)
            try:
                with open(chosen_path, "rb") as src, open(target_path, "wb") as dst:
                    dst.write(src.read())
                with open(meta_path, "w", encoding="utf-8") as mf:
                    json.dump(
                        {
                            "filename": chosen_filename,
                            "updated_at": utc_now_str(),
                        },
                        mf,
                        ensure_ascii=False,
                        indent=2,
                    )
                chosen_path = target_path
            except Exception as exc:
                logger.warning("Could not copy bundled R23 XLS to DATA_DIR: %s", exc)

    if not chosen_path or not os.path.exists(chosen_path):
        return 0

    try:
        with open(chosen_path, "rb") as f:
            raw = f.read()
        res = ingest_r23_bytes(raw, filename=chosen_filename, persist=False)
        return int(res.get("r23_count", 0))
    except Exception as exc:
        logger.error("Failed loading R23 XLS %s: %s", chosen_path, exc)
        return 0


def load_delcom_json_from_disk() -> List[Product]:
    """Load full 6-month Delcom_Products.json catalog (DATA_DIR first, bundled_data fallback)."""
    candidates = [
        os.path.join(DATA_DIR, "Delcom_Products.json"),
        os.path.join(BUNDLED_DATA_DIR, "Delcom_Products.json"),
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    items = parse_delcom_products_json(f.read())
                if items:
                    existing = store.by_source.get("delcom", [])
                    merged = merge_delcom_products(existing, items)
                    store.set_source_products("delcom", merged, utc_now_str())
                    logger.info("Loaded %d Delcom products from %s (merged total: %d)", len(items), path, len(merged))
                    return items
            except Exception as exc:
                logger.error("Failed parsing Delcom_Products.json %s: %s", path, exc)
    return []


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
        if store_key == "delcom":
            json_items = load_delcom_json_from_disk()
            items = merge_delcom_products(items, json_items)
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


async def sync_r23_remote() -> int:
    """Optionally download latest R23 .xls if R23_XLS_URL is configured; always reload disk R23."""
    if R23_XLS_URL:
        try:
            import aiohttp
            async with aiohttp.ClientSession() as session:
                async with session.get(R23_XLS_URL, timeout=aiohttp.ClientTimeout(total=25)) as resp:
                    if resp.status == 200:
                        raw = await resp.read()
                        if raw:
                            fn = os.path.basename(R23_XLS_URL.split("?")[0]) or "r23_remote.xls"
                            res = ingest_r23_bytes(raw, filename=fn, persist=True)
                            if res.get("ok"):
                                return int(res.get("r23_count", 0))
        except Exception as exc:
            logger.warning("Failed remote R23 sync from R23_XLS_URL: %s", exc)
    return load_r23_from_disk()


async def sync_all(client: TelegramClient) -> Dict[str, int]:
    load_fortpro_from_disk()
    load_delcom_json_from_disk()
    await sync_r23_remote()
    await sync_telegram_channel_posts(client, "delcomuz", "Delcom", "delcom", limit=250)
    await sync_age_pinned_excel(client)
    await sync_telegram_channel_posts(client, "agecomputer", "Age Computers", "age_tg", limit=150)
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


async def daily_delcom_1900_loop() -> None:
    """Every day at 19:00 Asia/Tashkent (UTC+5), incrementally sync new/edited @delcomuz posts & Excel/JSON."""
    while True:
        wait_sec = seconds_until_next_1900_tashkent()
        logger.info("Daily 19:00 Tashkent Delcom sync scheduled in %.0f seconds", wait_sec)
        await asyncio.sleep(wait_sec)
        try:
            await asyncio.to_thread(
                run_incremental_delcom_sync,
                data_dir=DATA_DIR,
                excel_out_dir=DATA_DIR,
                store=store,
                regenerate_excels=True,
            )
            if active_miniapp_ctx is not None:
                active_miniapp_ctx.bump_version()
        except Exception as exc:
            logger.error("Daily 19:00 Delcom sync error: %s", exc)


PUBLIC_BASE_URL = (os.environ.get("PUBLIC_BASE_URL") or "https://delcom-ai-agent-production.up.railway.app").rstrip("/")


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
    global active_miniapp_ctx
    app = web.Application(middlewares=[cors_middleware], client_max_size=15 * 1024 * 1024)

    async def health(_request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "service": "delcom-price-bot",
                "version": "2.1.0",
                "telegram_connected": tg_connected,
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
                "freshness": store.freshness_report(),
                "r23_report": store.r23_last_report,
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
                "reply": format_customer_build(
                    build,
                    currency_display=store.currency_display,
                    usd_rate=store.usd_rate,
                ),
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
        if active_miniapp_ctx is not None:
            active_miniapp_ctx.bump_version()
        return web.json_response({"ok": True, "fortpro_count": count, "counts": store.counts()})

    async def api_upload_r23(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        raw = b""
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
                    raw = await part.read(decode=False)
                    break
        else:
            body = await request.json()
            filename = str(body.get("filename") or filename)
            b64 = str(body.get("content_b64") or "")
            if b64:
                raw = base64.b64decode(b64)
        if not raw:
            return web.json_response({"ok": False, "error": "No R23 XLS file provided"}, status=400)
        res = ingest_r23_bytes(raw, filename=filename, persist=True)
        return web.json_response(res)

    async def api_compare(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        q = (request.query.get("q") or "").strip()
        only_dup = request.query.get("duplicates_only") in ("1", "true", "yes")
        only_in_stock = request.query.get("in_stock", "1") not in ("0", "false", "no")
        try:
            limit = max(1, min(int(request.query.get("limit") or "25"), 100))
        except ValueError:
            limit = 25
        groups = store.compare_suppliers(query=q, only_in_stock=only_in_stock, only_duplicates=only_dup, limit=limit)
        cheapest = store.find_cheapest_available(q) if q else None
        return web.json_response(
            {
                "ok": True,
                "query": q,
                "count": len(groups),
                "cheapest_available": cheapest,
                "comparisons": groups,
            }
        )

    async def api_sync(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        if client is None:
            return web.json_response({"ok": False, "error": "Telegram client unavailable"}, status=503)
        counts = await sync_all(client)
        return web.json_response({"ok": True, "counts": counts, "freshness": store.freshness_report()})

    async def api_sync_delcom(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        res = await asyncio.to_thread(
            run_incremental_delcom_sync,
            data_dir=DATA_DIR,
            excel_out_dir=DATA_DIR,
            store=store,
            regenerate_excels=True,
        )
        return web.json_response(res)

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
    app.router.add_get("/api/compare", api_compare)
    app.router.add_post("/api/sync", api_sync)
    app.router.add_post("/api/sync-delcom", api_sync_delcom)

    miniapp_ctx = MiniAppContext(
        store=store,
        storage=miniapp_storage,
        tg_client=client,
        sync_callback=(lambda: sync_all(client)) if client is not None else None,
        bot_api_key=BOT_API_KEY,
        r23_upload_callback=ingest_r23_bytes,
    )
    active_miniapp_ctx = miniapp_ctx
    register_miniapp_routes(app, miniapp_ctx)
    return app


# ============================================================================
# MAIN TELETHON USERBOT RUNTIME
# ============================================================================

async def main() -> None:
    global tg_connected, tg_user_name

    if not TG_API_ID or not TG_API_HASH or not TG_SESSION:
        raise SystemExit("ERROR: TG_API_ID, TG_API_HASH, and TG_SESSION must be set.")

    # Pre-load local baseline data immediately
    load_delcom_json_from_disk()
    load_fortpro_from_disk()
    load_age_fallback_from_disk()
    load_r23_from_disk()

    logger.info("Connecting to Telegram via StringSession...")
    client = TelegramClient(StringSession(TG_SESSION), TG_API_ID, TG_API_HASH)
    await client.connect()
    if not await client.is_user_authorized():
        raise SystemExit("ERROR: TG_SESSION is not authorized. Please regenerate StringSession.")

    me = await client.get_me()
    tg_connected = True
    tg_user_name = f"{me.first_name or ''} {me.last_name or ''}".strip()
    logger.info("Telegram authorized successfully! User ID=%s", me.id)

    # Start HTTP health & FortPro sync server
    web_app = build_web_app(client)
    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info("HTTP server listening on port %d", PORT)

    # Initial live sync from @delcomuz, @agecomputer, FortPro & R23
    await sync_all(client)

    # Start background hourly sync & daily 19:00 Asia/Tashkent Delcom incremental sync
    sync_task = asyncio.create_task(periodic_sync_loop(client))
    daily_1900_task = asyncio.create_task(daily_delcom_1900_loop())

    # --- Saved Messages Admin Commands & Manual Takeover Tracker ---
    @client.on(events.NewMessage(outgoing=True))
    async def on_outgoing(event: events.NewMessage.Event) -> None:
        if not event.is_private:
            return

        # Saved Messages admin controls + direct CSV/XLSX/XLS upload
        if event.chat_id == me.id:
            if event.document and event.file and event.file.name:
                fname = event.file.name.lower()
                if fname.endswith(".csv"):
                    raw = await event.download_media(bytes)
                    if raw:
                        os.makedirs(DATA_DIR, exist_ok=True)
                        parsed = parse_fortpro_csv(raw)
                        slot = "fortpro_2.csv" if any(p.currency == "UZS" for p in parsed) else "fortpro_1.csv"
                        with open(os.path.join(DATA_DIR, slot), "wb") as f:
                            f.write(raw)
                        total_fp = load_fortpro_from_disk()
                        if active_miniapp_ctx is not None:
                            active_miniapp_ctx.bump_version()
                        await event.reply(f"✅ FortPro fayl yuklandi! Jami FortPro mahsulotlar: {total_fp}")
                    return
                if fname.endswith(".xlsx"):
                    raw = await event.download_media(bytes)
                    if raw:
                        os.makedirs(DATA_DIR, exist_ok=True)
                        with open(os.path.join(DATA_DIR, "age_latest.xlsx"), "wb") as f:
                            f.write(raw)
                        items = parse_age_xlsx(raw, file_date=datetime.now().strftime("%Y-%m-%d"))
                        store.set_source_products("age_xlsx", items, utc_now_str())
                        if active_miniapp_ctx is not None:
                            active_miniapp_ctx.bump_version()
                        await event.reply(f"✅ Age Excel yuklandi! Jami: {len(items)} ta mahsulot.")
                    return
                if fname.endswith(".xls"):
                    raw = await event.download_media(bytes)
                    if raw:
                        res = ingest_r23_bytes(raw, filename=event.file.name, persist=True)
                        rep = res["report"]
                        diff = res["diff"]
                        c = res["counts"]
                        if res["ok"]:
                            await event.reply(
                                f"✅ R23 prays-list avtomatik yangilandi ({event.file.name})!\n"
                                f"📅 Sana: {rep['detected_date']}\n"
                                f"➕ Qo'shildi: {diff['added']} ta | 🔄 Yangilandi: {diff['updated']} ta | ➖ O'chirildi: {diff['removed']} ta\n"
                                f"📦 Jami R23: {rep['loaded_count']} ta (Mavjud: {rep['in_stock_count']} ta)\n"
                                f"⚠️ Narxsiz o'tkazib yuborildi: {rep['skipped_no_price']} ta\n"
                                f"📊 Umumiy baza: {c['total']} ta mahsulot"
                            )
                        else:
                            errs = rep.get("errors") or []
                            err_msg = errs[0].get("reason", "Noma'lum xato") if errs else "Fayldan mahsulot topilmadi"
                            await event.reply(f"❌ R23 XLS faylini o'qishda xato: {err_msg}")
                    return

            text = (event.raw_text or "").strip()
            if not text.startswith("."):
                return
            low = text.lower()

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
                    "Istalgan bepul kalit (GROQ_API_KEY, GEMINI_API_KEY, OPENROUTER_API_KEY) Railway'ga qo'shilsa avtomatik ulanadi."
                )
                return
            if low == ".bot status":
                c = store.counts()
                prof = store.get_profit_summary()
                await event.reply(
                    f"🤖 Holat: {'YOQILGAN ✅' if store.auto_reply_enabled else 'OCHIRILGAN ⏸️'}\n"
                    f"🔐 Admin hisobot: {'YOQILGAN ✅' if store.admin_notify_enabled else 'OCHIRILGAN ⏸️'}\n"
                    f"🧠 AI Router: {', '.join(ai_router.active_providers())}\n"
                    f"📊 Jami baza: {c['total']} ta mahsulot\n"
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

    # --- Incoming Personal DM Auto-Reply ---
    @client.on(events.NewMessage(incoming=True))
    async def on_incoming(event: events.NewMessage.Event) -> None:
        if not store.auto_reply_enabled:
            return
        if not event.is_private:
            return

        text = (event.raw_text or "").strip()
        if len(text) < 2:
            return

        # Strict security guard (Requirement #13): NEVER accept or reply to admin dot-commands from strangers!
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
        # Customer receives ONLY the customer-safe selling price reply!
        await event.reply(str(res["reply"]))
        logger.info("Auto-replied to chat %s (%d matches)", chat_id, res["matches_count"])

        # Admin silently receives Cost / Sell / Profit / Supplier / Stock report in Saved Messages
        if store.admin_notify_enabled and res.get("admin_reply"):
            try:
                cust_name = f"{getattr(sender, 'first_name', '') or ''} {getattr(sender, 'last_name', '') or ''}".strip() or str(chat_id)
                header = f"👤 Mijoz: {cust_name} (ID: {chat_id})\n💬 So'rov: {text[:160]}\n\n"
                await client.send_message(me.id, header + str(res["admin_reply"]))
            except Exception as exc:
                logger.warning("Failed sending admin P&L summary to Saved Messages: %s", exc)

    logger.info("Auto-reply listener is LIVE! Waiting for incoming personal DMs...")
    try:
        await client.run_until_disconnected()
    finally:
        sync_task.cancel()
        daily_1900_task.cancel()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
