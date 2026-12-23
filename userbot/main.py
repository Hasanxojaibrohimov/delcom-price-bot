"""
Delcom Price Agent — Personal Telegram Account Auto-Reply Userbot (Telethon)

Shaxsiy Telegram akkauntingizga (lichkangizga) kompyuter jihozlari narxini so'rab
yozgan mijozlarga Google Apps Script (Delcom Price Agent) bazasi orqali avtomatik
javob beradi.

Xususiyatlari:
- Faqat shaxsiy (private) xabarlarga javob beradi (guruh/kanal/botlarga tegmaydi)
- Oddiy suhbat ("Salom", "Rahmat", "Ok") bo'lsa jim turadi
- Agar siz o'zingiz shu mijozga yaqinda qo'lda yozgan bo'lsangiz (cooldown), aralashmaydi
- Manba nomlarini (Delcom / Age / FortPro) HECH QACHON ko'rsatmaydi
- Saved Messages ("Избранное") orqali boshqarish:
    .bot on          — avto-javobni yoqish
    .bot off         — avto-javobni o'chirish
    .bot status      — joriy holatni ko'rish
    .test rtx 5060   — mijozga qanday javob ketishini sinab ko'rish
    .sync            — Delcom, Age va FortPro bazalarini darhol yangilash
"""

import asyncio
import logging
import os
import random
import time
from typing import Dict, Optional

import aiohttp
from dotenv import load_dotenv
from telethon import TelegramClient, events

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("delcom-userbot")

API_ID = int(os.environ.get("TELEGRAM_API_ID", "0"))
API_HASH = os.environ.get("TELEGRAM_API_HASH", "")
SESSION_NAME = os.environ.get("TELEGRAM_SESSION_NAME", "delcom_userbot")
APPS_SCRIPT_URL = os.environ.get("APPS_SCRIPT_URL", "").strip()
APPS_SCRIPT_API_KEY = os.environ.get("APPS_SCRIPT_API_KEY", "").strip()

# Safety / anti-spam defaults
OWNER_SILENCE_SECONDS = int(os.environ.get("OWNER_SILENCE_SECONDS", "600"))  # 10 min pause after manual reply
CHAT_COOLDOWN_SECONDS = int(os.environ.get("CHAT_COOLDOWN_SECONDS", "5"))    # Min gap between auto-replies
MIN_TYPING_DELAY = float(os.environ.get("MIN_TYPING_DELAY", "1.2"))
MAX_TYPING_DELAY = float(os.environ.get("MAX_TYPING_DELAY", "2.8"))

# Runtime state
auto_reply_enabled = True
last_owner_reply: Dict[int, float] = {}
last_bot_reply: Dict[int, float] = {}
http_session: Optional[aiohttp.ClientSession] = None


async def call_apps_script(payload: dict) -> dict:
    """Call Google Apps Script Web App JSON endpoint."""
    global http_session
    if not APPS_SCRIPT_URL or not APPS_SCRIPT_API_KEY:
        raise RuntimeError("APPS_SCRIPT_URL yoki APPS_SCRIPT_API_KEY .env faylida kiritilmagan!")

    if http_session is None or http_session.closed:
        timeout = aiohttp.ClientTimeout(total=25)
        http_session = aiohttp.ClientSession(timeout=timeout)

    body = dict(payload)
    body["api_key"] = APPS_SCRIPT_API_KEY

    async with http_session.post(
        APPS_SCRIPT_URL,
        json=body,
        allow_redirects=True,
    ) as resp:
        text = await resp.text()
        if resp.status != 200:
            logger.error("Apps Script HTTP %s: %s", resp.status, text[:200])
            return {"ok": False, "should_reply": False}
        try:
            return await resp.json(content_type=None)
        except Exception:
            logger.error("Invalid JSON from Apps Script: %s", text[:200])
            return {"ok": False, "should_reply": False}


