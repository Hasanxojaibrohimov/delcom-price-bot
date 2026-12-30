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
from collections import deque
import json
import logging
import os
import random
import re
import time
from typing import Deque, Dict, Optional, Set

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
STATE_PATH = os.environ.get("USERBOT_STATE_PATH", "userbot_state.json").strip()

# Safety / anti-spam defaults
OWNER_SILENCE_SECONDS = int(os.environ.get("OWNER_SILENCE_SECONDS", "600"))  # 10 min pause after manual reply
CHAT_COOLDOWN_SECONDS = int(os.environ.get("CHAT_COOLDOWN_SECONDS", "5"))    # Min gap between auto-replies
MIN_TYPING_DELAY = float(os.environ.get("MIN_TYPING_DELAY", "1.2"))
MAX_TYPING_DELAY = float(os.environ.get("MAX_TYPING_DELAY", "2.8"))
APPS_SCRIPT_MAX_RETRIES = max(1, min(int(os.environ.get("APPS_SCRIPT_MAX_RETRIES", "3")), 5))


class UserbotStateStore:
    """Atomic JSON persistence for userbot global toggle, per-chat pauses, and silence cooldowns."""

    def __init__(self, path: str = STATE_PATH, owner_silence_seconds: int = OWNER_SILENCE_SECONDS) -> None:
        self.path = path
        self.owner_silence_seconds = owner_silence_seconds
        self.auto_reply_enabled: bool = True
        self.disabled_chats: Set[int] = set()
        self.last_owner_reply: Dict[int, float] = {}
        self.last_bot_reply: Dict[int, float] = {}
        self._sent_msg_ids: Deque[int] = deque(maxlen=250)
        self._sent_msg_set: Set[int] = set()
        self.load()

    def load(self) -> None:
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return
            if "auto_reply_enabled" in data:
                self.auto_reply_enabled = bool(data["auto_reply_enabled"])
            if isinstance(data.get("disabled_chats"), list):
                self.disabled_chats = {int(c) for c in data["disabled_chats"] if str(c).lstrip("-").isdigit()}
            if isinstance(data.get("last_owner_reply"), dict):
                now = time.time()
                for cid_str, ts in data["last_owner_reply"].items():
                    try:
                        cid = int(cid_str)
                        ts_f = float(ts)
                        if now - ts_f < self.owner_silence_seconds:
                            self.last_owner_reply[cid] = ts_f
                    except (TypeError, ValueError):
                        continue
        except Exception as exc:
            logger.warning("Failed to load userbot state from %s: %s", self.path, exc)

    def save(self) -> None:
        if not self.path:
            return
        self.prune_expired()
        state_dir = os.path.dirname(self.path) or "."
        os.makedirs(state_dir, exist_ok=True)
        payload = {
            "auto_reply_enabled": self.auto_reply_enabled,
            "disabled_chats": sorted(self.disabled_chats),
            "last_owner_reply": {str(k): v for k, v in self.last_owner_reply.items()},
        }
        tmp_path = f"{self.path}.{os.getpid()}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, self.path)

    def prune_expired(self, now: Optional[float] = None) -> None:
        cur = time.time() if now is None else now
        owner_cutoff = cur - max(self.owner_silence_seconds, 60)
        self.last_owner_reply = {cid: ts for cid, ts in self.last_owner_reply.items() if ts >= owner_cutoff}
        bot_cutoff = cur - max(CHAT_COOLDOWN_SECONDS * 20, 600)
        self.last_bot_reply = {cid: ts for cid, ts in self.last_bot_reply.items() if ts >= bot_cutoff}

    def set_auto_reply(self, enabled: bool) -> None:
        self.auto_reply_enabled = bool(enabled)
        self.save()

    def disable_chat(self, chat_id: int) -> None:
        self.disabled_chats.add(int(chat_id))
        self.save()

    def enable_chat(self, chat_id: int) -> None:
        self.disabled_chats.discard(int(chat_id))
        self.last_owner_reply.pop(int(chat_id), None)
        self.save()

    def is_chat_disabled(self, chat_id: int) -> bool:
        return int(chat_id) in self.disabled_chats

    def remember_bot_message(self, chat_id: int, msg_id: Optional[int], now: Optional[float] = None) -> None:
        cur = time.time() if now is None else now
        self.last_bot_reply[int(chat_id)] = cur
        if msg_id is not None:
            if len(self._sent_msg_ids) == self._sent_msg_ids.maxlen:
                evicted = self._sent_msg_ids.popleft()
                self._sent_msg_set.discard(evicted)
            self._sent_msg_ids.append(int(msg_id))
            self._sent_msg_set.add(int(msg_id))

    def is_own_bot_message(self, msg_id: Optional[int], chat_id: int, now: Optional[float] = None) -> bool:
        if msg_id is not None and int(msg_id) in self._sent_msg_set:
            return True
        cur = time.time() if now is None else now
        return (cur - self.last_bot_reply.get(int(chat_id), 0.0)) <= 2.5

    def record_owner_reply(self, chat_id: int, now: Optional[float] = None) -> None:
        cur = time.time() if now is None else now
        self.last_owner_reply[int(chat_id)] = cur
        self.save()

    def is_owner_silenced(self, chat_id: int, now: Optional[float] = None) -> bool:
        cur = time.time() if now is None else now
        ts = self.last_owner_reply.get(int(chat_id), 0.0)
        if not ts:
            return False
        if cur - ts >= self.owner_silence_seconds:
            self.last_owner_reply.pop(int(chat_id), None)
            return False
        return True

    def is_in_cooldown(self, chat_id: int, cooldown_seconds: int = CHAT_COOLDOWN_SECONDS, now: Optional[float] = None) -> bool:
        cur = time.time() if now is None else now
        return (cur - self.last_bot_reply.get(int(chat_id), 0.0)) < cooldown_seconds


