"""
AIDelcom — Interactive Telegram Bot API Runner.

Runs automatically alongside the Telethon userbot whenever TG_BOT_TOKEN is configured
(via Railway env var OR saved inside Admin Panel Settings).

Features:
  - Zero-token single product cards with real InlineKeyboard buttons:
      * 🛒 Buyurtma berish
      * 📋 To'liq parametrlar
      * 🔄 Analoglari
      * 📤 Ulashish
  - Disambiguation inline buttons when multiple similar models match.
  - Cached verified portrait cards with current UZS price and stock.
  - Separate product cards for PC kits.
  - Real order creation saved into MiniAppStorage + instant Admin Telegram notification.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any, Callable, Dict, List, Optional

import aiohttp

from card_renderer import render_live_product_card
from catalog import CatalogStore, _holiday_reply_for_key, format_int, match_holiday_sticker_or_media
from miniapp_db import MiniAppStorage
from product_cards_db import ProductCardsDB
from v6.chat_controls import PersonalChatControls, is_chat_command
from v6.google_vision_search import analyze_image_google_vision, is_google_vision_enabled
from v6.smart_document import (
    analyze_product_image_groq,
    extract_holiday_ocr_text,
    is_photo_vision_override_active,
)
from zero_token_search import (
    ZeroTokenSearchEngine,
    format_analogs_message,
    format_full_specs_message,
    format_product_caption,
    format_share_message,
)

logger = logging.getLogger("delcom-bot-api")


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


def build_start_keyboard(public_base_url: str = "") -> Dict[str, Any]:
    rows: List[List[Dict[str, Any]]] = [
        [{"text": "🖥 Kompyuter yig‘ish", "callback_data": "pcbuild:menu"}],
    ]
    base = str(public_base_url or "").strip().rstrip("/")
    if base.startswith("https://"):
        rows.append([{"text": "⚙️ Interaktiv konfigurator", "web_app": {"url": base}}])
    return {"inline_keyboard": rows}


def build_pc_budget_keyboard() -> Dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "💼 6 mln so‘m (Ofis)", "callback_data": "pcbuild:6:office"},
                {"text": "🎮 8 mln so‘m (O‘yin)", "callback_data": "pcbuild:8:gaming"},
            ],
            [
                {"text": "🎮 10 mln so‘m (O‘yin)", "callback_data": "pcbuild:10:gaming"},
                {"text": "🎮 12 mln so‘m (O‘yin)", "callback_data": "pcbuild:12:gaming"},
            ],
            [
                {"text": "🚀 15 mln so‘m (Pro)", "callback_data": "pcbuild:15:gaming"},
                {"text": "🔥 20 mln so‘m (Render)", "callback_data": "pcbuild:20:render"},
            ],
        ]
    }


ALLOWED_UPDATES = ["message", "business_message", "business_connection", "callback_query"]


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
        chat_controls: Optional[PersonalChatControls] = None,
        failover_watchdog: Any = None,
    ) -> None:
        self.store = store
        self.chat_controls = chat_controls
        self.failover_watchdog = failover_watchdog
        self.storage = storage
        self.cards_db = cards_db
        self.search_engine = search_engine
        self.notify_admin_cb = notify_admin_cb
        self.public_base_url = public_base_url.rstrip("/")
        if voice_engine is None or smart_query_cb is None:
            import sys
            bot_mod = sys.modules.get("bot")
            if bot_mod is not None:
                if voice_engine is None and hasattr(bot_mod, "v6_engine"):
                    voice_engine = getattr(bot_mod.v6_engine, "voice", None)
                if smart_query_cb is None and hasattr(bot_mod, "process_smart_query"):
                    smart_query_cb = getattr(bot_mod, "process_smart_query", None)
        self.voice_engine = voice_engine
        self.smart_query_cb = smart_query_cb
        self._task: Optional[asyncio.Task] = None
        self._offset: int = 0
        self._awaiting_phone: Dict[int, str] = {}  # chat_id -> product_id
        self.business_connections: Dict[str, Dict[str, Any]] = {}
        self.active = False
        self.bot_username = ""

    def _lease_allows_telegram(self) -> bool:
        wd = self.failover_watchdog
        return True if wd is None else bool(wd.can_act())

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
        self.active = False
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
        if not self._lease_allows_telegram():
            logger.debug("Bot API %s blocked (fail-closed lease inactive)", method)
            return None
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

    async def send_owner_alert(
        self,
        owner_chat_id: int,
        text: str,
        *,
        photo_bytes: Optional[bytes] = None,
        filename: str = "photo.jpg",
    ) -> bool:
        """Send a real push-notification alert (with optional photo) to the owner via Bot API if configured."""
        token = self._get_token()
        if not token or not owner_chat_id:
            return False
        try:
            async with aiohttp.ClientSession() as session:
                if photo_bytes:
                    form = aiohttp.FormData()
                    form.add_field("chat_id", str(owner_chat_id))
                    form.add_field("caption", text[:1000])
                    form.add_field("photo", photo_bytes, filename=filename or "photo.jpg", content_type="image/jpeg")
                    res = await self._api_call(session, token, "sendPhoto", form=form)
                    if res and res.get("ok"):
                        return True
                res = await self._api_call(
                    session,
                    token,
                    "sendMessage",
                    {"chat_id": int(owner_chat_id), "text": text[:4000]},
                )
                return bool(res and res.get("ok"))
        except Exception as exc:
            logger.debug("Owner Bot API alert skipped: %s", exc)
            return False

    async def _download_file_bytes(
        self,
        session: aiohttp.ClientSession,
        token: str,
        file_id: str,
        max_bytes: int = 10 * 1024 * 1024,
    ) -> Optional[bytes]:
        info = await self._api_call(session, token, "getFile", {"file_id": file_id})
        if not info or not info.get("ok"):
            return None
        res = info.get("result") or {}
        fsize = int(res.get("file_size") or 0)
        if fsize > max_bytes:
            return None
        fpath = str(res.get("file_path") or "").lstrip("/")
        if not fpath:
            return None
        dl_url = f"https://api.telegram.org/file/bot{token}/{fpath}"
        try:
            async with session.get(dl_url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                if resp.status != 200:
                    return None
                raw = await resp.read()
                if not raw or len(raw) > max_bytes:
                    return None
                return raw
        except Exception as exc:
            logger.warning("Bot API file download error: %s", exc)
            return None

    async def _download_voice_audio(
        self,
        session: aiohttp.ClientSession,
        token: str,
        file_id: str,
        preferred_name: str = "voice.ogg",
    ) -> Optional[bytes]:
        return await self._download_file_bytes(session, token, file_id)

    @staticmethod
    def _extract_voice_file(msg: Dict[str, Any]) -> Optional[tuple[str, str]]:
        """Detect Telegram voice notes (OGG/OPUS), audio messages, or audio documents."""
        voice = msg.get("voice")
        if isinstance(voice, dict) and voice.get("file_id"):
            return str(voice["file_id"]), "voice.ogg"
        audio = msg.get("audio")
        if isinstance(audio, dict) and audio.get("file_id"):
            fname = str(audio.get("file_name") or "audio.ogg")
            return str(audio["file_id"]), fname
        doc = msg.get("document")
        if isinstance(doc, dict) and doc.get("file_id"):
            mime = str(doc.get("mime_type") or "").lower()
            fname = str(doc.get("file_name") or "")
            ext = ("." + fname.rsplit(".", 1)[-1].lower()) if "." in fname else ""
            if mime.startswith("audio/") or ext in (".ogg", ".oga", ".opus", ".mp3", ".wav", ".m4a", ".webm"):
                return str(doc["file_id"]), (fname or "voice.ogg")
        return None

    async def _detect_media_holiday_reply(
        self,
        session: aiohttp.ClientSession,
        token: str,
        msg: Dict[str, Any],
    ) -> Optional[tuple[str, str]]:
        """
        Inspect captionless Telegram stickers, holiday greeting photos (via local OCR),
        and GIF/video greetings (via filename) for Bot API & Telegram Business messages.
        """
        # 1) Read the specific sticker, never infer a holiday from a shared pack or emoji.
        sticker = msg.get("sticker")
        if isinstance(sticker, dict):
            is_static = not bool(sticker.get("is_animated")) and not bool(sticker.get("is_video"))
            file_id = str(sticker.get("file_id") or "") if is_static else ""
            if not file_id:
                thumb = sticker.get("thumbnail") or sticker.get("thumb")
                if isinstance(thumb, dict):
                    file_id = str(thumb.get("file_id") or "")
            ocr_txt = ""
            if file_id:
                raw = await self._download_file_bytes(session, token, file_id, max_bytes=2 * 1024 * 1024)
                if raw:
                    ocr_txt = await asyncio.to_thread(extract_holiday_ocr_text, raw, "sticker.webp", is_sticker=True)
            return match_holiday_sticker_or_media(
                is_sticker=True,
                caption=str(msg.get("caption") or ""),
                ocr_text=ocr_txt,
            )

        # 2) GIF / Animation or Video greeting (by filename)
        for media_key in ("animation", "video"):
            media = msg.get(media_key)
            if isinstance(media, dict):
                fname = str(media.get("file_name") or "")
                if fname:
                    hit = match_holiday_sticker_or_media(filename=fname)
                    if hit is not None:
                        return hit

        # 3) Captionless photo (greeting postcard image -> local OCR first, then Google Cloud Vision if enabled today)
        photos = msg.get("photo")
        if isinstance(photos, list) and photos:
            # Prefer largest photo under 3 MB (or last available)
            chosen = photos[-1]
            for item in reversed(photos):
                if isinstance(item, dict) and int(item.get("file_size") or 0) <= 3 * 1024 * 1024:
                    chosen = item
                    break
            file_id = str(chosen.get("file_id") or "") if isinstance(chosen, dict) else ""
            if file_id:
                raw = await self._download_file_bytes(session, token, file_id, max_bytes=4 * 1024 * 1024)
                if raw:
                    ocr_txt = await asyncio.to_thread(extract_holiday_ocr_text, raw, "photo.jpg")
                    if ocr_txt:
                        hit = match_holiday_sticker_or_media(ocr_text=ocr_txt)
                        if hit is not None:
                            return hit
                    if is_google_vision_enabled():
                        gv = await asyncio.to_thread(analyze_image_google_vision, raw)
                        if gv and gv.get("ok"):
                            if gv.get("kind") == "holiday" and gv.get("reply"):
                                return (str(gv.get("holiday_key") or "holiday"), str(gv["reply"]))
                            if gv.get("kind") == "hardware":
                                gv_sig = gv.get("signals") or {}
                                gv_codes = list(gv_sig.get("clean_codes") or []) + list(gv_sig.get("repaired_codes") or [])
                                q_str = f"{gv_sig.get('brand', '')} {' '.join(gv_codes[:2])}".strip() or str(gv.get("best_guess") or "").strip()
                                if q_str:
                                    zres = self.search_engine.process_message(q_str, session_id=f"bot_gv:{msg.get('chat', {}).get('id', 0)}")
                                    if zres.mode in ("single_product", "multi_product", "action_reply") and zres.text_reply:
                                        return ("google_hardware", zres.text_reply)
                            if gv.get("summary") or gv.get("best_guess"):
                                msg["_google_vision_summary"] = str(gv.get("summary") or gv.get("best_guess"))
                    if is_photo_vision_override_active():
                        vis = await asyncio.to_thread(analyze_product_image_groq, raw)
                        if vis and vis.get("ok"):
                            itype = vis.get("image_type")
                            if itype == "holiday_greeting":
                                vt = str(vis.get("visible_text") or "").strip()
                                vhit = match_holiday_sticker_or_media(ocr_text=vt)
                                if vhit is not None:
                                    return vhit
                                hk = str(vis.get("holiday_type") or "new_year").strip() or "new_year"
                                hl = str(vis.get("language") or "uz").strip() or "uz"
                                is_l = len(vt) >= 160 or len([ln for ln in vt.splitlines() if ln.strip()]) >= 4
                                return (hk, _holiday_reply_for_key(hk, hl, is_long=is_l))
                            if itype == "single_product":
                                q_vis = f"{vis.get('brand', '')} {vis.get('model', '')} {vis.get('variant', '')}".strip()
                                if q_vis:
                                    zres = self.search_engine.process_message(q_vis, session_id=f"bot_vis:{msg.get('chat', {}).get('id', 0)}")
                                    if zres.mode in ("single_product", "multi_product", "action_reply") and zres.text_reply:
                                        return ("vision_hardware", zres.text_reply)
                            if vis.get("scene_summary"):
                                msg["_google_vision_summary"] = str(vis["scene_summary"])

        # 4) Image sent as uncompressed document (e.g. PNG/JPG/WEBP greeting card)
        doc = msg.get("document")
        if isinstance(doc, dict) and doc.get("file_id"):
            mime = str(doc.get("mime_type") or "").lower()
            fname = str(doc.get("file_name") or "")
            hit = match_holiday_sticker_or_media(filename=fname)
            if hit is not None:
                return hit
            if mime.startswith("image/"):
                raw = await self._download_file_bytes(session, token, str(doc["file_id"]), max_bytes=4 * 1024 * 1024)
                if raw:
                    ocr_txt = await asyncio.to_thread(extract_holiday_ocr_text, raw, fname or "photo.jpg")
                    if ocr_txt:
                        hit = match_holiday_sticker_or_media(filename=fname, ocr_text=ocr_txt)
                        if hit is not None:
                            return hit
                    if is_google_vision_enabled():
                        gv = await asyncio.to_thread(analyze_image_google_vision, raw)
                        if gv and gv.get("ok"):
                            if gv.get("kind") == "holiday" and gv.get("reply"):
                                return (str(gv.get("holiday_key") or "holiday"), str(gv["reply"]))
                            if gv.get("summary") or gv.get("best_guess"):
                                msg["_google_vision_summary"] = str(gv.get("summary") or gv.get("best_guess"))

        return None

    def _update_business_connection(self, conn: Dict[str, Any]) -> None:
        cid = str(conn.get("id") or "").strip()
        if not cid:
            return
        user = conn.get("user") or {}
        rights = conn.get("rights") or {}
        can_reply = rights.get("can_reply") if isinstance(rights, dict) and "can_reply" in rights else conn.get("can_reply", True)
        self.business_connections[cid] = {
            "id": cid,
            "user_id": int(user.get("id") or 0),
            "user_chat_id": int(conn.get("user_chat_id") or 0),
            "is_enabled": bool(conn.get("is_enabled", True)),
            "can_reply": bool(can_reply),
        }

    def _is_chat_allowed(self, chat_id: int, sender_id: int, business_connection_id: str = "") -> bool:
        """Strictly block disabled personal chats, global bot-off, disabled Business connections, and owner self-messages."""
        if not getattr(self.store, "auto_reply_enabled", True):
            return False
        is_dis = getattr(self.store, "is_chat_disabled", None)
        if callable(is_dis) and is_dis(chat_id):
            return False
        if business_connection_id:
            conn = self.business_connections.get(business_connection_id)
            if conn:
                if not conn.get("is_enabled", True) or not conn.get("can_reply", True):
                    return False
                if sender_id and conn.get("user_id") and sender_id == conn["user_id"]:
                    return False
        return True

    async def send_product_card(
        self,
        session: aiohttp.ClientSession,
        token: str,
        chat_id: int,
        product: Dict[str, Any],
        caption: str,
        include_price_in_image: bool = False,
        business_connection_id: str = "",
    ) -> bool:
        pid = product["product_id"]
        kb = build_product_inline_keyboard(pid, product.get("display_name") or "")
        fresh = self.cards_db.get_by_id(pid)

        def _with_biz_payload(p: Dict[str, Any]) -> Dict[str, Any]:
            if business_connection_id:
                p["business_connection_id"] = business_connection_id
            return p

        def _with_biz_form(f: aiohttp.FormData) -> aiohttp.FormData:
            if business_connection_id:
                f.add_field("business_connection_id", business_connection_id)
            return f

        if not fresh or not fresh.get("is_ready_verified"):
            # Strict rule: NEVER send unverified/wrong image — send clean text-only reply with buttons!
            await self._api_call(
                session,
                token,
                "sendMessage",
                _with_biz_payload({"chat_id": chat_id, "text": caption, "reply_markup": kb}),
            )
            return True

        try:
            priced_bytes = await asyncio.to_thread(
                render_live_product_card, fresh, int(fresh.get("price_uzs") or 0)
            )
            form = _with_biz_form(aiohttp.FormData())
            form.add_field("chat_id", str(chat_id))
            form.add_field("caption", caption[:1000])
            form.add_field("reply_markup", json.dumps(kb))
            form.add_field("photo", priced_bytes, filename=f"{pid}_live.jpg", content_type="image/jpeg")
            res = await self._api_call(session, token, "sendPhoto", form=form)
            if res and res.get("ok"):
                return True
            logger.warning("Telegram rejected photo product=%s code=%s", pid, (res or {}).get("error_code"))
        except Exception as exc:
            logger.warning("Photo delivery failed product=%s error=%s", pid, type(exc).__name__)

        # Fallback text if Telegram rejected photo
        await self._api_call(
            session,
            token,
            "sendMessage",
            _with_biz_payload({"chat_id": chat_id, "text": caption, "reply_markup": kb}),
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

        await self._api_call(session, token, "answerCallbackQuery", {"callback_query_id": cb_id})
        biz_id = msg.get("business_connection_id") or ""
        if not self._is_chat_allowed(chat_id, int(user.get("id") or 0), biz_id):
            return
        if self.chat_controls:
            await self.chat_controls.run(chat_id, self._reply_to_callback, session, token, chat_id, data, biz_id)
        else:
            await self._reply_to_callback(session, token, chat_id, data, biz_id)

    async def _reply_to_callback(self, session: aiohttp.ClientSession, token: str, chat_id: int, data: str,
                                 biz_id: str = "") -> None:
        action, pid = data.split(":", 1)

        def _cb_payload(extra: Dict[str, Any]) -> Dict[str, Any]:
            p = {"chat_id": chat_id, **extra}
            if biz_id:
                p["business_connection_id"] = biz_id
            return p

        if action == "pcbuild":
            if pid == "menu":
                await self._api_call(
                    session,
                    token,
                    "sendMessage",
                    _cb_payload(
                        {
                            "text": (
                                "🖥 Kompyuter yig‘ish (byudjet va moslik tekshiruvi bilan)\n\n"
                                "Quyidagi so‘mdagi byudjetlardan birini tanlang yoki o‘z byudjetingizni yozing "
                                "(masalan: «10 mln so‘mga o‘yin kompyuteri yig‘ib ber»):"
                            ),
                            "reply_markup": build_pc_budget_keyboard(),
                        }
                    ),
                )
                return
            parts = pid.split(":")
            try:
                mln = float(parts[0])
            except ValueError:
                mln = 0.0
            role = parts[1] if len(parts) > 1 and parts[1] in ("office", "gaming", "design", "render", "universal") else "gaming"
            if mln > 0 and self.store.usd_rate > 0:
                from pc_builder import build_pc_for_budget, format_customer_build

                budget_usd = round((mln * 1_000_000.0) / float(self.store.usd_rate), 2)
                build = await asyncio.to_thread(
                    build_pc_for_budget,
                    self.store,
                    budget_usd=budget_usd,
                    role=role,
                    router_provider="local_nlu",
                )
                if build is not None:
                    self.store.chat_sessions[f"bot:{chat_id}"] = build
                    reply_txt = format_customer_build(build, currency_display="UZS", usd_rate=self.store.usd_rate)
                    await self._api_call(session, token, "sendMessage", _cb_payload({"text": reply_txt}))
                    return
            await self._api_call(
                session,
                token,
                "sendMessage",
                _cb_payload({"text": "⚠️ Ushbu byudjet uchun mos qismlar hozircha yetarli emas. Boshqa byudjet tanlang yoki xabar yozing."}),
            )
            return

        prod = self.cards_db.get_by_id(pid)
        if not prod:
            await self._api_call(session, token, "sendMessage", _cb_payload({"text": "⚠️ Mahsulot bazadan topilmadi."}))
            return

        live_uzs = self.search_engine.get_live_price_uzs(prod)
        if action == "pick":
            caption = format_product_caption(prod, live_price_uzs=live_uzs)
            self.search_engine.last_product[f"bot:{chat_id}"] = pid
            self.search_engine.pending_choices.pop(f"bot:{chat_id}", None)
            await self.send_product_card(session, token, chat_id, prod, caption, business_connection_id=biz_id)
        elif action == "specs":
            await self._api_call(
                session,
                token,
                "sendMessage",
                _cb_payload({"text": format_full_specs_message(prod, live_uzs)}),
            )
        elif action == "analog":
            analogs = self.cards_db.get_analogs(pid, limit=5)
            kb = build_disambiguation_keyboard(analogs) if analogs else None
            payload: Dict[str, Any] = _cb_payload({"text": format_analogs_message(prod, analogs)})
            if kb:
                payload["reply_markup"] = kb
            await self._api_call(session, token, "sendMessage", payload)
        elif action == "share":
            await self._api_call(
                session,
                token,
                "sendMessage",
                _cb_payload({"text": format_share_message(prod, live_uzs, self.public_base_url)}),
            )
        elif action == "order":
            self._awaiting_phone[chat_id] = pid
            await self._api_call(
                session,
                token,
                "sendMessage",
                _cb_payload(
                    {
                        "text": (
                            f"🛒 Buyurtma: {prod['display_name']}\n"
                            f"💰 Narxi: {format_int(live_uzs)} so'm\n\n"
                            "Buyurtmani rasmiylashtirish uchun telefon raqamingizni yuboring (masalan: +998 90 123 45 67):"
                        ),
                    }
                ),
            )

    async def _handle_message(
        self,
        session: aiohttp.ClientSession,
        token: str,
        msg: Dict[str, Any],
        *,
        is_business: bool = False,
    ) -> None:
        chat = msg.get("chat") or {}
        if not is_business and chat.get("type") != "private":
            return
        chat_id = int(chat.get("id") or 0)
        if not chat_id:
            return

        user = msg.get("from") or {}
        if user.get("is_bot") or msg.get("sender_business_bot"):
            return
        sender_id = int(user.get("id") or 0)
        biz_id = str(msg.get("business_connection_id") or "").strip()

        # Strict guard: skip BEFORE downloading audio or calling STT if bot is disabled globally or for this chat!
        if not self._is_chat_allowed(chat_id, sender_id, business_connection_id=biz_id):
            logger.debug("Bot API skipping chat=%s (disabled or owner business msg, biz=%s)", chat_id, bool(biz_id))
            return

        if self.chat_controls:
            await self.chat_controls.run(chat_id, self._reply_to_message, session, token, msg, is_business)
        else:
            await self._reply_to_message(session, token, msg, is_business)

    async def _reply_to_message(
        self, session: aiohttp.ClientSession, token: str, msg: Dict[str, Any], is_business: bool
    ) -> None:
        chat_id = int(msg["chat"]["id"])
        user = msg.get("from") or {}
        biz_id = str(msg.get("business_connection_id") or "").strip()

        def _reply_payload(extra: Dict[str, Any]) -> Dict[str, Any]:
            p = {"chat_id": chat_id, **extra}
            if biz_id:
                p["business_connection_id"] = biz_id
            return p

        text = str(msg.get("text") or msg.get("caption") or "").strip()

        # Voice / Audio message handling (Telegram OGG/OPUS, including Telegram Business voice messages!)
        is_business = is_business or bool(biz_id)
        voice_info = self._extract_voice_file(msg)
        if voice_info and not text:
            if self.voice_engine is None:
                return
            file_id, fname = voice_info
            audio_bytes = await self._download_voice_audio(session, token, file_id, preferred_name=fname)
            if not audio_bytes:
                await self._api_call(
                    session,
                    token,
                    "sendMessage",
                    _reply_payload({"text": "Ovozli xabarni yuklab bo'lmadi. Iltimos, qayta yuboring yoki matn yozing."}),
                )
                return
            tr = await self.voice_engine.transcribe_bytes(audio_bytes, filename=fname)
            if not tr.get("ok"):
                await self._api_call(
                    session,
                    token,
                    "sendMessage",
                    _reply_payload({"text": str(tr.get("error") or "Ovozli xabarni o'qib bo'lmadi.")}),
                )
                return
            text = str(tr.get("text") or "").strip()
            logger.info(
                "Bot API %s voice transcribed chat=%s via %s (lang=%s): %s",
                "business" if is_business else "dm",
                chat_id,
                tr.get("backend"),
                tr.get("language") or "auto",
                text[:100],
            )

        # Never allow voice/stranger messages to execute admin dot-commands.
        if text.startswith(".") or (is_business and is_chat_command(text)) or text.lower() == "/stop":
            return

        if not text or isinstance(msg.get("sticker"), dict):
            hol_media = await self._detect_media_holiday_reply(session, token, msg)
            if hol_media is not None:
                _, hol_reply = hol_media
                await self._api_call(
                    session,
                    token,
                    "sendMessage",
                    _reply_payload({"text": hol_reply}),
                )
            else:
                has_photo = bool(msg.get("photo"))
                doc = msg.get("document")
                has_img_doc = isinstance(doc, dict) and str(doc.get("mime_type") or "").lower().startswith("image/")
                if (has_photo or has_img_doc) and self.notify_admin_cb:
                    cname = f"{user.get('first_name', '')} {user.get('last_name', '')}".strip() or "Telegram Mijoz"
                    uname = str(user.get("username") or "").strip()
                    handle = f" (@{uname})" if uname else ""
                    channel_lbl = "Telegram Business" if is_business else "Bot API"
                    gv_sum = str(msg.get("_google_vision_summary") or "").strip()
                    gv_line = f"\n🔎 Google taxmini: {gv_sum}" if gv_sum else ""
                    await self.notify_admin_cb(
                        f"🔔 Tushunarsiz rasm keldi ({channel_lbl} — mijozga javob berilmadi)\n"
                        f"👤 Mijoz: {cname}{handle}\n"
                        f"🆔 Chat ID: {chat_id}\n"
                        f"ℹ️ Sabab: Rasmda mahsulot yoki bayram tabrigi aniqlanmadi{gv_line}\n"
                        "👉 O‘zingiz ko‘rib javob berishingiz mumkin."
                    )
            return

        if text.startswith("/start") and not is_business:
            await self._api_call(
                session,
                token,
                "sendMessage",
                _reply_payload(
                    {
                        "text": (
                            "Assalomu alaykum! DELCOM aqlli qidiruv botiga xush kelibsiz.\n\n"
                            "Istalgan mahsulot modelini yozing yoki ovozli xabar yuboring "
                            "(masalan: i5 14400F, TP-Link AX73 yoki RTX 5060) "
                            "— sizga tasdiqlangan rasmli kartochka, parametrlar va so'mdagi amaldagi narxni yuboraman.\n\nDELCOM"
                        ),
                        "reply_markup": build_start_keyboard(self.public_base_url),
                    }
                ),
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
                    await self._api_call(
                        session,
                        token,
                        "sendMessage",
                        _reply_payload(
                            {
                                "text": (
                                    f"✅ Buyurtmangiz qabul qilindi! (#{order['order_no']})\n\n"
                                    f"• Mahsulot: {prod['display_name']}\n"
                                    f"• Narxi: {format_int(live_uzs)} so'm\n"
                                    f"• Telefon: {text[:40]}\n\n"
                                    "Menejerimiz tez orada bog'lanadi.\n\nDELCOM"
                                ),
                            }
                        ),
                    )
                    if self.notify_admin_cb:
                        await self.notify_admin_cb(
                            f"🛒 YANGI BUYURTMA #{order['order_no']} ({'Business' if is_business else 'Bot API'})\n"
                            f"👤 {order['customer_name']} (@{order['tg_username']})\n"
                            f"📞 {order['phone']}\n"
                            f"📦 {prod['display_name']} — {format_int(live_uzs)} so'm"
                        )
                    return
            else:
                self._awaiting_phone.pop(chat_id, None)

        sid = f"bot:{chat_id}"
        zt = await asyncio.to_thread(self.search_engine.process_message, text, session_id=sid, include_admin=False, is_bot_api=True)

        if zt.mode == "ignore":
            # If user sent a holiday postcard/sticker with a brief greeting caption (e.g. "Assalomu alaykum"),
            # still inspect the attached image/sticker so holiday media isn't silently ignored.
            has_media = bool(msg.get("photo") or msg.get("sticker") or msg.get("animation") or msg.get("document"))
            if has_media:
                hol_media = await self._detect_media_holiday_reply(session, token, msg)
                if hol_media is not None:
                    _, hol_reply = hol_media
                    await self._api_call(session, token, "sendMessage", _reply_payload({"text": hol_reply}))
            return

        if zt.mode in ("single_card", "priced_card") and zt.product:
            await self.send_product_card(
                session,
                token,
                chat_id,
                zt.product,
                zt.caption,
                include_price_in_image=zt.include_price_in_image,
                business_connection_id=biz_id,
            )
            return

        if zt.mode == "disambiguate" and zt.candidates:
            await self._api_call(
                session,
                token,
                "sendMessage",
                _reply_payload(
                    {
                        "text": zt.text_reply,
                        "reply_markup": build_disambiguation_keyboard(zt.candidates),
                    }
                ),
            )
            return

        if zt.mode == "kit_album" and zt.album_products:
            # Individual verified cards with current price/stock, not stale file_ids.
            for idx, p in enumerate(zt.album_products[:10]):
                await self.send_product_card(
                    session, token, chat_id, p,
                    zt.caption if idx == 0 else str(p.get("display_name") or p.get("model") or ""),
                    business_connection_id=biz_id,
                )
            return

        if zt.mode == "action_reply" and zt.text_reply:
            await self._api_call(session, token, "sendMessage", _reply_payload({"text": zt.text_reply}))
            return

        if zt.mode == "delegate_legacy":
            if self.smart_query_cb is not None:
                res = await self.smart_query_cb(
                    text,
                    session_id=sid,
                    user_id=sid,
                    include_admin=False,
                    record_profit=True,
                    reply_on_no_match=True,
                )
            else:
                res = self.store.handle_query(
                    text,
                    include_admin=False,
                    session_id=sid,
                    record_profit=True,
                    reply_on_no_match=True,
                )
            if res and res.get("should_reply") and res.get("reply"):
                reply_text = str(res["reply"])
                if (
                    int(res.get("matches_count") or 0) == 1
                    and not res.get("not_found")
                    and not res.get("is_budget_build")
                    and not res.get("is_config")
                ):
                    from catalog import strip_supplier_artifacts

                    single_title = ""
                    for line in reply_text.splitlines():
                        if line.startswith("• "):
                            single_title = line[2:].strip()
                            break
                    if single_title:
                        matched_card = None
                        ambiguous = False
                        for item in self.store.fresh_products():
                            if strip_supplier_artifacts(item.name).strip() != single_title:
                                continue
                            card = self.cards_db.get_for_product(item)
                            if not card or not card.get("in_stock"):
                                continue
                            if matched_card is not None and matched_card.get("product_id") != card.get("product_id"):
                                ambiguous = True
                                break
                            if matched_card is None or (card.get("is_ready_verified") and not matched_card.get("is_ready_verified")):
                                matched_card = card
                        if matched_card and not ambiguous and len(reply_text) <= 1000:
                            self.search_engine.last_product[sid] = matched_card["product_id"]
                            await self.send_product_card(
                                session,
                                token,
                                chat_id,
                                matched_card,
                                reply_text,
                                business_connection_id=biz_id,
                            )
                            return
                await self._api_call(session, token, "sendMessage", _reply_payload({"text": reply_text}))

    async def _poll_loop(self) -> None:
        from promotions import Promotions
        self.active = False
        self.news = None
        self.news_task = None
        self.news_token = None
        try:
            await self._poll_updates(Promotions)
        finally:
            if self.news_task:
                self.news_task.cancel()
                await asyncio.gather(self.news_task, return_exceptions=True)
            if self.news:
                self.news.db.close()
            self.news_token = None

    async def _poll_updates(self, promotions_cls) -> None:
        async with aiohttp.ClientSession() as session:
            while True:
                if not self._lease_allows_telegram():
                    self.active = False
                    await asyncio.sleep(2)
                    continue
                token = self._get_token()
                if not token:
                    self.active = False
                    await asyncio.sleep(30)
                    continue
                if self.news_token != token:
                    self.active = False
                    if self.news_task:
                        self.news_task.cancel()
                        await asyncio.gather(self.news_task, return_exceptions=True)
                        self.news_task = None
                        self.news.db.close()
                        self.news = None
                if not self.active:
                    me = await self._api_call(session, token, "getMe")
                    if me and me.get("ok"):
                        self.active = True
                        self.bot_username = (me.get("result") or {}).get("username") or ""
                        self.news_token = token
                        owner = os.environ.get("PROMO_OWNER_ID", "").strip()
                        identity = me["result"]
                        if (self.news is None and self.bot_username.lower() == "aidelcom_bot"
                                and owner.isdecimal() and int(owner) > 0 and identity.get("id")):
                            try:
                                path = os.path.join(os.environ.get("DATA_DIR", "data"),
                                                    f"news-{identity['id']}-{int(owner)}.sqlite")
                                self.news = promotions_cls(self, int(owner), path)
                                self.news.identity = identity["id"]
                                async def news_api(method, payload):
                                    if not self.active or self.news.identity != (me.get("result") or {}).get("id"):
                                        return None
                                    return await self._api_call(session, self.news_token, method, payload)
                                self.news_task = asyncio.create_task(self.news.run(news_api))
                            except Exception:
                                logger.exception("News unavailable")
                        logger.info("Interactive Telegram Bot API listener LIVE: @%s (DM + Business + Voice)", self.bot_username)
                    else:
                        await asyncio.sleep(15)
                        continue
                try:
                    poll_timeout = 10 if (self.failover_watchdog is not None and getattr(self.failover_watchdog, "enabled", False)) else 25
                    updates = await self._api_call(
                        session,
                        token,
                        "getUpdates",
                        {
                            "offset": self._offset,
                            "timeout": poll_timeout,
                            "allowed_updates": list(ALLOWED_UPDATES),
                        },
                    )
                    if updates and updates.get("ok"):
                        for upd in updates.get("result") or []:
                            upd_id = int(upd.get("update_id", 0))
                            self._offset = max(self._offset, upd_id + 1)
                            if not self._lease_allows_telegram():
                                self.active = False
                                break
                            if self.failover_watchdog is not None and upd_id > 0:
                                claimed = await self.failover_watchdog.claim_dedup(f"tg:bot:{upd_id}", ttl_seconds=3600)
                                if not claimed:
                                    logger.info("Skipped duplicate/unleased Bot API update_id=%d", upd_id)
                                    continue
                            if self.news:
                                try:
                                    if await self.news.handle(news_api, upd):
                                        continue
                                except Exception:
                                    logger.exception("Promotion update skipped")
                                    continue
                            if "business_connection" in upd:
                                self._update_business_connection(upd["business_connection"])
                            elif "callback_query" in upd:
                                await self._handle_callback(session, token, upd["callback_query"])
                            elif "business_message" in upd:
                                await self._handle_message(session, token, upd["business_message"], is_business=True)
                            elif "message" in upd:
                                await self._handle_message(session, token, upd["message"], is_business=False)
                    else:
                        await asyncio.sleep(5)
                except asyncio.CancelledError:
                    self.active = False
                    raise
                except Exception as exc:
                    logger.debug("Bot API poll error: %s", exc)
                    await asyncio.sleep(5)
