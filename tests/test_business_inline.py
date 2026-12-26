"""
Telegram Business inline buttons, single reply transport, and guards tests (Issue #4).

Covers:
  - Real 2x2 inline keyboard on text/voice single-product replies, with and without image.
  - Legacy fallback reply gets buttons only for one confirmed product ID (never invents one).
  - Every callback works with business_connection_id preserved: order, specs, analog, share.
  - Order flow: quantity, phone/contact, explicit confirmation, duplicate-click protection.
  - Old callback_data (action:product_id) keeps working; callback_data is always <= 64 bytes.
  - Disabled Business connection, auto_reply OFF, chat scope mismatch, and duplicate updates.
  - Single reply transport: Bot API claims Business chat/message so Telethon skips it.
  - Safe /health diagnostics show missing Bot API / Business configuration without secrets.
  - Groq voice path remains intact.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot as bot_mod
import tg_bot_api
from catalog import CatalogStore, Product
from miniapp_db import MiniAppStorage
from product_cards_db import ProductCardsDB
from tg_bot_api import (
    TelegramBotAPIRunner,
    build_disambiguation_keyboard,
    build_product_inline_keyboard,
    encode_callback_data,
    resolve_callback_product_id,
)
from zero_token_search import ZeroTokenSearchEngine

BIZ = "biz-conn-1"
CHAT = 555
CUSTOMER = 777


def _product(sku, name, model, price):
    return Product(
        sku=sku,
        name=name,
        brand="Intel",
        model=model,
        params="Socket LGA1700",
        price=price,
        currency="USD",
        stock="Bor",
        source="Delcom",
        price_type="Opt",
        date="2026-12-25",
        source_url="",
    )


class _FakeVoice:
    def __init__(self, text):
        self.text = text
        self.calls = []

    async def transcribe_bytes(self, audio_bytes, filename="voice.ogg"):
        self.calls.append((len(audio_bytes), filename))
        return {"ok": True, "text": self.text, "backend": "groq_whisper-large-v3-turbo", "used_ai": True}


class _RecordingFormData:
    def __init__(self):
        self.fields = []

    def add_field(self, name, value, **kwargs):
        self.fields.append((name, value, kwargs))


class TestBusinessInlineButtons(unittest.TestCase):
    def setUp(self) -> None:
        tg_bot_api.reset_business_state()
        self.td = tempfile.TemporaryDirectory()
        self.store = CatalogStore(state_path=os.path.join(self.td.name, "state.json"))
        self.store.usd_rate = 12800.0
        self.store.markup_percent = 10.0
        self.store.currency_display = "uzs"
        self.products = [
            _product("D1", "Intel Core i7-12700F Processor", "i7-12700F", 250.0),
            _product("D2", "Intel Core i5-13400F Processor", "i5-13400F", 180.0),
        ]
        self.store.set_source_products("delcom", self.products, "2026-12-25")
        self.cards = ProductCardsDB(
            os.path.join(self.td.name, "cards.db"),
            os.path.join(self.td.name, "cards"),
        )
        self.cards.sync_from_catalog(self.store)
        self.search = ZeroTokenSearchEngine(self.store, self.cards, public_base_url="https://delcom.example")
        self.storage = MiniAppStorage(os.path.join(self.td.name, "miniapp.db"))
        self.voice = _FakeVoice("i7-12700F narxi qancha")
        self.smart_calls = []
        self.runner = TelegramBotAPIRunner(
            store=self.store,
            storage=self.storage,
            cards_db=self.cards,
            search_engine=self.search,
            public_base_url="https://delcom.example",
            voice_engine=self.voice,
            smart_query_cb=self._smart_cb,
        )
        self.calls = []
        self.conn_responses = {}
        self.fail_business_fetch = False

        async def fake_api(session, token, method, payload=None, form=None):
            self.calls.append({"method": method, "payload": payload or {}, "form": form})
            if method == "getBusinessConnection":
                if self.fail_business_fetch:
                    return None
                cid = (payload or {}).get("business_connection_id")
                return {
                    "ok": True,
                    "result": self.conn_responses.get(
                        cid,
                        {
                            "id": cid,
                            "is_enabled": True,
                            "rights": {"can_reply": True},
                            "user": {"id": 1},
                        },
                    ),
                }
            return {"ok": True, "result": {"message_id": len(self.calls)}}

        async def fake_download(session, token, file_id, preferred_name="voice.ogg"):
            return b"OggS-fake-audio"

        self.runner._api_call = fake_api
        self.runner._download_voice_audio = fake_download

    def tearDown(self) -> None:
        self.td.cleanup()
        tg_bot_api.reset_business_state()

    async def _smart_cb(self, text, **kwargs):
        self.smart_calls.append((text, kwargs))
        return {"should_reply": True, "reply": "Catalog javobi: 3 520 000 so'm"}

    def _msg(self, text="", msg_id=1, business=BIZ, chat_id=CHAT, voice=False):
        msg = {
            "message_id": msg_id,
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": CUSTOMER, "first_name": "Mijoz", "username": "mijoz", "is_bot": False},
        }
        if business:
            msg["business_connection_id"] = business
        if voice:
            msg["voice"] = {"file_id": "VOICE_1", "mime_type": "audio/ogg", "duration": 3}
        else:
            msg["text"] = text
        return msg

    def _cb(self, data, cb_id="cb-1", business=BIZ, chat_id=CHAT, user_id=CUSTOMER):
        cb = {
            "id": cb_id,
            "data": data,
            "from": {"id": user_id, "first_name": "Mijoz", "username": "mijoz"},
            "message": {"message_id": 99, "chat": {"id": chat_id, "type": "private"}},
        }
        if business:
            cb["business_connection_id"] = business
        return cb

    def _sent(self, method="sendMessage"):
        return [c for c in self.calls if c["method"] == method]

    def _assert_four_buttons(self, markup, product_id):
        rows = markup["inline_keyboard"]
        self.assertEqual(len(rows), 2)
        self.assertEqual([len(r) for r in rows], [2, 2])
        labels = [[b["text"] for b in row] for row in rows]
        self.assertEqual(
            labels,
            [
                ["🛒 Buyurtma berish", "📋 To‘liq parametrlar"],
                ["🔄 Analoglari", "📤 Ulashish"],
            ],
        )
        expected_actions = [["order", "specs"], ["analog", "share"]]
        for r_idx, row in enumerate(rows):
            for b_idx, button in enumerate(row):
                data = button["callback_data"]
                self.assertLessEqual(len(data.encode("utf-8")), 64)
                self.assertTrue(data.startswith(expected_actions[r_idx][b_idx] + ":"))
                self.assertEqual(resolve_callback_product_id(data.split(":", 1)[1], self.cards), product_id)

    def _pid(self):
        row = self.cards.get_by_canonical_key(self.cards.list_all_for_search()[0]["canonical_key"])
        return row["product_id"]

    def _i7_pid(self):
        for row in self.cards.list_all_for_search():
            if "12700F" in row["display_name"]:
                return row["product_id"]
        self.fail("i7 product missing")

    # 1. Text & voice single product: 2x2 inline keyboard without image
    def test_text_single_product_business_reply_has_four_inline_buttons(self):
        asyncio.run(self.runner._handle_message(object(), "123:TEST", self._msg("i7-12700F narxi", msg_id=1)))
        sends = self._sent()
        self.assertEqual(len(sends), 1)
        payload = sends[0]["payload"]
        self.assertEqual(payload["business_connection_id"], BIZ)
        self.assertIn("so'm", payload["text"])
        self.assertNotIn("$", payload["text"])
        self.assertIn("Buyurtma berish", json.dumps(payload, ensure_ascii=False))
        self._assert_four_buttons(payload["reply_markup"], self._i7_pid())

    def test_voice_single_product_business_reply_has_four_inline_buttons(self):
        asyncio.run(self.runner._handle_message(object(), "123:TEST", self._msg(msg_id=2, voice=True)))
        self.assertEqual(len(self.voice.calls), 1)
        sends = self._sent()
        self.assertEqual(len(sends), 1)
        payload = sends[0]["payload"]
        self.assertEqual(payload["business_connection_id"], BIZ)
        self.assertIn("i7-12700F", payload["text"])
        self._assert_four_buttons(payload["reply_markup"], self._i7_pid())

    def test_single_product_with_verified_image_keeps_inline_buttons(self):
        pid = self._i7_pid()
        card_path = os.path.join(self.cards.cards_dir, f"{pid}.jpg")
        with open(card_path, "wb") as f:
            f.write(b"\xff\xd8\xff\xd9")
        self.cards.save_verified_card(
            pid, "https://example.com/i7.jpg", "trusted_page", "sha_i7_unique",
            card_path, "card_sha_i7", 4, 0.95,
        )
        with patch.object(tg_bot_api.aiohttp, "FormData", _RecordingFormData):
            asyncio.run(self.runner._handle_message(object(), "123:TEST", self._msg("i7-12700F narxi", msg_id=3)))
        photos = self._sent("sendPhoto")
        self.assertEqual(len(photos), 1)
        fields = {name: value for name, value, _kw in photos[0]["form"].fields}
        self.assertEqual(fields["business_connection_id"], BIZ)
        self.assertEqual(fields["chat_id"], str(CHAT))
        markup = json.loads(fields["reply_markup"])
        self._assert_four_buttons(markup, pid)

    # 2. Legacy fallback: buttons only when one confirmed product ID exists
    def test_legacy_fallback_single_product_gets_buttons(self):
        self.search.process_message = lambda *a, **k: SimpleNamespace(
            mode="delegate_legacy", product=None, candidates=[], album_products=[],
            caption="", text_reply="", include_price_in_image=False, action_type="",
        )
        i7 = self.products[0]
        self.store.chat_sessions[f"bot:{CHAT}"] = [(1, i7)]
        async def legacy_single_cb(text, **kwargs):
            return {"should_reply": True, "reply": "Intel Core i7-12700F — 3 520 000 so'm", "matches_count": 1}
        self.runner.smart_query_cb = legacy_single_cb
        asyncio.run(self.runner._handle_message(object(), "123:TEST", self._msg("i7-12700F narxi", msg_id=4)))
        sends = self._sent()
        self.assertEqual(len(sends), 1)
        payload = sends[0]["payload"]
        self.assertEqual(payload["business_connection_id"], BIZ)
        self.assertEqual(payload["reply_markup"]["inline_keyboard"][0][0]["text"], "🛒 Buyurtma berish")
        self._assert_four_buttons(payload["reply_markup"], self._i7_pid())

    def test_legacy_fallback_without_product_id_does_not_invent_buttons(self):
        self.search.process_message = lambda *a, **k: SimpleNamespace(
            mode="delegate_legacy", product=None, candidates=[], album_products=[],
            caption="", text_reply="", include_price_in_image=False, action_type="",
        )
        async def no_match_cb(text, **kwargs):
            return {"should_reply": True, "reply": "Topilmadi, lekin muqobillar bor: 1 000 000 so'm", "not_found": True, "matches_count": 0}
        self.runner.smart_query_cb = no_match_cb
        asyncio.run(self.runner._handle_message(object(), "123:TEST", self._msg("noma'lum model", msg_id=5)))
        sends = self._sent()
        self.assertEqual(len(sends), 1)
        self.assertIsNone(sends[0]["payload"].get("reply_markup"))

    # 3. Product callbacks: old format still resolves to its own product
    def test_specs_analog_share_callbacks_use_business_connection(self):
        pid = self._i7_pid()
        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(f"specs:{pid}", cb_id="cb-specs")))
        specs_payload = self._sent()[-1]["payload"]
        self.assertEqual(specs_payload["business_connection_id"], BIZ)
        self.assertIn("To'liq parametrlar", specs_payload["text"])
        self.assertIn("i7-12700F", specs_payload["text"])
        self.assertIn("so'm", specs_payload["text"])

        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(f"analog:{pid}", cb_id="cb-analog")))
        analog_payload = self._sent()[-1]["payload"]
        self.assertEqual(analog_payload["business_connection_id"], BIZ)
        self.assertIn("i5-13400F", analog_payload["text"])
        pick_buttons = analog_payload["reply_markup"]["inline_keyboard"]
        self.assertEqual(len(pick_buttons), 1)
        pick_pid = resolve_callback_product_id(pick_buttons[0][0]["callback_data"].split(":", 1)[1], self.cards)
        self.assertEqual(pick_pid, next(r["product_id"] for r in self.cards.list_all_for_search() if "13400F" in r["display_name"]))

        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(pick_buttons[0][0]["callback_data"], cb_id="cb-pick")))
        pick_payload = self._sent()[-1]["payload"]
        self.assertEqual(pick_payload["business_connection_id"], BIZ)
        self.assertIn("i5-13400F", pick_payload["text"])
        self._assert_four_buttons(pick_payload["reply_markup"], pick_pid)

        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(f"share:{pid}", cb_id="cb-share")))
        share_payload = self._sent()[-1]["payload"]
        self.assertEqual(share_payload["business_connection_id"], BIZ)
        self.assertIn("Ulashish uchun tayyor ma'lumot", share_payload["text"])
        self.assertIn("so'm", share_payload["text"])

    def test_long_product_id_callback_data_stays_within_64_bytes(self):
        class TokenDB:
            def __init__(self):
                self.tokens = {}

            def save_callback_token(self, token, pid):
                self.tokens[token] = pid

            def resolve_callback_token(self, token):
                return self.tokens.get(token, "")

        db = TokenDB()
        long_pid = "card_" + "a" * 90
        kb = build_product_inline_keyboard(long_pid, "Long Product", db)
        for row in kb["inline_keyboard"]:
            for button in row:
                data = button["callback_data"]
                self.assertLessEqual(len(data.encode("utf-8")), 64)
                self.assertEqual(
                    resolve_callback_product_id(data.split(":", 1)[1], db),
                    long_pid,
                )
        rows = build_disambiguation_keyboard(
            [{"display_name": "Very Long Model Name " * 3, "price_uzs": 1000000, "product_id": long_pid}], db
        )
        data = rows["inline_keyboard"][0][0]["callback_data"]
        self.assertLessEqual(len(data.encode("utf-8")), 64)
        self.assertEqual(resolve_callback_product_id(data.split(":", 1)[1], db), long_pid)

    # 4. Order flow: quantity, contact, confirmation, idempotency
    def test_order_flow_quantity_contact_confirm_and_duplicate_protection(self):
        pid = self._i7_pid()
        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(f"order:{pid}", cb_id="cb-order")))
        self.assertIn("Nechta dona", self._sent()[-1]["payload"]["text"])
        self.assertEqual(self._sent()[-1]["payload"]["business_connection_id"], BIZ)

        asyncio.run(self.runner._handle_message(object(), "123:TEST", self._msg("2", msg_id=10)))
        self.assertIn("Telefon", self._sent()[-1]["payload"]["text"])

        asyncio.run(self.runner._handle_message(object(), "123:TEST", self._msg("+998 90 123 45 67", msg_id=11)))
        confirm_payload = self._sent()[-1]["payload"]
        self.assertIn("Buyurtmani tasdiqlaysizmi", confirm_payload["text"])
        self.assertIn("2 dona", confirm_payload["text"])
        kb = confirm_payload["reply_markup"]
        confirm_data = kb["inline_keyboard"][0][0]["callback_data"]
        cancel_data = kb["inline_keyboard"][0][1]["callback_data"]
        self.assertTrue(confirm_data.startswith("oc:"))
        self.assertTrue(cancel_data.startswith("ox:"))
        self.assertLessEqual(len(confirm_data.encode("utf-8")), 64)

        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(confirm_data, cb_id="cb-confirm-1")))
        orders = self.storage.list_orders()
        self.assertEqual(len(orders), 1)
        order = orders[0]
        self.assertEqual(order["items"][0]["qty"], 2)
        self.assertEqual(order["items"][0]["price_uzs"] * 2, order["total_uzs"])
        self.assertIn("so'm", self._sent()[-1]["payload"]["text"])
        self.assertEqual(self._sent()[-1]["payload"]["business_connection_id"], BIZ)

        # Same callback id (duplicate update) -> no extra order/message
        before = len(self.calls)
        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(confirm_data, cb_id="cb-confirm-1")))
        self.assertEqual(len(self.calls), before)
        self.assertEqual(len(self.storage.list_orders()), 1)

        # New callback id pressing the old confirm button again -> still no duplicate order
        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(confirm_data, cb_id="cb-confirm-2")))
        self.assertEqual(len(self.storage.list_orders()), 1)
        self.assertIn("allaqachon qabul qilingan", self._sent()[-1]["payload"]["text"])

    def test_order_confirm_after_runner_restart_is_idempotent(self):
        pid = self._i7_pid()
        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(f"order:{pid}", cb_id="cb-order-restart")))
        asyncio.run(self.runner._handle_message(object(), "123:TEST", self._msg("1", msg_id=50)))
        asyncio.run(self.runner._handle_message(object(), "123:TEST", self._msg("+998 90 222 33 44", msg_id=51)))
        confirm_data = self._sent()[-1]["payload"]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        # Simulate a process restart: only the persisted draft remains.
        self.runner._order_flows.clear()
        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(confirm_data, cb_id="cb-restart-1")))
        self.assertEqual(len(self.storage.list_orders()), 1)
        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(confirm_data, cb_id="cb-restart-2")))
        self.assertEqual(len(self.storage.list_orders()), 1)
        self.assertIn("allaqachon qabul qilingan", self._sent()[-1]["payload"]["text"])

    def test_order_confirm_from_another_chat_is_rejected(self):
        pid = self._i7_pid()
        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(f"order:{pid}", cb_id="cb-order-2")))
        token_prefix = None
        asyncio.run(self.runner._handle_message(object(), "123:TEST", self._msg("1", msg_id=20)))
        asyncio.run(self.runner._handle_message(object(), "123:TEST", self._msg("+998 90 111 22 33", msg_id=21)))
        confirm_data = self._sent()[-1]["payload"]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        token_prefix = confirm_data
        asyncio.run(self.runner._handle_callback(
            object(), "123:TEST", self._cb(token_prefix, cb_id="cb-foreign", chat_id=999, user_id=888)
        ))
        self.assertEqual(len(self.storage.list_orders()), 0)
        self.assertIn("topilmadi", self._sent()[-1]["payload"]["text"])

    def test_normal_bot_private_chat_still_gets_inline_buttons(self):
        asyncio.run(self.runner._handle_message(
            object(), "123:TEST", self._msg("i7-12700F narxi", msg_id=60, business=None)
        ))
        sends = self._sent()
        self.assertEqual(len(sends), 1)
        payload = sends[0]["payload"]
        self.assertNotIn("business_connection_id", payload)
        self._assert_four_buttons(payload["reply_markup"], self._i7_pid())

    # 5. Guards: disabled Business, auto_reply OFF, connection fetch failure, chat scope, duplicate message
    def test_disabled_business_connection_blocks_message_and_callback(self):
        pid = self._i7_pid()
        tg_bot_api.record_business_connection(
            {"id": BIZ, "is_enabled": False, "rights": {"can_reply": False}, "user": {"id": 1}}
        )
        asyncio.run(self.runner._handle_message(object(), "123:TEST", self._msg("i7-12700F narxi", msg_id=30)))
        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(f"order:{pid}", cb_id="cb-disabled")))
        self.assertEqual(self._sent(), [])
        self.assertEqual(len(self.storage.list_orders()), 0)

    def test_auto_reply_off_blocks_business_message_and_callback(self):
        pid = self._i7_pid()
        self.store.auto_reply_enabled = False
        asyncio.run(self.runner._handle_message(object(), "123:TEST", self._msg("i7-12700F narxi", msg_id=31)))
        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(f"order:{pid}", cb_id="cb-off")))
        self.assertEqual(self._sent(), [])
        self.assertEqual(len(self.storage.list_orders()), 0)

    def test_business_connection_fetch_failure_fails_closed(self):
        pid = self._i7_pid()
        self.fail_business_fetch = True
        asyncio.run(self.runner._handle_message(object(), "123:TEST", self._msg("i7-12700F narxi", msg_id=32)))
        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(f"specs:{pid}", cb_id="cb-fail")))
        self.assertEqual(self._sent(), [])

    def test_business_chat_scope_mismatch_blocks_callback(self):
        pid = self._i7_pid()
        tg_bot_api.record_business_connection(
            {"id": "biz-A", "is_enabled": True, "rights": {"can_reply": True}, "user": {"id": 1}}
        )
        tg_bot_api.mark_business_chat("biz-A", CHAT)
        asyncio.run(self.runner._handle_callback(object(), "123:TEST", self._cb(f"specs:{pid}", cb_id="cb-scope", business="biz-B")))
        self.assertEqual(self._sent(), [])

    def test_duplicate_message_update_sends_only_once(self):
        msg = self._msg("i7-12700F narxi", msg_id=40)
        asyncio.run(self.runner._handle_message(object(), "123:TEST", msg))
        asyncio.run(self.runner._handle_message(object(), "123:TEST", msg))
        self.assertEqual(len(self._sent()), 1)

    # 6. Single reply transport shared with Telethon (bot.py)
    def test_bot_api_claim_prevents_telethon_duplicate_reply(self):
        tg_bot_api.record_business_connection(
            {"id": BIZ, "is_enabled": True, "rights": {"can_reply": True}, "user": {"id": 1}}
        )
        tg_bot_api.claim_business_message(BIZ, CHAT, 42)
        with patch.object(bot_mod, "BUSINESS_CLAIM_GRACE_SECONDS", 0):
            self.assertTrue(asyncio.run(bot_mod._business_bot_api_owns(CHAT, 42)))
            # Another unexcluded chat that Bot API did not claim stays on Telethon.
            self.assertFalse(asyncio.run(bot_mod._business_bot_api_owns(9999, 43)))
        tg_bot_api.record_business_connection(
            {"id": BIZ, "is_enabled": False, "rights": {"can_reply": False}, "user": {"id": 1}}
        )
        with patch.object(bot_mod, "BUSINESS_CLAIM_GRACE_SECONDS", 0):
            self.assertFalse(asyncio.run(bot_mod._business_bot_api_owns(CHAT, 42)))
        self.assertFalse(tg_bot_api.is_business_chat_managed(CHAT))

    # 7. Safe diagnostics (no token / no transcript in status)
    def test_status_shows_missing_config_without_leaking_token(self):
        with patch.dict(os.environ, {"TG_BOT_TOKEN": "", "BOT_TOKEN": ""}, clear=False):
            self.runner.storage = SimpleNamespace()
            status = self.runner.status()
        self.assertFalse(status["token_configured"])
        self.assertTrue(any("TG_BOT_TOKEN" in w for w in status["warnings"]))
        self.assertNotIn("123:TEST", json.dumps(status))

        with patch.dict(os.environ, {"TG_BOT_TOKEN": "123:SECRET-TOKEN"}, clear=False):
            self.runner.active = True
            self.runner.bot_username = "test_bot"
            self.runner._can_connect_to_business = False
            status2 = self.runner.status()
        self.assertNotIn("SECRET-TOKEN", json.dumps(status2))
        self.assertTrue(any("Business Mode" in w for w in status2["warnings"]))
        tg_bot_api.record_business_connection(
            {"id": BIZ, "is_enabled": True, "rights": {"can_reply": True}, "user": {"id": 1}}
        )
        status3 = self.runner.status()
        self.assertEqual(status3["enabled_business_connections"], 1)
        self.assertEqual(status3["single_reply_transport"], "bot_api_business")


if __name__ == "__main__":
    unittest.main()