# Runtime state
state_store = UserbotStateStore(STATE_PATH)
auto_reply_enabled = state_store.auto_reply_enabled
http_session: Optional[aiohttp.ClientSession] = None
_http_lock: Optional[asyncio.Lock] = None


def _get_http_lock() -> asyncio.Lock:
    global _http_lock
    if _http_lock is None:
        _http_lock = asyncio.Lock()
    return _http_lock


async def call_apps_script(
    payload: dict,
    *,
    session: Optional[aiohttp.ClientSession] = None,
    url: Optional[str] = None,
    api_key: Optional[str] = None,
    max_retries: int = APPS_SCRIPT_MAX_RETRIES,
) -> dict:
    """Call Google Apps Script Web App JSON endpoint with bounded retry and safe JSON parsing."""
    global http_session
    target_url = (url if url is not None else APPS_SCRIPT_URL).strip()
    target_key = (api_key if api_key is not None else APPS_SCRIPT_API_KEY).strip()
    if not target_url or not target_key:
        raise RuntimeError("APPS_SCRIPT_URL yoki APPS_SCRIPT_API_KEY .env faylida kiritilmagan!")

    active_session = session
    if active_session is None:
        async with _get_http_lock():
            if http_session is None or http_session.closed:
                timeout = aiohttp.ClientTimeout(total=25)
                http_session = aiohttp.ClientSession(timeout=timeout)
            active_session = http_session

    body = dict(payload)
    body["api_key"] = target_key

    attempts = max(1, int(max_retries))
    for attempt in range(1, attempts + 1):
        try:
            async with active_session.post(
                target_url,
                json=body,
                allow_redirects=True,
            ) as resp:
                text = await resp.text()
                if resp.status >= 500 and attempt < attempts:
                    logger.warning("Apps Script HTTP %s (attempt %d/%d), retrying...", resp.status, attempt, attempts)
                    await asyncio.sleep(0.4 * (2 ** (attempt - 1)))
                    continue
                if resp.status != 200:
                    logger.error("Apps Script HTTP %s: %s", resp.status, text[:200])
                    return {"ok": False, "should_reply": False, "error": f"http_{resp.status}"}
                try:
                    parsed = json.loads(text)
                    return parsed if isinstance(parsed, dict) else {"ok": False, "should_reply": False}
                except ValueError:
                    logger.error("Invalid JSON from Apps Script: %s", text[:200])
                    return {"ok": False, "should_reply": False, "error": "invalid_json"}
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            if attempt < attempts:
                logger.warning("Apps Script network error (attempt %d/%d): %s", attempt, attempts, exc)
                await asyncio.sleep(0.4 * (2 ** (attempt - 1)))
                continue
            logger.error("Apps Script unreachable after %d attempts: %s", attempts, exc)
            return {"ok": False, "should_reply": False, "error": "network_error"}

    return {"ok": False, "should_reply": False}


async def _try_antigravity_fallback(text: str, chat_id: int) -> Optional[dict]:
    """Optional Antigravity SDK fallback for ambiguous customer queries when explicitly enabled."""
    if os.environ.get("ANTIGRAVITY_AGENT_ENABLED", "0").strip() != "1":
        return None
    try:
        from antigravity_agent import AntigravityPriceAgent

        agent = AntigravityPriceAgent.from_env()
        if not agent.is_available():
            return None
        return await agent.answer_query(text, session_id=f"userbot:{chat_id}")
    except Exception as exc:
        logger.debug("Antigravity agent fallback skipped: %s", exc)
        return None


