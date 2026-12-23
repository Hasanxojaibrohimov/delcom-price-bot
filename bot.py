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
from telethon import TelegramClient, events
from telethon.sessions import StringSession

from ai_router import FreeAIRouter
from catalog import (
    CatalogStore,
    Product,
    normalize_key,
    parse_age_xlsx,
    parse_fortpro_csv,
    parse_telegram_price_post,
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


# ============================================================================
# HTTP HEALTH & REMOTE SYNC API (for Railway + Daily FortPro Gmail Sync)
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


def build_web_app(client: Optional[TelegramClient] = None) -> web.Application:
    app = web.Application(client_max_size=15 * 1024 * 1024)

    async def health(_request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "service": "delcom-price-bot",
                "telegram_connected": tg_connected,
                "auto_reply_enabled": store.auto_reply_enabled,
                "admin_notify_enabled": store.admin_notify_enabled,
                "markup_percent": store.markup_percent,
                "usd_rate": store.usd_rate,
                "currency_display": store.currency_display,
                "ai_router_providers": ai_router.active_providers(),
                "counts": store.counts(),
                "last_sync": store.last_sync,
            }
        )

    async def api_search(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await request.json()
        text = str(body.get("text", ""))
        include_admin = bool(body.get("admin", False))
        routed = await ai_router.route_async(text, store.usd_rate)
        res = store.handle_query(text, include_admin=include_admin, routed_intent=routed)
        return web.json_response({"ok": True, **res})

    async def api_settings(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await request.json()
        if "markup_percent" in body:
            store.markup_percent = float(body["markup_percent"])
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
                "markup_percent": store.markup_percent,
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
        return web.json_response({"ok": True, "fortpro_count": count, "counts": store.counts()})

    async def api_sync(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        if client is None:
            return web.json_response({"ok": False, "error": "Telegram client unavailable"}, status=503)
        counts = await sync_all(client)
        return web.json_response({"ok": True, "counts": counts})

    app.router.add_get("/health", health)
    app.router.add_post("/api/search", api_search)
    app.router.add_post("/api/settings", api_settings)
    app.router.add_post("/api/fortpro", api_upload_fortpro)
    app.router.add_post("/api/sync", api_sync)

    miniapp_ctx = MiniAppContext(
        store=store,
        storage=miniapp_storage,
        tg_client=client,
        sync_callback=(lambda: sync_all(client)) if client is not None else None,
        bot_api_key=BOT_API_KEY,
    )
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
    load_fortpro_from_disk()
    load_age_fallback_from_disk()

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

    # Initial live sync from @delcomuz & @agecomputer
    await sync_all(client)

    # Start background hourly sync
    sync_task = asyncio.create_task(periodic_sync_loop(client))

    # --- Saved Messages Admin Commands & Manual Takeover Tracker ---
    @client.on(events.NewMessage(outgoing=True))
    async def on_outgoing(event: events.NewMessage.Event) -> None:
        if not event.is_private:
            return

        # Saved Messages admin controls + direct CSV/XLSX upload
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
                        await event.reply(f"✅ Age Excel yuklandi! Jami: {len(items)} ta mahsulot.")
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
                await event.reply(
                    f"🤖 Holat: {'YOQILGAN ✅' if store.auto_reply_enabled else 'OCHIRILGAN ⏸️'}\n"
                    f"🔐 Admin hisobot: {'YOQILGAN ✅' if store.admin_notify_enabled else 'OCHIRILGAN ⏸️'}\n"
                    f"🧠 AI Router: {', '.join(ai_router.active_providers())}\n"
                    f"📊 Jami baza: {c['total']} ta mahsulot\n"
                    f"   • Delcom: {c['delcom']}\n"
                    f"   • Age Excel: {c['age_xlsx']}\n"
                    f"   • Age Kanal: {c['age_tg']}\n"
                    f"   • FortPro: {c['fortpro']}\n"
                    f"💰 Ustama: {store.markup_percent:g}%\n"
                    f"💵 USD kursi: {int(store.usd_rate)} so'm\n"
                    f"💱 Valyuta: {store.currency_display}"
                )
                return
            if low == ".sync":
                await event.reply("🔄 Bazalar yangilanmoqda (@delcomuz, @agecomputer, FortPro)...")
                c = await sync_all(client)
                await event.reply(
                    f"✅ Yangilandi! Jami: {c['total']} ta mahsulot\n"
                    f"Delcom: {c['delcom']} | Age Excel: {c['age_xlsx']} | Age Kanal: {c['age_tg']} | FortPro: {c['fortpro']}"
                )
                return
            if low.startswith(".ustama "):
                try:
                    val = float(text.split(None, 1)[1].replace("%", "").replace(",", "."))
                    if 0 <= val <= 300:
                        store.markup_percent = val
                        store.save_state()
                        await event.reply(f"✅ Yangi ustama saqlandi: {val:g}%")
                        return
                except Exception:
                    pass
                await event.reply("⚠️ Format: `.ustama 12`")
                return
            if low.startswith(".kurs "):
                try:
                    val = float(text.split(None, 1)[1].replace(" ", "").replace(",", "."))
                    if val > 1000:
                        store.usd_rate = val
                        store.save_state()
                        await event.reply(f"✅ Yangi USD kursi saqlandi: {int(val)} so'm")
                        return
                except Exception:
                    pass
                await event.reply("⚠️ Format: `.kurs 12250`")
                return
            if low.startswith(".valyuta "):
                mode = text.split(None, 1)[1].strip()
                if mode.lower() in ("usd", "uzs", "ikkalasi"):
                    store.currency_display = mode.capitalize() if mode.lower() == "ikkalasi" else mode.upper()
                    store.save_state()
                    await event.reply(f"✅ Valyuta ko'rsatish: {store.currency_display}")
                else:
                    await event.reply("⚠️ Variantlar: `.valyuta usd`, `.valyuta uzs`, `.valyuta ikkalasi`")
                return
            if low.startswith(".build ") or low.startswith(".build\n"):
                q = text[6:].strip()
                if not re.search(r"(kompyuter|sborka|yig|pc|пк|комп)", q, re.I):
                    q = f"{q} kompyuter yig'ib ber"
                routed = await ai_router.route_async(q, store.usd_rate)
                res = store.handle_query(q, include_admin=True, routed_intent=routed)
                if res["should_reply"] and res["reply"]:
                    await event.reply(f"👤 Mijozga ko'rinadigan javob:\n\n{res['reply']}")
                    if res.get("admin_reply"):
                        await client.send_message(me.id, str(res["admin_reply"]))
                else:
                    await event.reply(f"⚠️ Konfiguratsiya topilmadi (sabab: {res.get('reason', 'nomaʼlum')}).")
                return
            if low.startswith(".admin ") or low.startswith(".admin\n"):
                q = text[6:].strip()
                routed = await ai_router.route_async(q, store.usd_rate)
                res = store.handle_query(q, include_admin=True, routed_intent=routed)
                if res.get("admin_reply"):
                    await event.reply(str(res["admin_reply"]))
                else:
                    await event.reply(f"⚠️ Topilmadi (sabab: {res.get('reason', 'topilmadi')}).")
                return
            if low.startswith(".test ") or low.startswith(".test\n"):
                q = text[5:].strip()
                routed = await ai_router.route_async(q, store.usd_rate)
                res = store.handle_query(q, include_admin=True, routed_intent=routed)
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

        routed = await ai_router.route_async(text, store.usd_rate)
        res = store.handle_query(text, include_admin=store.admin_notify_enabled, routed_intent=routed)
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
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
