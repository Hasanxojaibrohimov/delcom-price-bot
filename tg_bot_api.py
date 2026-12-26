"""
AIDelcom V5 — Interactive Telegram Bot API Runner (Inline Buttons & Permanent File ID Cache).

Runs automatically alongside the Telethon userbot whenever TG_BOT_TOKEN is configured
(via Railway env var OR saved inside Admin Panel Settings).

Features:
  - Zero-token single product cards with real InlineKeyboard buttons:
      * 🛒 Buyurtma berish
      * 📋 To'liq parametrlar
      * 🔄 Analoglari
      * 📤 Ulashish
  - Disambiguation inline buttons when multiple similar models match.
  - Permanent Bot API file_id caching (zero re-upload bandwidth, zero card re-rendering, 0 AI tokens).
  - On-demand live UZS priced card generation via Python Pillow.
  - Media album delivery when customer requests photos of a PC kit.
  - Real order creation saved into MiniAppStorage + instant Admin Telegram notification.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from typing import Any, Callable, Dict, List, Optional

import aiohttp

from card_renderer import stamp_price_on_existing_card
from catalog import CatalogStore, format_int
from miniapp_db import MiniAppStorage
from product_cards_db import ProductCardsDB
from zero_token_search import (
    ZeroTokenSearchEngine,
    format_analogs_message,
    format_full_specs_message,
    format_product_caption,
    format_share_message,
)

logger = logging.getLogger("delcom-bot-api")

# Telegram Bot API updates: business_message is required for Telegram Business voice/text messages.
ALLOWED_UPDATES = ["message", "callback_query", "business_message", "business_connection"]
MAX_VOICE_BYTES = 10 * 1024 * 1024


def build_product_inline_keyboard(product_id: str, display_name: str) -> Dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "🛒 Buyurtma berish", "callback_data": f"order:{product_id}"},
                {"text": "📋 To‘liq parametrlar", "callback_data": f"specs:{product_id}"},
            ],
            [
                {"text": "🔄 Analoglari", "callback_data": f"analog:{product_id}"},
                {"text": "📤 Ulashish", "callback_data": f"share:{product_id}"},
            ],
        ]
    }


def build_disambiguation_keyboard(candidates: List[Dict[str, Any]]) -> Dict[str, Any]:
    rows = []
    for idx, c in enumerate(candidates[:6], 1):
        label = f"{idx}. {c['display_name'][:38]} — {format_int(c['price_uzs'])} so'm"
        rows.append([{"text": label, "callback_data": f"pick:{c['product_id']}"}])
    return {"inline_keyboard": rows}


class TelegramBotAPIRunner:
    def __init__(
        self,
        store: CatalogStore,
        storage: MiniAppStorage,
        cards_db: ProductCardsDB,
        search_engine: ZeroTokenSearchEngine,
        notify_admin_cb: Optional[Callable[[str], Any]] = None,
        public_base_url: str = "",
        voice_engine: Any = None,
        smart_query_cb: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.store = store
        self.storage = storage
        self.cards_db = cards_db
        self.search_engine = search_engine
        self.notify_admin_cb = notify_admin_cb
        self.public_base_url = public_base_url.rstrip("/")
        self.voice_engine = voice_engine
        self.smart_query_cb = smart_query_cb
        self._attach_bot_runtime_defaults()
        self._task: Optional[asyncio.Task] = None
        self._offset: int = 0
        self._awaiting_phone: Dict[int, str] = {}  # chat_id -> product_id
        self.active = False
        self.bot_username = ""

    def _attach_bot_runtime_defaults(self) -> None:
        """Reuse the live V6 voice engine and process_smart_query when bot.py starts this runner."""
        if self.voice_engine is not None and self.smart_query_cb is not None:
            return
        for mod_name in ("bot", "__main__"):
            mod = sys.modules.get(mod_name)
            if mod is None or not hasattr(mod, "process_smart_query"):
                continue
            engine = getattr(getattr(mod, "v6_engine", None), "voice", None)
            if engine is None:
                continue
            if self.voice_engine is None:
                self.voice_engine = engine
            if self.smart_query_cb is None:
                self.smart_query_cb = getattr(mod, "process_smart_query", None)
            return

    def _get_token(self) -> str:
        env_tok = (os.environ.get("TG_BOT_TOKEN") or os.environ.get("BOT_TOKEN") or "").strip()
        if env_tok:
            return env_tok
        try:
            s = self.storage.get_settings()
            return str(s.get("tg_bot_token") or "").strip()
        except Exception:
            return ""

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._poll_loop())

    def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()

    async def _api_call(
        self,
        session: aiohttp.ClientSession,
        token: str,
        method: str,
        payload: Optional[Dict[str, Any]] = None,
        form: Optional[aiohttp.FormData] = None,
    ) -> Optional[Dict[str, Any]]:
        url = f"https://api.telegram.org/bot{token}/{method}"
        try:
            if form is not None:
                async with session.post(url, data=form, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                    return await resp.json()
            async with session.post(url, json=payload or {}, timeout=aiohttp.ClientTimeout(total=35)) as resp:
                return await resp.json()
        except Exception as exc:
            logger.debug("Bot API %s error: %s", method, exc)
            return None

    async def _send_message(
        self,
        session: aiohttp.ClientSession,
        token: str,
        chat_id: int,
        text: str,
        *,
        business_connection_id: Optional[str] = None,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        payload: Dict[str, Any] = {"chat_id": chat_id, "text": text}
        if business_connection_id:
            payload["business_connection_id"] = business_connection_id
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return await self._api_call(session, token, "sendMessage", payload)

    async def _download_voice_audio(
        self,
        session: aiohttp.ClientSession,
        token: str,
        file_id: str,
        preferred_name: str = "voice.ogg",
    ) -> Optional[bytes]:
        """Download a Telegram voice/audio file into memory; no temporary file is created."""
        info = await self._api_call(session, token, "getFile", {"file_id": file_id})
        if not info or not info.get("ok"):
            return None
        file_path = str((info.get("result") or {}).get("file_path") or "")
        if not file_path:
            return None
        url = f"https://api.telegram.org/file/bot{token}/{file_path}"
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                if resp.status != 200:
                    logger.warning("Telegram file download returned HTTP %s", resp.status)
                    return None
                raw = await resp.read()
        except Exception as exc:
            # Do not include the URL in logs: it contains the bot token.
            logger.warning("Telegram file download error: %s", type(exc).__name__)
            return None
        if not raw or len(raw) > MAX_VOICE_BYTES:
            return None
        return raw

    async def _transcribe_voice(
        self,
        session: aiohttp.ClientSession,
        token: str,
        msg: Dict[str, Any],
    ) -> Dict[str, Any]:
        voice_obj = msg.get("voice") or msg.get("audio") or {}
        file_id = str(voice_obj.get("file_id") or "").strip()
        if not file_id:
            return {"ok": False, "error": "Ovozli xabar fayli topilmadi.", "text": "", "backend": "none"}
        if self.voice_engine is None:
            return {
                "ok": False,
                "error": "Ovozli xabarni matnga o'girish moduli sozlanmagan. Iltimos, so'rovingizni matn shaklida yuboring.",
                "text": "",
                "backend": "unavailable",
            }
        audio_bytes = await self._download_voice_audio(session, token, file_id)
        if not audio_bytes:
            return {
                "ok": False,
                "error": "Ovozli xabarni yuklab bo'lmadi. Iltimos, qayta urinib ko'ring.",
                "text": "",
                "backend": "download_failed",
            }
        filename = str(voice_obj.get("file_name") or "voice.ogg").strip() or "voice.ogg"
        try:
            return await self.voice_engine.transcribe_bytes(audio_bytes, filename=filename)
        except Exception as exc:
            logger.warning("Voice transcription error: %s", type(exc).__name__)
            return {
                "ok": False,
                "error": "Ovozli xabarni matnga o'girishda xato yuz berdi. Iltimos, matn shaklida yuboring.",
                "text": "",
                "backend": "error",
            }

    async def send_product_card(
        self,
        session: aiohttp.ClientSession,
        token: str,
        chat_id: int,
        product: Dict[str, Any],
        caption: str,
        include_price_in_image: bool = False,
        business_connection_id: Optional[str] = None,
    ) -> bool:
        pid = product["product_id"]
        kb = build_product_inline_keyboard(pid, product.get("display_name") or "")
        has_card = bool(product.get("is_ready_verified")) and bool(product.get("card_path")) and os.path.exists(product["card_path"])

        if not has_card:
            # Strict rule: NEVER send unverified/wrong image — send clean text-only reply with buttons!
            await self._send_message(
                session, token, chat_id, caption,
                business_connection_id=business_connection_id,
                reply_markup=kb,
            )
            return True

        # On-demand priced card (dynamic Pillow UZS badge)
        if include_price_in_image:
            live_uzs = self.search_engine.get_live_price_uzs(product)
            priced_bytes = await asyncio.to_thread(stamp_price_on_existing_card, product["card_path"], live_uzs)
            form = aiohttp.FormData()
            form.add_field("chat_id", str(chat_id))
            if business_connection_id:
                form.add_field("business_connection_id", business_connection_id)
            form.add_field("caption", caption)
            form.add_field("reply_markup", json.dumps(kb))
            form.add_field("photo", priced_bytes, filename=f"{pid}_priced.jpg", content_type="image/jpeg")
            await self._api_call(session, token, "sendPhoto", form=form)
            return True

        # 1. Try cached Bot API Telegram file_id (0 upload traffic, 0 re-render, 0 AI tokens!)
        cached_fid = (product.get("telegram_file_id") or "").strip()
        if cached_fid:
            cached_payload: Dict[str, Any] = {"chat_id": chat_id, "photo": cached_fid, "caption": caption, "reply_markup": kb}
            if business_connection_id:
                cached_payload["business_connection_id"] = business_connection_id
            res = await self._api_call(session, token, "sendPhoto", cached_payload)
            if res and res.get("ok"):
                self.cards_db.record_file_id_hit(bytes_saved=int(product.get("card_size_bytes") or 75000))
                return True

        # 2. First-time upload -> save returned file_id permanently in SQLite!
        with open(product["card_path"], "rb") as f:
            img_bytes = f.read()
        form = aiohttp.FormData()
        form.add_field("chat_id", str(chat_id))
        if business_connection_id:
            form.add_field("business_connection_id", business_connection_id)
        form.add_field("caption", caption)
        form.add_field("reply_markup", json.dumps(kb))
        form.add_field("photo", img_bytes, filename=f"{pid}.jpg", content_type="image/jpeg")
        res = await self._api_call(session, token, "sendPhoto", form=form)
        if res and res.get("ok"):
            photos = (res.get("result") or {}).get("photo") or []
            if photos:
                new_fid = photos[-1].get("file_id") or ""
                if new_fid:
                    self.cards_db.save_bot_file_id(pid, new_fid)
            return True

        # Fallback text if Telegram rejected photo
        await self._send_message(
            session, token, chat_id, caption,
            business_connection_id=business_connection_id,
            reply_markup=kb,
        )
        return False

    async def _handle_callback(self, session: aiohttp.ClientSession, token: str, cb: Dict[str, Any]) -> None:
        cb_id = cb.get("id")
        data = str(cb.get("data") or "")
        msg = cb.get("message") or {}
        chat_id = int((msg.get("chat") or {}).get("id") or 0)
        user = cb.get("from") or {}
        if not chat_id or ":" not in data:
            return

        business_connection_id = str(cb.get("business_connection_id") or msg.get("business_connection_id") or "").strip() or None
        action, pid = data.split(":", 1)
        prod = self.cards_db.get_by_id(pid)
        await self._api_call(session, token, "answerCallbackQuery", {"callback_query_id": cb_id})
        if not prod:
            await self._send_message(session, token, chat_id, "⚠️ Mahsulot bazadan topilmadi.", business_connection_id=business_connection_id)
            return

        live_uzs = self.search_engine.get_live_price_uzs(prod)
        if action == "pick":
            caption = format_product_caption(prod, live_price_uzs=live_uzs)
            self.search_engine.last_product[f"bot:{chat_id}"] = pid
            await self.send_product_card(session, token, chat_id, prod, caption, business_connection_id=business_connection_id)
        elif action == "specs":
            await self._send_message(
                session, token, chat_id, format_full_specs_message(prod, live_uzs),
                business_connection_id=business_connection_id,
            )
        elif action == "analog":
            analogs = self.cards_db.get_analogs(pid, limit=5)
            kb = build_disambiguation_keyboard(analogs) if analogs else None
            await self._send_message(
                session, token, chat_id, format_analogs_message(prod, analogs),
                business_connection_id=business_connection_id,
                reply_markup=kb,
            )
        elif action == "share":
            await self._send_message(
                session, token, chat_id, format_share_message(prod, live_uzs, self.public_base_url),
                business_connection_id=business_connection_id,
            )
        elif action == "order":
            self._awaiting_phone[chat_id] = pid
            await self._send_message(
                session, token, chat_id,
                (
                    f"🛒 Buyurtma: {prod['display_name']}\n"
                    f"💰 Narxi: {format_int(live_uzs)} so'm\n\n"
                    "Buyurtmani rasmiylashtirish uchun telefon raqamingizni yuboring (masalan: +998 90 123 45 67):"
                ),
                business_connection_id=business_connection_id,
            )

    async def _handle_message(self, session: aiohttp.ClientSession, token: str, msg: Dict[str, Any]) -> None:
        chat = msg.get("chat") or {}
        if chat.get("type") != "private":
            return
        chat_id = int(chat.get("id") or 0)
        user = msg.get("from") or {}
        if not chat_id:
            return
        if user.get("is_bot"):
            return
        business_connection_id = str(msg.get("business_connection_id") or "").strip() or None

        # Respect the auto-reply switch: disabled personal/business chats are never processed (voice too).
        if not getattr(self.store, "auto_reply_enabled", True):
            logger.debug("Skipping Bot API message chat=%s (auto_reply disabled)", chat_id)
            return

        text = str(msg.get("text") or "").strip()
        is_voice = bool(msg.get("voice") or (msg.get("audio") and not text))
        if is_voice and not text:
            tr = await self._transcribe_voice(session, token, msg)
            if not tr.get("ok"):
                await self._send_message(
                    session,
                    token,
                    chat_id,
                    str(tr.get("error") or "Ovozli xabarni matnga o'girib bo'lmadi."),
                    business_connection_id=business_connection_id,
                )
                return
            text = str(tr.get("text") or "").strip()
            if not text:
                await self._send_message(
                    session,
                    token,
                    chat_id,
                    "Ovozli xabardan matn aniqlanmadi. Iltimos, aniqroq qayta yuboring.",
                    business_connection_id=business_connection_id,
                )
                return
            logger.info(
                "Bot API voice transcribed chat=%s via %s (chars=%d, business=%s)",
                chat_id,
                tr.get("backend"),
                len(text),
                bool(business_connection_id),
            )

        if not text:
            return

        if text.startswith("/start"):
            await self._send_message(
                session,
                token,
                chat_id,
                (
                    "Assalomu alaykum! DELCOM aqlli qidiruv botiga xush kelibsiz.\n\n"
                    "Istalgan mahsulot modelini yozing (masalan: TP-Link Archer AX73 yoki RTX 5060) "
                    "— sizga tasdiqlangan rasmli kartochka, parametrlar va so'mdagi amaldagi narxni yuboraman.\n\nDELCOM"
                ),
                business_connection_id=business_connection_id,
            )
            return

        # Complete pending order when user sends phone number
        if chat_id in self._awaiting_phone:
            digits = "".join(ch for ch in text if ch.isdigit())
            if len(digits) >= 9:
                pid = self._awaiting_phone.pop(chat_id)
                prod = self.cards_db.get_by_id(pid)
                if prod:
                    live_uzs = self.search_engine.get_live_price_uzs(prod)
                    order = self.storage.create_order(
                        {
                            "customer_name": f"{user.get('first_name', '')} {user.get('last_name', '')}".strip() or "Telegram Mijoz",
                            "tg_user_id": str(user.get("id") or chat_id),
                            "tg_username": str(user.get("username") or ""),
                            "phone": text[:40],
                            "items": [
                                {
                                    "id": prod["product_id"],
                                    "name": prod["display_name"],
                                    "category": prod["category"],
                                    "qty": 1,
                                    "price_uzs": live_uzs,
                                    "price_usd": float(prod.get("price_usd") or 0),
                                }
                            ],
                            "total_uzs": live_uzs,
                            "total_usd": float(prod.get("price_usd") or 0),
                            "usd_rate": self.store.usd_rate,
                            "markup_percent": self.store.markup_percent,
                            "include_assembly": False,
                        }
                    )
                    await self._send_message(
                        session,
                        token,
                        chat_id,
                        (
                            f"✅ Buyurtmangiz qabul qilindi! (#{order['order_no']})\n\n"
                            f"• Mahsulot: {prod['display_name']}\n"
                            f"• Narxi: {format_int(live_uzs)} so'm\n"
                            f"• Telefon: {text[:40]}\n\n"
                            "Menejerimiz tez orada bog'lanadi.\n\nDELCOM"
                        ),
                        business_connection_id=business_connection_id,
                    )
                    if self.notify_admin_cb:
                        await self.notify_admin_cb(
                            f"🛒 YANGI BUYURTMA #{order['order_no']} (Bot API)\n"
                            f"👤 {order['customer_name']} (@{order['tg_username']})\n"
                            f"📞 {order['phone']}\n"
                            f"📦 {prod['display_name']} — {format_int(live_uzs)} so'm"
                        )
                    return
            else:
                self._awaiting_phone.pop(chat_id, None)

        sid = f"bot:{chat_id}"
        zt = self.search_engine.process_message(text, session_id=sid, include_admin=False, is_bot_api=True)

        if zt.mode in ("single_card", "priced_card") and zt.product:
            await self.send_product_card(
                session,
                token,
                chat_id,
                zt.product,
                zt.caption,
                include_price_in_image=zt.include_price_in_image,
                business_connection_id=business_connection_id,
            )
            return

        if zt.mode == "disambiguate" and zt.candidates:
            await self._send_message(
                session,
                token,
                chat_id,
                zt.text_reply,
                business_connection_id=business_connection_id,
                reply_markup=build_disambiguation_keyboard(zt.candidates),
            )
            return

        if zt.mode == "kit_album" and zt.album_products:
            # Send media group using cached file_ids where available
            media = []
            form = aiohttp.FormData()
            form.add_field("chat_id", str(chat_id))
            if business_connection_id:
                form.add_field("business_connection_id", business_connection_id)
            for idx, p in enumerate(zt.album_products[:10]):
                fid = (p.get("telegram_file_id") or "").strip()
                item_meta: Dict[str, Any] = {"type": "photo"}
                if idx == 0:
                    item_meta["caption"] = zt.caption
                if fid:
                    item_meta["media"] = fid
                else:
                    attach_name = f"photo_{idx}"
                    item_meta["media"] = f"attach://{attach_name}"
                    with open(p["card_path"], "rb") as f:
                        form.add_field(attach_name, f.read(), filename=f"{p['product_id']}.jpg", content_type="image/jpeg")
                media.append(item_meta)
            form.add_field("media", json.dumps(media))
            await self._api_call(session, token, "sendMediaGroup", form=form)
            return

        if zt.mode == "action_reply" and zt.text_reply:
            await self._send_message(
                session, token, chat_id, zt.text_reply,
                business_connection_id=business_connection_id,
            )
            return

        if zt.mode == "delegate_legacy":
            res: Optional[Dict[str, Any]] = None
            if self.smart_query_cb is not None:
                try:
                    res = await self.smart_query_cb(
                        text,
                        session_id=sid,
                        user_id=sid,
                        include_admin=False,
                        record_profit=False,
                        reply_on_no_match=True,
                    )
                except Exception as exc:
                    logger.warning("Smart query callback failed, using catalog fallback: %s", type(exc).__name__)
            if res is None:
                res = self.store.handle_query(
                    text,
                    include_admin=False,
                    session_id=sid,
                    record_profit=True,
                    reply_on_no_match=True,
                )
            if res.get("should_reply") and res.get("reply"):
                await self._send_message(
                    session, token, chat_id, str(res["reply"])[:4096],
                    business_connection_id=business_connection_id,
                )

    async def _poll_loop(self) -> None:
        async with aiohttp.ClientSession() as session:
            while True:
                token = self._get_token()
                if not token:
                    self.active = False
                    await asyncio.sleep(30)
                    continue
                if not self.active:
                    me = await self._api_call(session, token, "getMe")
                    if me and me.get("ok"):
                        self.active = True
                        self.bot_username = (me.get("result") or {}).get("username") or ""
                        logger.info("Interactive Telegram Bot API listener LIVE: @%s", self.bot_username)
                    else:
                        await asyncio.sleep(60)
                        continue
                try:
                    updates = await self._api_call(
                        session,
                        token,
                        "getUpdates",
                        {"offset": self._offset, "timeout": 25, "allowed_updates": ALLOWED_UPDATES},
                    )
                    if updates and updates.get("ok"):
                        for upd in updates.get("result") or []:
                            self._offset = max(self._offset, int(upd.get("update_id", 0)) + 1)
                            if "callback_query" in upd:
                                await self._handle_callback(session, token, upd["callback_query"])
                            elif "message" in upd:
                                await self._handle_message(session, token, upd["message"])
                            elif "business_message" in upd:
                                await self._handle_message(session, token, upd["business_message"])
                    else:
                        await asyncio.sleep(5)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("Bot API poll error: %s", exc)
                    await asyncio.sleep(5)
