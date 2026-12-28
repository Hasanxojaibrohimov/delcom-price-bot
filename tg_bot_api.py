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
import hashlib
import json
import logging
import os
import re
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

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
MAX_CALLBACK_DATA_BYTES = 64
BUSINESS_CLAIM_TTL_SECONDS = 600.0
CALLBACK_DEDUP_TTL_SECONDS = 600.0
MAX_ORDER_QTY = 99

# In-memory Telegram Business connection/chat scope registry shared with bot.py.
# Only chats actually confirmed by an enabled Business connection are treated as Business chats.
_BUSINESS_CONNECTIONS: Dict[str, Dict[str, Any]] = {}
_BUSINESS_CHATS: Dict[int, Dict[str, Any]] = {}
_BUSINESS_CLAIMS: Dict[Tuple[int, int], float] = {}
_FALLBACK_CALLBACK_TOKENS: Dict[str, str] = {}


def reset_business_state() -> None:
    """Clear in-memory Business routing state (used by tests)."""
    _BUSINESS_CONNECTIONS.clear()
    _BUSINESS_CHATS.clear()
    _BUSINESS_CLAIMS.clear()
    _FALLBACK_CALLBACK_TOKENS.clear()


def _prune_business_claims(now: Optional[float] = None) -> None:
    now = time.time() if now is None else now
    for key, ts in list(_BUSINESS_CLAIMS.items()):
        if now - ts > BUSINESS_CLAIM_TTL_SECONDS:
            _BUSINESS_CLAIMS.pop(key, None)


def record_business_connection(data: Dict[str, Any], conn_id: str = "") -> Dict[str, Any]:
    """Remember a Telegram Business connection state; disabled/unusable connections remove chat routing."""
    data = data or {}
    cid = str(conn_id or data.get("id") or data.get("business_connection_id") or "").strip()
    if not cid:
        return {}
    rights = data.get("rights") if isinstance(data.get("rights"), dict) else {}
    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    is_enabled = bool(data.get("is_enabled", True))
    can_reply = bool(rights.get("can_reply", data.get("can_reply", True)))
    state = {
        "id": cid,
        "user_id": int(user.get("id") or data.get("user_id") or 0),
        "is_enabled": is_enabled,
        "can_reply": can_reply,
        "updated_at": time.time(),
    }
    _BUSINESS_CONNECTIONS[cid] = state
    if not (is_enabled and can_reply):
        for chat_id, chat_state in list(_BUSINESS_CHATS.items()):
            if chat_state.get("connection_id") == cid:
                _BUSINESS_CHATS.pop(chat_id, None)
        for key in list(_BUSINESS_CLAIMS.keys()):
            if _BUSINESS_CHATS.get(key[0]) is None:
                _BUSINESS_CLAIMS.pop(key, None)
    return state


def get_business_connection_state(conn_id: str) -> Optional[Dict[str, Any]]:
    return _BUSINESS_CONNECTIONS.get(str(conn_id or ""))


def is_business_connection_usable(conn_id: str) -> bool:
    state = _BUSINESS_CONNECTIONS.get(str(conn_id or ""))
    return bool(state and state.get("is_enabled") and state.get("can_reply"))


def has_active_business_connection() -> bool:
    return any(bool(s.get("is_enabled") and s.get("can_reply")) for s in _BUSINESS_CONNECTIONS.values())


def mark_business_chat(conn_id: str, chat_id: int) -> None:
    if not conn_id or not chat_id:
        return
    _BUSINESS_CHATS[int(chat_id)] = {"connection_id": str(conn_id), "updated_at": time.time()}


def is_business_chat_managed(chat_id: int) -> bool:
    chat_state = _BUSINESS_CHATS.get(int(chat_id))
    if not chat_state:
        return False
    return is_business_connection_usable(str(chat_state.get("connection_id") or ""))


def claim_business_message(conn_id: str, chat_id: int, message_id: Any) -> None:
    """Record that Bot API owns this Business chat/message so Telethon does not reply twice."""
    mark_business_chat(conn_id, chat_id)
    if message_id is not None:
        _prune_business_claims()
        _BUSINESS_CLAIMS[(int(chat_id), int(message_id))] = time.time()


def is_business_message_claimed(chat_id: int, message_id: Any) -> bool:
    if message_id is None:
        return is_business_chat_managed(chat_id)
    _prune_business_claims()
    return (int(chat_id), int(message_id)) in _BUSINESS_CLAIMS


def _business_status_snapshot() -> Dict[str, Any]:
    connections = list(_BUSINESS_CONNECTIONS.values())
    enabled = [c for c in connections if c.get("is_enabled") and c.get("can_reply")]
    return {
        "connections": [
            {
                "id": str(c.get("id") or ""),
                "user_id": int(c.get("user_id") or 0),
                "is_enabled": bool(c.get("is_enabled")),
                "can_reply": bool(c.get("can_reply")),
            }
            for c in connections
        ],
        "enabled_connections": len(enabled),
        "chats_tracked": sum(1 for chat_id in list(_BUSINESS_CHATS.keys()) if is_business_chat_managed(chat_id)),
    }