async def main() -> None:
    if not API_ID or not API_HASH:
        raise SystemExit(
            "XATO: TELEGRAM_API_ID va TELEGRAM_API_HASH ni .env fayliga yozing "
            "(https://my.telegram.org saytidan olinadi)."
        )
    if not APPS_SCRIPT_URL or not APPS_SCRIPT_API_KEY:
        raise SystemExit(
            "XATO: APPS_SCRIPT_URL va APPS_SCRIPT_API_KEY ni .env fayliga yozing "
            "(Google Sheets -> 🤖 Delcom Narx Bot -> 🔑 API kalitini ko'rish)."
        )

    client = TelegramClient(SESSION_NAME, API_ID, API_HASH)
    await client.start()
    me = await client.get_me()
    logger.info("Userbot ishga tushdi: %s (id=%s)", me.first_name, me.id)

    # Track manual outgoing replies so the bot backs off when the owner chats directly
    @client.on(events.NewMessage(outgoing=True))
    async def on_outgoing(event: events.NewMessage.Event) -> None:
        global auto_reply_enabled
        if not event.is_private:
            return

        text = (event.raw_text or "").strip()

        # Self-commands in Saved Messages
        if event.chat_id == me.id and text.startswith("."):
            cmd = text.lower()
            if cmd == ".bot on":
                auto_reply_enabled = True
                await call_apps_script({"action": "toggle", "enabled": True})
                await event.reply("✅ Avto-javob YOQILDI.")
                return
            if cmd == ".bot off":
                auto_reply_enabled = False
                await call_apps_script({"action": "toggle", "enabled": False})
                await event.reply("⏸️ Avto-javob O'CHIRILDI.")
                return
            if cmd == ".bot status":
                await event.reply(
                    f"🤖 Holat: {'YOQILGAN ✅' if auto_reply_enabled else 'OCHIRILGAN ⏸️'}\n"
                    f"Faol suhbatlar (qo'lda javob berilgan): {len(last_owner_reply)}"
                )
                return
            if cmd == ".sync":
                await event.reply("🔄 Bazalar yangilanmoqda (Delcom + Age + FortPro)...")
                res = await call_apps_script({"action": "sync"})
                if res.get("ok"):
                    await event.reply(f"✅ Baza yangilandi! Jami mahsulotlar: {res.get('total', 0)}")
                else:
                    await event.reply(f"❌ Xatolik: {res.get('error', 'nomaʼlum')}")
                return
            if cmd.startswith(".test "):
                q = text[6:].strip()
                res = await call_apps_script({"action": "search", "text": q})
                if res.get("should_reply") and res.get("reply"):
                    await event.reply(f"🧪 Mijozga ketadigan javob:\n\n{res['reply']}")
                else:
                    await event.reply(f"🧪 Javob yuborilmaydi (sabab: {res.get('reason', 'topilmadi')}).")
                return
            return

        # Record manual message to a customer (skip if sent by our own auto-reply within 2s)
        now = time.time()
        if now - last_bot_reply.get(event.chat_id, 0) > 2.5:
            last_owner_reply[event.chat_id] = now

    # Auto-reply to incoming personal DMs
    @client.on(events.NewMessage(incoming=True))
    async def on_incoming(event: events.NewMessage.Event) -> None:
        if not auto_reply_enabled:
            return
        if not event.is_private:
            return

        text = (event.raw_text or "").strip()
        if not text or len(text) < 2:
            return

        sender = await event.get_sender()
        if not sender or getattr(sender, "bot", False) or getattr(sender, "is_self", False):
            return

        chat_id = event.chat_id
        now = time.time()

        # Respect manual conversation takeover
        if now - last_owner_reply.get(chat_id, 0) < OWNER_SILENCE_SECONDS:
            logger.info("Skipping chat %s: owner replied manually recently.", chat_id)
            return

        # Respect per-chat cooldown
        if now - last_bot_reply.get(chat_id, 0) < CHAT_COOLDOWN_SECONDS:
            return

        try:
            res = await call_apps_script({"action": "search", "text": text})
        except Exception as exc:
            logger.exception("Apps Script query error: %s", exc)
            return

        if not res.get("should_reply") or not res.get("reply"):
            logger.debug("No reply for chat %s (reason=%s)", chat_id, res.get("reason"))
            return

        # Natural typing simulation before sending reply
        async with client.action(chat_id, "typing"):
            await asyncio.sleep(random.uniform(MIN_TYPING_DELAY, MAX_TYPING_DELAY))

        last_bot_reply[chat_id] = time.time()
        await event.reply(res["reply"])
        logger.info("Replied to chat %s (%s matches)", chat_id, res.get("matches_count", 0))

    try:
        await client.run_until_disconnected()
    finally:
        if http_session and not http_session.closed:
            await http_session.close()


if __name__ == "__main__":
    asyncio.run(main())