async def main() -> None:
    global auto_reply_enabled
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
    auto_reply_enabled = state_store.auto_reply_enabled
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
                state_store.set_auto_reply(True)
                await call_apps_script({"action": "toggle", "enabled": True})
                await event.reply("✅ Avto-javob YOQILDI.")
                return
            if cmd == ".bot off":
                auto_reply_enabled = False
                state_store.set_auto_reply(False)
                await call_apps_script({"action": "toggle", "enabled": False})
                await event.reply("⏸️ Avto-javob O'CHIRILDI.")
                return
            if cmd == ".bot status":
                state_store.prune_expired()
                await event.reply(
                    f"🤖 Holat: {'YOQILGAN ✅' if state_store.auto_reply_enabled else 'OCHIRILGAN ⏸️'}\n"
                    f"Faol suhbatlar (qo'lda javob berilgan): {len(state_store.last_owner_reply)}\n"
                    f"To'xtatilgan chatlar: {len(state_store.disabled_chats)}"
                )
                return
            if cmd == ".chats":
                paused = sorted(state_store.disabled_chats)
                body = ", ".join(str(c) for c in paused) if paused else "yo'q"
                await event.reply(f"⏸️ To'xtatilgan chatlar: {body}")
                return
            m_chat = re.fullmatch(r"\.chat\s+(off|on)\s+(-?\d+)", cmd)
            if m_chat:
                mode_flag, target_id = m_chat.group(1), int(m_chat.group(2))
                if mode_flag == "off":
                    state_store.disable_chat(target_id)
                    await call_apps_script({"action": "chat_state", "mode": "disable", "chat_id": target_id})
                    await event.reply(f"⏸️ Chat {target_id} uchun avto-javob to'xtatildi.")
                else:
                    state_store.enable_chat(target_id)
                    await call_apps_script({"action": "chat_state", "mode": "enable", "chat_id": target_id})
                    await event.reply(f"✅ Chat {target_id} uchun avto-javob qayta yoqildi.")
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

        # In-chat owner pause/resume commands
        if event.chat_id != me.id and text.lower() in (".chat off", ".chat on"):
            if text.lower() == ".chat off":
                state_store.disable_chat(event.chat_id)
                await call_apps_script({"action": "chat_state", "mode": "disable", "chat_id": event.chat_id})
                await client.send_message("me", f"⏸️ Chat {event.chat_id} uchun avto-javob to'xtatildi.")
            else:
                state_store.enable_chat(event.chat_id)
                await call_apps_script({"action": "chat_state", "mode": "enable", "chat_id": event.chat_id})
                await client.send_message("me", f"✅ Chat {event.chat_id} uchun avto-javob qayta yoqildi.")
            return

        # Record manual message to a customer (skip if sent by our own auto-reply)
        msg_id = getattr(event, "id", None)
        if not state_store.is_own_bot_message(msg_id, event.chat_id):
            state_store.record_owner_reply(event.chat_id)

    # Auto-reply to incoming personal DMs
    @client.on(events.NewMessage(incoming=True))
    async def on_incoming(event: events.NewMessage.Event) -> None:
        if not state_store.auto_reply_enabled:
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
        if state_store.is_chat_disabled(chat_id):
            logger.info("Skipping chat %s: paused in userbot state.", chat_id)
            return

        # Respect manual conversation takeover
        if state_store.is_owner_silenced(chat_id):
            logger.info("Skipping chat %s: owner replied manually recently.", chat_id)
            return

        # Respect per-chat cooldown
        if state_store.is_in_cooldown(chat_id):
            return

        try:
            res = await call_apps_script({"action": "search", "text": text, "chat_id": chat_id})
        except Exception as exc:
            logger.exception("Apps Script query error: %s", exc)
            return

        if not res.get("should_reply") or not res.get("reply"):
            if res.get("reason") in ("no_match", "not_hardware_query"):
                ai_res = await _try_antigravity_fallback(text, chat_id)
                if ai_res and ai_res.get("should_reply") and ai_res.get("reply"):
                    res = ai_res
            if not res.get("should_reply") or not res.get("reply"):
                logger.debug("No reply for chat %s (reason=%s)", chat_id, res.get("reason"))
                return

        # Natural typing simulation before sending reply
        async with client.action(chat_id, "typing"):
            await asyncio.sleep(random.uniform(MIN_TYPING_DELAY, MAX_TYPING_DELAY))

        sent_msg = await event.reply(res["reply"])
        state_store.remember_bot_message(chat_id, getattr(sent_msg, "id", None))
        logger.info("Replied to chat %s (%s matches)", chat_id, res.get("matches_count", 0))

    try:
        await client.run_until_disconnected()
    finally:
        if http_session and not http_session.closed:
            await http_session.close()


if __name__ == "__main__":
    asyncio.run(main())