def encode_callback_data(action: str, product_id: str, cards_db: Any = None) -> str:
    """Keep callback_data <= 64 bytes; old action:product_id format is preserved when it fits."""
    pid = str(product_id)
    raw = f"{action}:{pid}"
    if len(raw.encode("utf-8")) <= MAX_CALLBACK_DATA_BYTES and not pid.startswith("~"):
        return raw
    token = hashlib.sha1(pid.encode("utf-8")).hexdigest()[:12]
    _FALLBACK_CALLBACK_TOKENS[token] = pid
    if cards_db is not None and hasattr(cards_db, "save_callback_token"):
        try:
            cards_db.save_callback_token(token, pid)
        except Exception:
            pass
    return f"{action}:~{token}"


def resolve_callback_product_id(value: str, cards_db: Any = None) -> str:
    if not value:
        return ""
    if not value.startswith("~"):
        return value
    token = value[1:]
    if cards_db is not None and hasattr(cards_db, "resolve_callback_token"):
        try:
            pid = cards_db.resolve_callback_token(token)
            if pid:
                return pid
        except Exception:
            pass
    return _FALLBACK_CALLBACK_TOKENS.get(token, "")


def build_product_inline_keyboard(product_id: str, display_name: str, cards_db: Any = None) -> Dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "🛒 Buyurtma berish", "callback_data": encode_callback_data("order", product_id, cards_db)},
                {"text": "📋 To‘liq parametrlar", "callback_data": encode_callback_data("specs", product_id, cards_db)},
            ],
            [
                {"text": "🔄 Analoglari", "callback_data": encode_callback_data("analog", product_id, cards_db)},
                {"text": "📤 Ulashish", "callback_data": encode_callback_data("share", product_id, cards_db)},
            ],
        ]
    }


