"""Automated tests for multilingual holiday greeting replies across all AIDelcom channels."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock

from catalog import CatalogStore, Product, match_holiday_greeting
from product_cards_db import ProductCardsDB
from tg_bot_api import TelegramBotAPIRunner
from zero_token_search import ZeroTokenSearchEngine


class TestHolidayGreetings(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.store = CatalogStore(state_path=os.path.join(self.tmpdir.name, "state.json"))
        self.store.usd_rate = 12500.0
        self.store.markup_percent = 10.0
        self.store.auto_reply_enabled = True
        self.store.set_source_products(
            "age_xlsx",
            [
                Product("GPU-5060", "Zotac 8GB GeForce RTX5060 TWIN EDGE", "Zotac", "RTX5060", "GDDR7", 380, "USD", "Bor", "Age Computers", "Opt", "2026-12-31", ""),
                Product("INT-12400F", "Intel Core i5-12400F LGA1700", "Intel", "i5-12400F", "6C/12T", 110, "USD", "Bor", "Delcom", "Opt", "2026-12-31", ""),
            ],
            "2026-12-31",
        )
        self.cards_db = ProductCardsDB(
            db_path=os.path.join(self.tmpdir.name, "cards.db"),
            cards_dir=os.path.join(self.tmpdir.name, "cards"),
        )
        self.zero_search = ZeroTokenSearchEngine(store=self.store, cards_db=self.cards_db)

    def test_uzbek_russian_english_new_year_and_holidays(self) -> None:
        cases = [
            ("Kirib kelayotgan Yangi yil bilan tabriklayman!", "new_year", "Yangi yil bilan"),
            ("Янги 2027 йилингиз билан муборак!", "new_year", "Yangi yil bilan"),
            ("С наступающим Новым годом! Желаю здоровья и счастья!", "new_year", "С Новым годом"),
            ("С Новым 2027 годом!", "new_year", "С Новым годом"),
            ("Happy New Year! Wishing you all the best!", "new_year", "Happy New Year"),
            ("Ramazon hayiti muborak bo'lsin!", "eid", "Hayit"),
            ("Juma muborak aka!", "juma", "Juma"),
            ("Navro'z ayyomingiz muborak!", "navroz", "Navro‘z"),
            ("8-mart bayramingiz bilan!", "march_8", "8-mart"),
            ("С 8 марта поздравляю!", "march_8", "8 Марта"),
            ("Bayramingiz bilan!", "holiday_general", "bayramingiz bilan"),
            ("С праздником!", "holiday_general", "с праздником"),
        ]
        for msg, expected_key, must_contain in cases:
            hit = match_holiday_greeting(msg)
            self.assertIsNotNone(hit, f"Expected holiday match for: {msg}")
            key, reply = hit
            self.assertEqual(key, expected_key, f"Wrong holiday key for: {msg}")
            self.assertIn(must_contain.lower(), reply.lower())

    def test_holiday_greeting_does_not_hijack_hardware_price_queries(self) -> None:
        mixed_queries = [
            "Yangi yilingiz bilan! RTX 5060 narxi qancha?",
            "С наступающим Новым годом! Нужен i5 12400f",
            "Bayramingiz bilan, 800$ ga kompyuter yigib bering",
            "Happy New Year! Do you have ASUS monitor?",
        ]
        for q in mixed_queries:
            self.assertIsNone(match_holiday_greeting(q), f"Must NOT intercept hardware query: {q}")

        res = self.store.handle_query("Yangi yilingiz bilan! RTX 5060 narxi qancha?")
        self.assertTrue(res["should_reply"])
        self.assertIn("RTX5060", res["reply"])

    def test_zero_token_search_and_catalog_store_reply_to_holiday(self) -> None:
        zt = self.zero_search.process_message("Kirib kelayotgan 2027-yil muborak bo'lsin! 🎄", session_id="dm:77")
        self.assertEqual(zt.mode, "action_reply")
        self.assertEqual(zt.action_type, "holiday_new_year")
        self.assertIn("Yangi yil bilan", zt.text_reply)

        cs = self.store.handle_query("С наступающим Новым годом!")
        self.assertTrue(cs["should_reply"])
        self.assertEqual(cs["reason"], "holiday_new_year")
        self.assertIn("с новым годом", cs["reply"].lower())

    async def test_telegram_business_bot_replies_and_respects_paused_chat(self) -> None:
        runner = TelegramBotAPIRunner(
            store=self.store,
            storage=Mock(),
            cards_db=self.cards_db,
            search_engine=self.zero_search,
        )
        runner._api_call = AsyncMock()
        msg = {
            "chat": {"id": 8801, "type": "private"},
            "from": {"id": 8801, "is_bot": False},
            "business_connection_id": "biz_ny",
            "text": "Yangi yilingiz bilan!",
        }
        await runner._handle_message(None, "tok", msg, is_business=True)
        runner._api_call.assert_awaited_once()
        payload = runner._api_call.await_args.args[3]
        self.assertEqual(payload["business_connection_id"], "biz_ny")
        self.assertIn("Yangi yil bilan", payload["text"])

        # Paused chat must stay silent even on holiday greetings
        self.store.disable_chat(8801)
        runner._api_call.reset_mock()
        await runner._handle_message(None, "tok", msg, is_business=True)
        runner._api_call.assert_not_awaited()

    def test_long_poetic_wishes_receive_matching_rich_replies(self) -> None:
        long_uz = (
            "Assalomu alaykum qadrli do'stim!\n"
            "Kirib kelayotgan Yangi 2027-yil barchamizga muborak bo'lsin!\n"
            "Xonadoningizga tinchlik, totuvlik, fayz-baraka va cheksiz quvonch tilayman.\n"
            "Oilangiz bilan doimo sog'-salomat, baxtli va omadli bo'lib yuring!"
        )
        short_key, short_reply = match_holiday_greeting("Yangi yilingiz bilan!")
        long_key, long_reply = match_holiday_greeting(long_uz)
        self.assertEqual(short_key, "new_year")
        self.assertEqual(long_key, "new_year")
        self.assertGreater(len(long_reply), len(short_reply) + 100)
        self.assertIn("Chiroyli va samimiy tilaklaringiz uchun katta rahmat", long_reply)

        long_ru = (
            "Дорогие друзья!\n"
            "От всей души поздравляю вас с наступающим Новым 2027 годом!\n"
            "Пусть в вашем доме всегда будет тепло, уют, здоровье, счастье и достаток.\n"
            "Желаю исполнения всех желаний и огромных успехов в работе!"
        )
        ru_key, ru_reply = match_holiday_greeting(long_ru)
        self.assertEqual(ru_key, "new_year")
        self.assertIn("Огромное спасибо за такие тёплые и искренние пожелания", ru_reply)

        # Very long forwarded wish (> 1600 chars) still gets a warm rich reply
        very_long_blessing = (
            "Qadrdonim, sizni chin qalbimdan tabriklayman! "
            "Sizga mustahkam sog'lik, baxt-saodat, tinchlik va baraka tilayman. "
            + ("Ezgu orzularingiz ushalsin, xonadoningiz fayzli bo'lsin! " * 30)
        )
        self.assertGreater(len(very_long_blessing), 1600)
        bl_hit = match_holiday_greeting(very_long_blessing)
        self.assertIsNotNone(bl_hit)
        self.assertGreater(len(bl_hit[1]), 220)

        # Long message that mentions hardware models MUST still NOT be hijacked
        long_mixed_hw = long_uz + "\nMenga RTX 5060 va i5 12400F narxi kerak edi."
        self.assertIsNone(match_holiday_greeting(long_mixed_hw))


if __name__ == "__main__":
    unittest.main()
