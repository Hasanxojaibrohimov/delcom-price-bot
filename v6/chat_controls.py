"""Owner-only controls for the Telethon account and its personal replies."""
from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict
from typing import Any, Awaitable, Callable

from catalog import CatalogStore

logger = logging.getLogger(__name__)
_COMMANDS = {
    "/stop": False, ".stop": False, ".chat off": False,
    "/start": True, ".start": True, ".chat on": True,
}


def is_chat_command(text: str) -> bool:
    return text.strip().lower() in _COMMANDS


class PersonalChatControls:
    def __init__(self, store: CatalogStore, owner_id: int, notify: Callable[[str], Awaitable[Any]],
                 on_resume: Callable[[int], None]) -> None:
        self.store = store
        self.owner_id = owner_id
        self.notify = notify
        self.on_resume = on_resume
        self._pending: dict[int, set[asyncio.Task]] = defaultdict(set)

    async def run(self, chat_id: int, handler: Callable, *args: Any, **kwargs: Any) -> None:
        """Isolate work so pausing one chat never cancels a listener or the polling loop."""
        if not self.store.auto_reply_enabled or self.store.is_chat_disabled(chat_id):
            return
        work = asyncio.create_task(handler(*args, **kwargs))
        pending = self._pending[chat_id]
        pending.add(work)
        try:
            await work
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
        finally:
            pending.discard(work)
            if not pending:
                del self._pending[chat_id]

    async def _set(self, chat_id: int, enabled: bool) -> None:
        if chat_id <= 0 or chat_id == self.owner_id:
            await self.notify("⚠️ Shaxsiy chatni tanlang. Ro‘yxat uchun /chats yozing.")
            return
        if not enabled:
            for work in self._pending.get(chat_id, ()):
                work.cancel()

        try:
            if enabled:
                self.store.enable_chat(chat_id)
                self.on_resume(chat_id)
            else:
                self.store.disable_chat(chat_id)
        except Exception:
            # Keep the chat quiet even if storage is unavailable.
            logger.exception("Could not persist personal chat setting")
            self.store.disable_chat(chat_id, persist=False)
            await self.notify(f"⚠️ {chat_id} uchun sozlama saqlanmadi. Hozircha avtojavob to‘xtatildi.")
            return

        if not enabled:
            result = f"⏸️ {chat_id} chatida avtojavob to‘xtadi.\nQayta yoqish uchun `/start {chat_id}`"
        elif not self.store.auto_reply_enabled:
            result = f"ℹ️ {chat_id} uchun cheklov olindi. Umumiy avtojavob hali o‘chiq."
        else:
            result = f"✅ {chat_id} chatida avtojavob yoqildi.\nTo‘xtatish uchun `/stop {chat_id}`"
        await self.notify(result)

    async def _menu(self, client: Any) -> None:
        lines = ["🔐 Shaxsiy chatlar", "Kerakli buyruqni nusxalab, shu yerga yuboring."]
        if not self.store.auto_reply_enabled:
            lines.append("⚠️ Umumiy avtojavob o‘chiq.")
        rows = []
        try:
            async for dialog in client.iter_dialogs(limit=80):
                user = dialog.entity
                if (not dialog.is_user or dialog.id in (self.owner_id, 777000)
                        or getattr(user, "bot", False) or getattr(user, "deleted", False)):
                    continue
                # Names are untrusted Telegram input. Do not let them create commands or Markdown.
                name = re.sub(r"[^\w .'’‘-]", "", dialog.name or "")[:42].strip() or str(dialog.id)
                paused = self.store.is_chat_disabled(dialog.id)
                icon, command = ("⏸️", "start") if paused else ("🟢", "stop")
                rows.append(f"{icon} {name}  `/{command} {dialog.id}`")
                if len(rows) >= 15:
                    break
        except Exception:
            logger.exception("Could not list personal chats")
            lines.append("⚠️ Chatlar ro‘yxatini to‘liq o‘qib bo‘lmadi.")
        lines.extend(rows or ["So‘nggi suhbatlarda shaxsiy chat topilmadi."])
        lines.append("To‘xtatilgan chatlar ro‘yxati uchun `.chats` yozing.")
        await self.notify("\n".join(lines))

    async def handle_outgoing(self, event: Any) -> bool:
        """Called only from NewMessage(outgoing=True). Never interpret captions or forwarded text."""
        msg = event.message
        if (not event.is_private or not msg.out or event.sender_id != self.owner_id
                or msg.fwd_from or msg.media or msg.via_bot_id or getattr(msg, "via_business_bot_id", None)):
            return False
        text = (event.raw_text or "").strip().lower()
        if event.chat_id == self.owner_id:
            if text in ("/chats", "/stop", "/start"):
                await self._menu(event.client)
                return True
            match = re.fullmatch(r"(/stop|/start|\.chat off|\.chat on) +([1-9][0-9]{0,15})", text)
            if match:
                await self._set(int(match[2]), _COMMANDS[match[1]])
                return True
            if text.startswith(("/stop ", "/start ", ".chat off ", ".chat on ")):
                await self.notify("⚠️ Chat ID raqam bo‘lishi kerak. Ro‘yxat uchun /chats yozing.")
                return True
            return False

        if not is_chat_command(text):
            return False
        # /start also opens ordinary Telegram bots. Leave their conversations alone.
        try:
            peer = await event.get_chat()
        except Exception:
            logger.exception("Could not identify Telegram peer")
            peer = None
        if peer is None:
            await self.notify("⚠️ Chatni aniqlab bo‘lmadi. Sozlama o‘zgarmadi. /chats orqali tanlang.")
            return True
        if getattr(peer, "bot", False) or event.chat_id == 777000:
            return True
        await self._set(event.chat_id, _COMMANDS[text])
        return True
