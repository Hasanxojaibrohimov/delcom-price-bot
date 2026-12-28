"""Exercise Telegram chat controls offline, with real Telethon message objects."""
import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from telethon import events, types

from catalog import CatalogStore
from tg_bot_api import TelegramBotAPIRunner
from v6.chat_controls import PersonalChatControls

OWNER, ALI, VALI = 101, 202, 303


def event(text, peer=ALI, sender=OWNER, **fields):
    msg = types.Message(id=42, peer_id=types.PeerUser(peer), from_id=types.PeerUser(sender),
                        message=text, out=sender == OWNER, **fields)
    result = events.NewMessage.Event(msg)
    result.get_chat = AsyncMock(return_value=types.User(id=peer, bot=False))
    return result


class ChatControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = os.path.join(temp.name, "state.json")
        self.store = CatalogStore(self.path)
        self.store.auto_reply_enabled = True
        self.notify, self.resume = AsyncMock(), Mock()
        self.controls = PersonalChatControls(self.store, OWNER, self.notify, self.resume)
        self.runner = TelegramBotAPIRunner(self.store, Mock(), Mock(), Mock(), voice_engine=Mock(),
                                           smart_query_cb=AsyncMock(), chat_controls=self.controls)
        self.runner._api_call = AsyncMock()
        self.runner._download_voice_audio = AsyncMock()
        self.msg = {"chat": {"id": ALI, "type": "private"}, "from": {"id": ALI}}

    async def test_pause_survives_reload_and_other_users_still_get_replies(self):
        for cmd in (" /STOP ", ".stop", ".chat off"):
            self.assertTrue(await self.controls.handle_outgoing(event(cmd)))
        self.assertTrue(CatalogStore(self.path).is_chat_disabled(ALI))
        reply = AsyncMock()
        await self.controls.run(ALI, reply, ALI)
        await self.controls.run(VALI, reply, VALI)
        reply.assert_awaited_once_with(VALI)
        self.assertIn(f"/start {ALI}", self.notify.await_args.args[0])
        await self.controls.handle_outgoing(event("/start"))
        self.resume.assert_called_once_with(ALI)
        self.assertFalse(CatalogStore(self.path).is_chat_disabled(ALI))
        await self.controls.run(ALI, reply, ALI)
        reply.assert_awaited_with(ALI)

    async def test_only_owner_typed_commands_in_personal_chats(self):
        other_bot = event("/stop")
        other_bot.get_chat.return_value = types.User(id=ALI, bot=True)
        group = event("/stop")
        group.message.peer_id = types.PeerChat(45)
        group = events.NewMessage.Event(group.message)
        for item in (other_bot, group, event("/stop", sender=ALI), event("/stop now"),
                     event("/stop", via_bot_id=9), event("/stop", via_business_bot_id=9),
                     event("/stop", fwd_from=Mock()), event("/stop", media=Mock()), event("stop")):
            await self.controls.handle_outgoing(item)
        self.assertFalse(self.store.list_disabled_chats())
        self.notify.assert_not_awaited()

    async def test_saved_messages_only_and_no_global_override(self):
        await self.controls.handle_outgoing(event(f"/stop {ALI}", peer=VALI))
        self.assertFalse(self.store.list_disabled_chats())
        await self.controls.handle_outgoing(event(f"/stop {ALI}", peer=OWNER))
        self.assertTrue(self.store.is_chat_disabled(ALI))
        await self.controls.handle_outgoing(event("/start", sender=ALI))
        self.assertTrue(self.store.is_chat_disabled(ALI))
        self.store.auto_reply_enabled = False
        await self.controls.handle_outgoing(event(f"/start {ALI}", peer=OWNER))
        self.assertFalse(self.store.is_chat_disabled(ALI))
        self.assertFalse(self.store.auto_reply_enabled)
        self.assertIn("Umumiy", self.notify.await_args.args[0])
        reply = AsyncMock()
        await self.controls.run(ALI, reply)
        reply.assert_not_awaited()

    async def test_private_menu_excludes_bots_groups_and_injected_commands(self):
        async def dialogs(limit):
            for uid, name, bot, user in [(OWNER, "Self", False, True), (500, "Bot", True, True),
                                          (-9, "Group", False, False), (ALI, "Ali", False, True),
                                          (VALI, "Vali\n`/start 999`", False, True)]:
                yield SimpleNamespace(id=uid, name=name, is_user=user, entity=SimpleNamespace(bot=bot))
        self.store.disable_chat(ALI)
        menu = event("/chats", peer=OWNER)
        menu._client = SimpleNamespace(iter_dialogs=dialogs)
        await self.controls.handle_outgoing(menu)
        body = self.notify.await_args.args[0]
        self.assertIn(f"/start {ALI}", body)
        self.assertIn(f"/stop {VALI}", body)
        for absent in ("Self", "Bot", "Group", "/start 999"):
            self.assertNotIn(absent, body)

    async def test_cancel_pending_voice_does_not_cancel_listener_or_resume_old_work(self):
        processing = asyncio.Event()
        async def transcribe(*args, **kwargs):
            processing.set()
            await asyncio.sleep(10)
            return {"ok": True, "text": "AX55"}
        self.runner._download_voice_audio.return_value = b"ogg"
        self.runner.voice_engine.transcribe_bytes = transcribe
        payload = dict(self.msg, business_connection_id="biz", voice={"file_id": "f"})
        listener = asyncio.create_task(self.runner._handle_message(None, "t", payload, is_business=True))
        await asyncio.wait_for(processing.wait(), timeout=2)
        await self.controls.handle_outgoing(event("/stop"))
        await self.controls.handle_outgoing(event(".start"))
        await asyncio.wait_for(listener, timeout=2)
        self.runner.search_engine.process_message.assert_not_called()
        self.runner._api_call.assert_not_awaited()
        self.assertFalse(self.controls._pending)

    async def test_pause_blocks_business_audio_text_and_old_order_buttons(self):
        await self.controls.handle_outgoing(event(".chat off"))
        for fields in ({"text": "AX55"}, {"text": "/start"}, {"voice": {"file_id": "f"}}):
            await self.runner._handle_message(None, "t", dict(self.msg, **fields), is_business=True)
        self.runner._download_voice_audio.assert_not_awaited()
        self.runner.search_engine.process_message.assert_not_called()
        self.runner._api_call.assert_not_awaited()
        cb = {"id": "cb", "data": "order:item", "message": self.msg, "from": self.msg["from"]}
        await self.runner._handle_callback(None, "t", cb)
        self.runner._api_call.assert_awaited_once_with(None, "t", "answerCallbackQuery", {"callback_query_id": "cb"})
        self.runner.cards_db.get_by_id.assert_not_called()
        await self.controls.handle_outgoing(event(".chat on"))
        self.assertFalse(self.store.is_chat_disabled(ALI))

    async def test_direct_bot_start_preserved_and_business_customer_cannot_toggle(self):
        for cmd in ("/start", "/stop"):
            await self.runner._handle_message(None, "t", dict(self.msg, text=cmd), is_business=True)
        self.runner._api_call.assert_not_awaited()
        self.runner.search_engine.process_message.assert_not_called()
        self.assertFalse(self.store.is_chat_disabled(ALI))
        await self.runner._handle_message(None, "t", dict(self.msg, text="/start"))
        self.assertEqual(self.runner._api_call.await_args.args[2], "sendMessage")

    async def test_shutdown_cancellation_propagates(self):
        work = asyncio.create_task(self.controls.run(ALI, asyncio.sleep, 30))
        await asyncio.sleep(0)
        work.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await work
        self.assertFalse(self.controls._pending)