def build_disambiguation_keyboard(candidates: List[Dict[str, Any]], cards_db: Any = None) -> Dict[str, Any]:
    rows = []
    for idx, c in enumerate(candidates[:6], 1):
        label = f"{idx}. {c['display_name'][:38]} — {format_int(c['price_uzs'])} so'm"
        rows.append([{"text": label, "callback_data": encode_callback_data("pick", c["product_id"], cards_db)}])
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
        self._order_flows: Dict[int, Dict[str, Any]] = {}
        self._seen_update_ids: Dict[int, float] = {}
        self._seen_message_keys: Dict[Tuple[str, int, int], float] = {}
        self._seen_callback_ids: Dict[str, float] = {}
        self._can_connect_to_business: Optional[bool] = None
        self._last_error: str = ""
        self._last_error_at: str = ""
        self.business_connections: Dict[str, Dict[str, Any]] = {}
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

    def _record_api_error(self, method: str, detail: str) -> None:
        # Never log/store tokens, payloads, or audio transcripts here.
        self._last_error = f"{method}: {str(detail or 'xato')[:200]}"
        self._last_error_at = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())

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
                    res = await resp.json()
            else:
                async with session.post(url, json=payload or {}, timeout=aiohttp.ClientTimeout(total=35)) as resp:
                    res = await resp.json()
            if isinstance(res, dict) and not res.get("ok"):
                detail = str(res.get("description") or f"HTTP error code={res.get('error_code', '')}")
                self._record_api_error(method, detail)
                logger.warning("Bot API %s failed: %s", method, detail[:160])
            return res
        except Exception as exc:
            self._record_api_error(method, type(exc).__name__)
            logger.warning("Bot API %s error: %s", method, type(exc).__name__)
            return None

    def _prune_local_dedup(self) -> None:
        now = time.time()
        for cache in (self._seen_update_ids, self._seen_message_keys, self._seen_callback_ids):
            for key, ts in list(cache.items()):
                if now - ts > CALLBACK_DEDUP_TTL_SECONDS:
                    cache.pop(key, None)

    def _is_duplicate_update(self, update_id: Any) -> bool:
        if update_id in (None, ""):
            return False
        try:
            uid = int(update_id)
        except (TypeError, ValueError):
            return False
        self._prune_local_dedup()
        if uid in self._seen_update_ids:
            return True
        self._seen_update_ids[uid] = time.time()
        return False

    def _is_duplicate_message(self, business_connection_id: Optional[str], chat_id: int, message_id: Any) -> bool:
        if message_id in (None, ""):
            return False
        try:
            key = (str(business_connection_id or ""), int(chat_id), int(message_id))
        except (TypeError, ValueError):
            return False
        self._prune_local_dedup()
        if key in self._seen_message_keys:
            return True
        self._seen_message_keys[key] = time.time()
        return False

    def _is_duplicate_callback(self, cb_id: Any) -> bool:
        cid = str(cb_id or "").strip()
        if not cid:
            return False
        self._prune_local_dedup()
        if cid in self._seen_callback_ids:
            return True
        self._seen_callback_ids[cid] = time.time()
        return False

    async def _ensure_business_connection(
        self,
        session: aiohttp.ClientSession,
        token: str,
        business_connection_id: str,
    ) -> bool:
        """Fail-closed Business check: only enabled connections with can_reply may route/send."""
        cid = str(business_connection_id or "").strip()
        if not cid:
            return False
        state = get_business_connection_state(cid)
        if state is not None:
            return bool(state.get("is_enabled") and state.get("can_reply"))
        res = await self._api_call(
            session, token, "getBusinessConnection", {"business_connection_id": cid}
        )
        if not res or not res.get("ok") or not isinstance(res.get("result"), dict):
            logger.warning("Business connection could not be verified; skipping protected reply")
            return False
        new_state = record_business_connection(res["result"], conn_id=cid)
        return bool(new_state.get("is_enabled") and new_state.get("can_reply"))

    def _update_business_connection(self, conn: Dict[str, Any]) -> None:
        data = conn or {}
        cid = str(data.get("id") or data.get("business_connection_id") or "").strip()
        if not cid:
            return
        affected_chats = [
            chat_id for chat_id, chat_state in list(_BUSINESS_CHATS.items())
            if chat_state.get("connection_id") == cid
        ]
        state = record_business_connection(data, conn_id=cid)
        self.business_connections[cid] = {
            **state,
            "user_chat_id": int(data.get("user_chat_id") or 0),
        }
        if not (state.get("is_enabled") and state.get("can_reply")):
            for chat_id in affected_chats:
                self._order_flows.pop(chat_id, None)
        logger.info(
            "Telegram Business connection updated: enabled=%s can_reply=%s",
            bool(state.get("is_enabled")), bool(state.get("can_reply")),
        )

    def _handle_business_connection_update(self, upd: Dict[str, Any]) -> None:
        data = upd.get("business_connection") if isinstance(upd.get("business_connection"), dict) else upd
        self._update_business_connection(data if isinstance(data, dict) else {})

    def _is_chat_allowed(self, chat_id: int, sender_id: int, business_connection_id: str = "") -> bool:
        """Block global OFF, per-chat disabled, disabled Business connection, and owner self-messages."""
        if not getattr(self.store, "auto_reply_enabled", True):
            return False
        is_dis = getattr(self.store, "is_chat_disabled", None)
        if callable(is_dis):
            try:
                if is_dis(chat_id):
                    return False
            except Exception:
                pass
        if business_connection_id:
            conn = get_business_connection_state(business_connection_id)
            if conn:
                if not conn.get("is_enabled") or not conn.get("can_reply"):
                    return False
                if sender_id and conn.get("user_id") and sender_id == int(conn["user_id"]):
                    return False
        return True

    def status(self) -> Dict[str, Any]:
        """Safe diagnostics for /health: never includes the bot token or message text."""
        token_ok = bool(self._get_token())
        biz = _business_status_snapshot()
        warnings: List[str] = []
        if not token_ok:
            warnings.append(
                "TG_BOT_TOKEN (yoki BOT_TOKEN) Railway Variables da yo'q: Bot API va Telegram Business inline tugmalari ishlamaydi."
            )
        elif not self.active:
            warnings.append("Bot API hali getMe orqali tasdiqlanmagan (token yoki tarmoq xatosi).")
        if token_ok and self._can_connect_to_business is False:
            warnings.append(
                "Telegram @BotFather da Business Mode yoqilmagan: Bot Settings -> Business -> Turn on."
            )
        if token_ok and self.active and biz["enabled_connections"] == 0:
            warnings.append(
                "Telegram Business ulanishi hali qayd etilmagan: Telegram -> Settings -> Telegram Business -> Chatbots -> botni ulang."
            )
        if any(not (c.get("is_enabled") and c.get("can_reply")) for c in biz["connections"]):
            warnings.append(
                "Business connection disabled yoki can_reply=false: Business javoblari va callbacklar himoyalangan holda o'chirilgan."
            )
        return {
            "token_configured": token_ok,
            "active": bool(self.active),
            "bot_username": self.bot_username,
            "can_connect_to_business": self._can_connect_to_business,
            "business_connections": biz["connections"],
            "enabled_business_connections": biz["enabled_connections"],
            "business_chats_tracked": biz["chats_tracked"],
            "single_reply_transport": "bot_api_business" if biz["enabled_connections"] else ("bot_api" if token_ok else "telethon"),
            "last_error": self._last_error,
            "last_error_at": self._last_error_at,
            "warnings": warnings,
        }

    async def _answer_callback(
        self,
        session: aiohttp.ClientSession,
        token: str,
        cb_id: Any,
        text: str = "",
        show_alert: bool = False,
    ) -> None:
        if not cb_id:
            return
        payload: Dict[str, Any] = {"callback_query_id": str(cb_id)}
        if text:
            payload["text"] = text[:180]
            if show_alert:
                payload["show_alert"] = True
        await self._api_call(session, token, "answerCallbackQuery", payload)

    def _resolve_price_uzs(self, product: Dict[str, Any]) -> int:
        try:
            return int(self.search_engine.get_live_price_uzs(product))
        except Exception:
            return int(product.get("price_uzs") or 0)

    def _resolve_single_product_id(self, res: Dict[str, Any], sid: str) -> str:
        """Resolve one confirmed product ID from legacy fallback result; never invent an ID."""
        if not isinstance(res, dict) or not res.get("should_reply"):
            return ""
        if res.get("not_found") or res.get("alternatives"):
            return ""
        if res.get("is_config") or res.get("is_compare") or res.get("is_export") or res.get("is_analog"):
            return ""
        if int(res.get("matches_count", 0) or 0) != 1:
            return ""
        explicit = str(res.get("product_id") or "").strip()
        if explicit and hasattr(self.cards_db, "get_by_id"):
            try:
                card = self.cards_db.get_by_id(explicit)
                if card and card.get("product_id"):
                    return str(card["product_id"])
            except Exception:
                pass
        sessions = getattr(self.store, "chat_sessions", None)
        sess = sessions.get(sid) if isinstance(sessions, dict) else None
        if isinstance(sess, list) and len(sess) == 1:
            item = sess[0]
            prod_obj = item[1] if isinstance(item, tuple) and len(item) >= 2 else item
            if isinstance(prod_obj, dict) and isinstance(prod_obj.get("product"), dict):
                prod_obj = prod_obj["product"]
            card = None
            if hasattr(self.cards_db, "get_for_product"):
                try:
                    card = self.cards_db.get_for_product(prod_obj)
                except Exception:
                    card = None
            if card and card.get("product_id"):
                return str(card["product_id"])
            pid = getattr(prod_obj, "product_id", None)
            if pid and hasattr(self.cards_db, "get_by_id"):
                try:
                    card = self.cards_db.get_by_id(str(pid))
                    if card and card.get("product_id"):
                        return str(card["product_id"])
                except Exception:
                    pass
        return ""

    def _persist_order_draft(self, flow: Dict[str, Any], state: str = "draft", order_no: str = "") -> None:
        if self.storage is None or not hasattr(self.storage, "save_bot_order_request"):
            return
        try:
            self.storage.save_bot_order_request(
                str(flow.get("token") or ""),
                int(flow.get("chat_id") or 0),
                str(flow.get("product_id") or ""),
                int(flow.get("qty") or 1),
                str(flow.get("phone") or ""),
                state,
                order_no,
            )
        except Exception as exc:
            logger.debug("Order draft persist skipped: %s", type(exc).__name__)

    def _lookup_order_draft(self, token_str: str) -> Optional[Dict[str, Any]]:
        for flow in self._order_flows.values():
            if str(flow.get("token") or "") == str(token_str):
                return dict(flow)
        if self.storage is not None and hasattr(self.storage, "get_bot_order_request"):
            try:
                row = self.storage.get_bot_order_request(token_str)
                if row:
                    out = dict(row)
                    out["token"] = str(out.get("request_token") or token_str)
                    return out
            except Exception:
                pass
        return None

    def _mark_order_state(self, token_str: str, flow: Dict[str, Any], state: str, order_no: str = "") -> None:
        flow["state"] = state
        flow["order_no"] = order_no
        for chat_id, active in list(self._order_flows.items()):
            if str(active.get("token") or "") == str(token_str):
                active["state"] = state
                active["order_no"] = order_no
                break
        self._persist_order_draft(flow, state=state, order_no=order_no)

    @staticmethod
    def _order_confirm_keyboard(token_str: str) -> Dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {"text": "✅ Buyurtmani tasdiqlash", "callback_data": f"oc:{token_str}"},
                    {"text": "❌ Bekor qilish", "callback_data": f"ox:{token_str}"},
                ]
            ]
        }

    @staticmethod
    def _format_order_confirmation(product: Dict[str, Any], flow: Dict[str, Any], unit_uzs: int) -> str:
        qty = max(1, int(flow.get("qty") or 1))
        total = int(unit_uzs) * qty
        return (
            "🧾 Buyurtmani tasdiqlaysizmi?\n\n"
            f"• Mahsulot: {product.get('display_name') or 'Mahsulot'}\n"
            f"• Miqdor: {qty} dona\n"
            f"• Narxi: {format_int(unit_uzs)} so'm x {qty} = {format_int(total)} so'm\n"
            f"• Telefon: {flow.get('phone') or '—'}\n\n"
            "Tasdiqlash uchun quyidagi tugmani bosing.\n\nDELCOM"
        )

    async def _start_order_flow(
        self,
        session: aiohttp.ClientSession,
        token: str,
        chat_id: int,
        user: Dict[str, Any],
        business_connection_id: Optional[str],
        product: Dict[str, Any],
    ) -> None:
        pid = str(product["product_id"])
        existing = self._order_flows.get(chat_id)
        if existing and existing.get("product_id") == pid and existing.get("state") not in ("confirmed", "cancelled") and existing.get("stage") in ("qty", "contact", "confirm"):
            flow = existing
        else:
            token_str = hashlib.sha1(f"{chat_id}:{pid}:{time.time_ns()}".encode("utf-8")).hexdigest()[:10]
            flow = {
                "token": token_str,
                "chat_id": chat_id,
                "product_id": pid,
                "qty": 1,
                "phone": "",
                "stage": "qty",
                "state": "draft",
                "order_no": "",
                "customer_name": f"{user.get('first_name', '')} {user.get('last_name', '')}".strip() or "Telegram Mijoz",
                "username": str(user.get("username") or ""),
                "tg_user_id": str(user.get("id") or chat_id),
                "created_at": time.time(),
            }
            self._order_flows[chat_id] = flow
            self._persist_order_draft(flow, state="draft")
        live_uzs = self._resolve_price_uzs(product)
        if flow.get("stage") == "contact":
            msg = "📞 Telefon raqamingizni yuboring (masalan: +998 90 123 45 67):"
        elif flow.get("stage") == "confirm":
            msg = self._format_order_confirmation(product, flow, live_uzs)
            await self._send_message(
                session, token, chat_id, msg,
                business_connection_id=business_connection_id,
                reply_markup=self._order_confirm_keyboard(flow["token"]),
            )
            return
        else:
            msg = (
                f"🛒 Buyurtma: {product.get('display_name') or 'Mahsulot'}\n"
                f"💰 Narxi: {format_int(live_uzs)} so'm\n\n"
                "Nechta dona kerak? Miqdorni yozing (1–99):"
            )
        await self._send_message(session, token, chat_id, msg, business_connection_id=business_connection_id)

    async def _handle_order_flow_text(
        self,
        session: aiohttp.ClientSession,
        token: str,
        chat_id: int,
        business_connection_id: Optional[str],
        text: str,
    ) -> None:
        flow = self._order_flows.get(chat_id)
        if not flow:
            return
        product = self.cards_db.get_by_id(str(flow.get("product_id") or "")) if hasattr(self.cards_db, "get_by_id") else None
        if not product:
            self._order_flows.pop(chat_id, None)
            await self._send_message(
                session, token, chat_id,
                "⚠️ Mahsulot bazadan topilmadi. Iltimos, qayta qidiring.",
                business_connection_id=business_connection_id,
            )
            return
        stage = str(flow.get("stage") or "qty")
        if stage == "qty":
            m = re.search(r"\d{1,2}", text)
            qty = int(m.group(0)) if m else 0
            if qty < 1 or qty > MAX_ORDER_QTY:
                await self._send_message(
                    session, token, chat_id,
                    f"Miqdorni 1 dan {MAX_ORDER_QTY} gacha raqam bilan yozing:",
                    business_connection_id=business_connection_id,
                )
                return
            flow["qty"] = qty
            flow["stage"] = "contact"
            self._persist_order_draft(flow, state="draft")
            await self._send_message(
                session, token, chat_id,
                "📞 Telefon raqamingizni yuboring (masalan: +998 90 123 45 67):",
                business_connection_id=business_connection_id,
            )
            return
        if stage == "contact":
            digits = "".join(ch for ch in text if ch.isdigit())
            if len(digits) < 9:
                await self._send_message(
                    session, token, chat_id,
                    "Telefon raqam noto'g'ri. Iltimos, raqamni yuboring (masalan: +998 90 123 45 67):",
                    business_connection_id=business_connection_id,
                )
                return
            flow["phone"] = text[:40]
            flow["stage"] = "confirm"
            self._persist_order_draft(flow, state="draft")
            live_uzs = self._resolve_price_uzs(product)
            await self._send_message(
                session, token, chat_id,
                self._format_order_confirmation(product, flow, live_uzs),
                business_connection_id=business_connection_id,
                reply_markup=self._order_confirm_keyboard(flow["token"]),
            )
            return
        if re.search(r"(bekor|cancel|yo['’`]?q|йоқ|нет)", text, re.I):
            self._mark_order_state(str(flow.get("token") or ""), flow, "cancelled")
            self._order_flows.pop(chat_id, None)
            await self._send_message(
                session, token, chat_id, "❌ Buyurtma bekor qilindi.",
                business_connection_id=business_connection_id,
            )
            return
        await self._send_message(
            session, token, chat_id,
            "Buyurtmani tasdiqlash uchun «✅ Buyurtmani tasdiqlash» tugmasini bosing yoki «bekor» deb yozing.",
            business_connection_id=business_connection_id,
        )

    async def _handle_order_callback(
        self,
        session: aiohttp.ClientSession,
        token: str,
        cb_id: Any,
        chat_id: int,
        user: Dict[str, Any],
        business_connection_id: Optional[str],
        action: str,
        token_str: str,
    ) -> None:
        draft = self._lookup_order_draft(token_str)
        if not draft or str(draft.get("chat_id") or "") != str(chat_id):
            await self._answer_callback(session, token, cb_id, "Buyurtma sessiyasi topilmadi.")
            await self._send_message(
                session, token, chat_id,
                "⚠️ Buyurtma sessiyasi topilmadi yoki boshqa chatga tegishli. Mahsulot kartochkasidan qayta «Buyurtma berish»ni bosing.",
                business_connection_id=business_connection_id,
            )
            return
        state = str(draft.get("state") or "draft")
        order_no_old = str(draft.get("order_no") or "")
        if action == "ox":
            if state == "confirmed" and order_no_old:
                await self._answer_callback(session, token, cb_id, f"Buyurtma allaqachon qabul qilingan: #{order_no_old}")
                return
            self._mark_order_state(token_str, draft, "cancelled")
            self._order_flows.pop(chat_id, None)
            await self._answer_callback(session, token, cb_id, "Buyurtma bekor qilindi.")
            await self._send_message(
                session, token, chat_id, "❌ Buyurtma bekor qilindi.",
                business_connection_id=business_connection_id,
            )
            return
        # action == "oc": confirm order idempotently
        if state == "confirmed" and order_no_old:
            await self._answer_callback(session, token, cb_id, f"Buyurtma allaqachon qabul qilingan: #{order_no_old}")
            await self._send_message(
                session, token, chat_id,
                f"✅ Buyurtma allaqachon qabul qilingan: #{order_no_old}\nQayta buyurtma yaratilmadi.\n\nDELCOM",
                business_connection_id=business_connection_id,
            )
            return
        if state == "cancelled":
            await self._answer_callback(session, token, cb_id, "Bu buyurtma bekor qilingan.")
            return
        pid = str(draft.get("product_id") or "")
        qty = max(1, min(MAX_ORDER_QTY, int(draft.get("qty") or 1)))
        phone = str(draft.get("phone") or "")[:40]
        product = self.cards_db.get_by_id(pid) if hasattr(self.cards_db, "get_by_id") else None
        if not product or len("".join(ch for ch in phone if ch.isdigit())) < 9:
            await self._answer_callback(session, token, cb_id, "Buyurtma ma'lumotlari to'liq emas.")
            await self._send_message(
                session, token, chat_id,
                "⚠️ Buyurtma ma'lumotlari to'liq emas. Mahsulot kartochkasidan qayta boshlang.",
                business_connection_id=business_connection_id,
            )
            return
        live_uzs = self._resolve_price_uzs(product)
        total_uzs = live_uzs * qty
        price_usd = float(product.get("price_usd") or 0)
        customer_name = (
            f"{user.get('first_name', '')} {user.get('last_name', '')}".strip()
            or str(draft.get("customer_name") or "Telegram Mijoz")
        )
        username = str(user.get("username") or draft.get("username") or "")
        order = self.storage.create_order(
            {
                "customer_name": customer_name,
                "tg_user_id": str(user.get("id") or draft.get("tg_user_id") or chat_id),
                "tg_username": username,
                "phone": phone,
                "items": [
                    {
                        "id": product["product_id"],
                        "name": product["display_name"],
                        "category": product["category"],
                        "qty": qty,
                        "price_uzs": live_uzs,
                        "price_usd": price_usd,
                    }
                ],
                "total_uzs": total_uzs,
                "total_usd": price_usd * qty,
                "usd_rate": self.store.usd_rate,
                "markup_percent": self.store.markup_percent,
                "include_assembly": False,
            }
        )
        order_no = str(order.get("order_no") or "")
        self._mark_order_state(token_str, draft, "confirmed", order_no)
        self._order_flows.pop(chat_id, None)
        await self._answer_callback(session, token, cb_id, f"Buyurtma qabul qilindi: #{order_no}")
        await self._send_message(
            session, token, chat_id,
            (
                f"✅ Buyurtmangiz qabul qilindi! (#{order_no})\n\n"
                f"• Mahsulot: {product['display_name']}\n"
                f"• Miqdor: {qty} dona\n"
                f"• Jami: {format_int(total_uzs)} so'm\n"
                f"• Telefon: {phone}\n\n"
                "Menejerimiz tez orada bog'lanadi.\n\nDELCOM"
            ),
            business_connection_id=business_connection_id,
        )
        if self.notify_admin_cb:
            try:
                await self.notify_admin_cb(
                    f"🛒 YANGI BUYURTMA #{order_no} (Bot API)\n"
                    f"👤 {customer_name} (@{username})\n"
                    f"📞 {phone}\n"
                    f"📦 {product['display_name']} x {qty} — {format_int(total_uzs)} so'm"
                )
            except Exception as exc:
                logger.debug("Admin notify skipped: %s", type(exc).__name__)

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

    async def _download_file_bytes(
        self,
        session: aiohttp.ClientSession,
        token: str,
        file_id: str,
        max_bytes: int = MAX_VOICE_BYTES,
    ) -> Optional[bytes]:
        """Download a Telegram file into memory; no temporary file is created."""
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
                    logger.warning("Telegram file download returned HTTP %s", resp.status)
                    return None
                raw = await resp.read()
                if not raw or len(raw) > max_bytes:
                    return None
                return raw
        except Exception as exc:
            # Do not include the URL in logs: it contains the bot token.
            logger.warning("Telegram file download error: %s", type(exc).__name__)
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
    def _extract_voice_file(msg: Dict[str, Any]) -> Optional[Tuple[str, str]]:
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

    async def _transcribe_voice(
        self,
        session: aiohttp.ClientSession,
        token: str,
        msg: Dict[str, Any],
    ) -> Dict[str, Any]:
        info = self._extract_voice_file(msg)
        if not info:
            return {"ok": False, "error": "Ovozli xabar fayli topilmadi.", "text": "", "backend": "none"}
        file_id, filename = info
        if self.voice_engine is None:
            return {
                "ok": False,
                "error": "Ovozli xabarni matnga o'girish moduli sozlanmagan. Iltimos, so'rovingizni matn shaklida yuboring.",
                "text": "",
                "backend": "unavailable",
            }
        audio_bytes = await self._download_voice_audio(session, token, file_id, preferred_name=filename)
        if not audio_bytes:
            return {
                "ok": False,
                "error": "Ovozli xabarni yuklab bo'lmadi. Iltimos, qayta urinib ko'ring.",
                "text": "",
                "backend": "download_failed",
            }
        try:
            return await self.voice_engine.transcribe_bytes(audio_bytes, filename=filename)
        except Exception as exc:
            logger.warning("Voice transcription error: %s", type(exc).__name__)
            return {
                "ok": False,
                "error": "Ovozli xabarni matnga o'g'irishda xato yuz berdi. Iltimos, matn shaklida yuboring.",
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
        kb = build_product_inline_keyboard(pid, product.get("display_name") or "", self.cards_db)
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
        chat = msg.get("chat") or {}
        chat_id = int(chat.get("id") or 0)
        user = cb.get("from") or {}
        if not chat_id or ":" not in data:
            return
        if chat.get("type") and chat.get("type") != "private":
            return
        if self._is_duplicate_callback(cb_id):
            logger.debug("Duplicate callback ignored")
            return

        business_connection_id = str(cb.get("business_connection_id") or msg.get("business_connection_id") or "").strip() or None

        # Guard callbacks at the same level as messages: global OFF, disabled personal chat, and disabled Business never act.
        if not self._is_chat_allowed(chat_id, int(user.get("id") or 0), business_connection_id or ""):
            logger.debug("Skipping callback chat=%s (disabled chat/business or auto_reply OFF)", chat_id)
            await self._answer_callback(session, token, cb_id)
            return
        if business_connection_id:
            if not await self._ensure_business_connection(session, token, business_connection_id):
                logger.info("Skipping Business callback chat=%s: connection disabled/unavailable", chat_id)
                await self._answer_callback(session, token, cb_id)
                return
            tracked = _BUSINESS_CHATS.get(chat_id)
            if tracked and tracked.get("connection_id") != business_connection_id:
                logger.warning("Business callback chat scope mismatch chat=%s", chat_id)
                await self._answer_callback(session, token, cb_id)
                return
            conn = get_business_connection_state(business_connection_id) or {}
            if conn.get("user_id") and int(user.get("id") or 0) == int(conn["user_id"]):
                return
            mark_business_chat(business_connection_id, chat_id)

        action, value = data.split(":", 1)
        if action in ("oc", "ox"):
            await self._handle_order_callback(
                session, token, cb_id, chat_id, user, business_connection_id, action, value
            )
            return

        pid = resolve_callback_product_id(value, self.cards_db)
        if not pid:
            await self._answer_callback(session, token, cb_id, "Mahsulot topilmadi.")
            await self._send_message(
                session, token, chat_id, "⚠️ Mahsulot bazadan topilmadi.",
                business_connection_id=business_connection_id,
            )
            return
        prod = self.cards_db.get_by_id(pid)
        await self._answer_callback(session, token, cb_id)
        if not prod:
            await self._send_message(
                session, token, chat_id, "⚠️ Mahsulot bazadan topilmadi.",
                business_connection_id=business_connection_id,
            )
            return

        live_uzs = self._resolve_price_uzs(prod)
        sid = f"bot:{chat_id}"
        if action == "pick":
            caption = format_product_caption(prod, live_price_uzs=live_uzs)
            if hasattr(self.search_engine, "last_product"):
                self.search_engine.last_product[sid] = pid
            await self.send_product_card(session, token, chat_id, prod, caption, business_connection_id=business_connection_id)
        elif action == "specs":
            await self._send_message(
                session, token, chat_id, format_full_specs_message(prod, live_uzs),
                business_connection_id=business_connection_id,
            )
        elif action == "analog":
            analogs = self.cards_db.get_analogs(pid, limit=5) if hasattr(self.cards_db, "get_analogs") else []
            kb = build_disambiguation_keyboard(analogs, self.cards_db) if analogs else None
            if analogs and hasattr(self.search_engine, "pending_choices"):
                self.search_engine.pending_choices[sid] = [a["product_id"] for a in analogs]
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
            await self._start_order_flow(
                session, token, chat_id, user, business_connection_id, prod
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
        if chat.get("type") and chat.get("type") != "private":
            return
        chat_id = int(chat.get("id") or 0)
        user = msg.get("from") or {}
        if not chat_id:
            return
        if user.get("is_bot"):
            return
        sender_id = int(user.get("id") or 0)
        business_connection_id = str(msg.get("business_connection_id") or "").strip() or None

        # Strict guard before downloading audio / calling STT: global OFF, per-chat disabled,
        # disabled Business connection, and Business owner self-messages are never processed.
        if not self._is_chat_allowed(chat_id, sender_id, business_connection_id or ""):
            logger.debug("Skipping Bot API message chat=%s (disabled chat/business or owner msg)", chat_id)
            return
        if self._is_duplicate_message(business_connection_id, chat_id, msg.get("message_id")):
            logger.debug("Duplicate Telegram message ignored chat=%s", chat_id)
            return

        # Business routing only works for a verified enabled connection with can_reply;
        # disabled/excluded chats are never routed and never answered.
        if business_connection_id:
            if not await self._ensure_business_connection(session, token, business_connection_id):
                logger.info("Skipping Bot API business message chat=%s: connection disabled/unavailable", chat_id)
                return
            tracked = _BUSINESS_CHATS.get(chat_id)
            if tracked and tracked.get("connection_id") != business_connection_id:
                logger.warning("Business message chat scope mismatch chat=%s", chat_id)
                return
            conn = get_business_connection_state(business_connection_id) or {}
            if conn.get("user_id") and sender_id == int(conn["user_id"]):
                return
            claim_business_message(business_connection_id, chat_id, msg.get("message_id"))

        text = str(msg.get("text") or msg.get("caption") or "").strip()
        voice_info = self._extract_voice_file(msg)
        if voice_info and not text:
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
                "Bot API %s voice transcribed chat=%s via %s (lang=%s, chars=%d, business=%s)",
                "business" if (is_business or business_connection_id) else "dm",
                chat_id,
                tr.get("backend"),
                tr.get("language") or "auto",
                len(text),
                bool(business_connection_id),
            )

        if not text:
            return
        # Never allow voice/stranger messages to execute admin dot-commands
        if text.startswith("."):
            return

        if text.startswith("/start") and not is_business and not business_connection_id:
            self._order_flows.pop(chat_id, None)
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

        # Active order conversation: quantity -> contact -> explicit confirmation button.
        if chat_id in self._order_flows:
            await self._handle_order_flow_text(
                session, token, chat_id, business_connection_id, text
            )
            return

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
                reply_markup=build_disambiguation_keyboard(zt.candidates, self.cards_db),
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

        if zt.mode == "action_reply" and getattr(zt, "action_type", "") == "order" and getattr(zt, "product", None):
            await self._start_order_flow(
                session, token, chat_id, user, business_connection_id, zt.product
            )
            return

        if zt.mode == "action_reply" and zt.text_reply:
            kb = None
            if getattr(zt, "action_type", "") == "analog" and getattr(zt, "candidates", None):
                kb = build_disambiguation_keyboard(zt.candidates, self.cards_db)
            await self._send_message(
                session, token, chat_id, zt.text_reply,
                business_connection_id=business_connection_id,
                reply_markup=kb,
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
                reply_pid = self._resolve_single_product_id(res, sid)
                kb = None
                if reply_pid and hasattr(self.cards_db, "get_by_id"):
                    reply_prod = self.cards_db.get_by_id(reply_pid)
                    if reply_prod:
                        kb = build_product_inline_keyboard(
                            reply_pid, reply_prod.get("display_name") or "", self.cards_db
                        )
                        if hasattr(self.search_engine, "last_product"):
                            self.search_engine.last_product[sid] = reply_pid
                await self._send_message(
                    session, token, chat_id, str(res["reply"])[:4096],
                    business_connection_id=business_connection_id,
                    reply_markup=kb,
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
                        result = me.get("result") or {}
                        self.bot_username = result.get("username") or ""
                        if "can_connect_to_business" in result:
                            self._can_connect_to_business = bool(result.get("can_connect_to_business"))
                        logger.info("Interactive Telegram Bot API listener LIVE: @%s", self.bot_username)
                    else:
                        self.active = False
                        logger.warning("Bot API getMe failed; check TG_BOT_TOKEN and network")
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
                            if self._is_duplicate_update(upd.get("update_id")):
                                logger.debug("Duplicate Telegram update ignored")
                                continue
                            if "business_connection" in upd:
                                self._handle_business_connection_update(
                                    upd.get("business_connection") if isinstance(upd.get("business_connection"), dict) else upd["business_connection"]
                                )
                            if "callback_query" in upd:
                                await self._handle_callback(session, token, upd["callback_query"])
                            elif "message" in upd:
                                await self._handle_message(session, token, upd["message"], is_business=False)
                            elif "business_message" in upd:
                                await self._handle_message(session, token, upd["business_message"], is_business=True)
                    else:
                        await asyncio.sleep(5)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("Bot API poll error: %s", exc)
                    await asyncio.sleep(5)
