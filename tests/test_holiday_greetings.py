"""Automated tests for multilingual holiday greeting replies across all AIDelcom channels."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from catalog import (
    CatalogStore,
    Product,
    match_holiday_greeting,
    match_holiday_sticker_or_media,
)
from product_cards_db import ProductCardsDB
from tg_bot_api import TelegramBotAPIRunner
from v6.engine import AIDelcomV6Engine
from v6.smart_document import extract_holiday_ocr_text
from zero_token_search import ZeroTokenSearchEngine


def _make_image_bytes(fmt: str = "JPEG", mode: str = "RGB", color=(15, 25, 60)) -> bytes:
    img = Image.new(mode, (240, 160), color=color)
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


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

    def test_emoji_sticker_and_media_metadata_matching(self) -> None:
        # Standalone holiday emojis
        self.assertEqual(match_holiday_greeting("🎄")[0], "new_year")
        self.assertEqual(match_holiday_greeting("🎅🥂✨")[0], "new_year")
        # Mosque emoji alone must NEVER falsely reply "Hayit" (it is Juma on Friday or neutral muborak_general)
        mosque_key, mosque_reply = match_holiday_greeting("🕌")
        self.assertIn(mosque_key, ("juma", "muborak_general"))
        self.assertNotIn("Hayit", mosque_reply)
        self.assertEqual(match_holiday_greeting("🎉🎊")[0], "holiday_general")
        # Generic reaction emojis must NOT trigger false positives
        for generic in ("👍", "❤️", "🔥", "😂", "🌙", "👌"):
            self.assertIsNone(match_holiday_greeting(generic), f"False positive for: {generic}")

        # Juma vs Hayit strict separation (including exact screenshot case: 🕌 sticker with "Juma Ayyomi Muborak Bo'lsin !")
        juma_sticker = match_holiday_sticker_or_media(
            emoji="🕌",
            set_name="DelcomStickers",
            ocr_text="Juma Ayyomi\nMuborak\nBo'lsin !\n(55)500 05 51\nDELCOMUZ",
        )
        self.assertIsNotNone(juma_sticker)
        self.assertEqual(juma_sticker[0], "juma")
        self.assertIn("Juma ayyomi muborak", juma_sticker[1])
        self.assertNotIn("Hayit", juma_sticker[1])

        hayit_sticker = match_holiday_sticker_or_media(
            emoji="🕌",
            set_name="DelcomStickers",
            ocr_text="Ramazon Hayiti Muborak Bo'lsin!",
        )
        self.assertIsNotNone(hayit_sticker)
        self.assertEqual(hayit_sticker[0], "eid")
        self.assertIn("Hayit ayyomi", hayit_sticker[1])
        self.assertNotIn("Juma", hayit_sticker[1])

        # Packs contain reactions and everyday wishes too. Metadata alone is insufficient.
        for emoji, pack in (("🎄", "NewYear2027"), ("🎅", "S_Novym_Godom_2027"),
                            ("🕌", "RamazonHayitPack"), ("🕌", "JumaTabrikPack"),
                            ("🙏", "HayitTabrik"), ("🌷", "8MartPack")):
            with self.subTest(pack=pack):
                self.assertIsNone(match_holiday_sticker_or_media(emoji=emoji, set_name=pack))

        gif_ny = match_holiday_sticker_or_media(filename="yangi_yil_tabrik_2027.mp4")
        self.assertIsNotNone(gif_ny)
        self.assertEqual(gif_ny[0], "new_year")

        # Non-holiday sticker ignored
        self.assertIsNone(match_holiday_sticker_or_media(emoji="👍", set_name="FunnyCats"))

        # Hardware caption or OCR must NEVER match holiday
        self.assertIsNone(
            match_holiday_sticker_or_media(
                caption="Yangi yilingiz bilan! RTX 5060 narxi qancha?",
                filename="new_year_promo.jpg",
            )
        )
        self.assertIsNone(
            match_holiday_sticker_or_media(ocr_text="GIGABYTE H610M K DDR4 Motherboard")
        )

    def test_sticker_wishes_take_priority_over_misleading_tags(self) -> None:
        for words, expected in (
            ("РОББИМ СИЗНИ АСРАСИН!", "blessing"),
            ("РОББИМ\n\nАСРАСИН!", "blessing"),
            ("Robbim sizni asrasin!", "blessing"),
            ("КУНИНГИЗ ХАЙРЛИ ВА ФАЙЗЛИ ЎТСИН!", "day_wish"),
            ("КУНИНГИЗ\nХАПРПИ БА ФАЙЗПИ\nСИН!", "day_wish"),
            ("Kuningiz xayrli va fayzli o‘tsin!", "day_wish"),
        ):
            with self.subTest(words=words):
                key, reply = match_holiday_sticker_or_media(
                    set_name="RamazonHayitPack", emoji="🌷", filename="8mart.webp", ocr_text=words,
                )
                self.assertEqual(key, expected)
                self.assertNotRegex(reply.lower(), r"hayit|8-mart|bayram|tabrik|juma|yangi yil")

    def test_unreadable_or_unrelated_stickers_stay_silent(self) -> None:
        for words in ("", "🌷", "🎄", "РАҲМАТ!", "РАХМАТИ", "🙏", "Ramazon muborak!", "18-mart bilan!",
                      "Sizga sog‘lik va baxt tilayman", "8-mart bilan! RTX 5060 narxi qancha?"):
            with self.subTest(words=words):
                self.assertIsNone(match_holiday_sticker_or_media(
                    is_sticker=True, filename="hayit.webp", ocr_text=words,
                ))

    def test_sticker_holidays_require_visible_greetings(self) -> None:
        for words, key in (("8-mart bayramingiz bilan!", "march_8"), ("Ҳайит муборак!", "eid"),
                           ("Juma muborak!", "juma"), ("С Новым годом!", "new_year"),
                           ("Navro'z muborak!", "navroz")):
            with self.subTest(words=words):
                hit = match_holiday_sticker_or_media(emoji="🌷", set_name="OtherPack", ocr_text=words)
                self.assertEqual(hit[0], key)

    async def test_business_sticker_checks_words_before_pack_name(self) -> None:
        runner = TelegramBotAPIRunner(store=self.store, storage=Mock(), cards_db=self.cards_db,
                                      search_engine=self.zero_search)
        runner._api_call = AsyncMock()
        runner._download_file_bytes = AsyncMock(return_value=b"sticker")
        for words, pack, emoji, expected in (
            ("РОББИМ\nСИЗНИ АСРАСИН!", "HayitPack", "🙏", "Robbim sizni ham asrasin"),
            ("КУНИНГИЗ\nХАЙРЛИ ВА ФАЙЗЛИ ЎТСИН!", "8MartPack", "🌷", "kuningiz xayrli"),
            ("", "8MartPack", "🌷", None),
            ("РАҲМАТ!", "RamazonHayitPack", "🙏", None),
        ):
            with self.subTest(words=words):
                runner._api_call.reset_mock()
                msg = {"chat": {"id": 9907, "type": "private"}, "from": {"id": 9907},
                       "business_connection_id": "biz_st",
                       "sticker": {"file_id": "id", "set_name": pack, "emoji": emoji}}
                with patch("tg_bot_api.extract_holiday_ocr_text", return_value=words) as ocr:
                    await runner._handle_message(None, "tok", msg, is_business=True)
                ocr.assert_called_once_with(b"sticker", "sticker.webp", is_sticker=True)
                if expected:
                    runner._api_call.assert_awaited_once()
                    reply = runner._api_call.await_args.args[3]["text"]
                    self.assertIn(expected, reply)
                    self.assertNotRegex(reply.lower(), "hayit|8-mart|bayram")
                else:
                    runner._api_call.assert_not_awaited()

    async def test_video_sticker_uses_only_thumbnail_text(self) -> None:
        runner = TelegramBotAPIRunner(store=self.store, storage=Mock(), cards_db=self.cards_db,
                                      search_engine=self.zero_search)
        runner._api_call = AsyncMock()
        runner._download_file_bytes = AsyncMock(return_value=b"preview")
        msg = {
            "chat": {"id": 9908, "type": "private"},
            "from": {"id": 9908},
            "sticker": {"is_video": True, "file_id": "video", "emoji": "🌷", "set_name": "8MartPack",
                        "thumbnail": {"file_id": "thumb"}},
        }
        with patch("tg_bot_api.extract_holiday_ocr_text", return_value="") as ocr:
            await runner._handle_message(None, "tok", msg)
        self.assertEqual(runner._download_file_bytes.await_args.args[2], "thumb")
        ocr.assert_called_once_with(b"preview", "sticker.webp", is_sticker=True)
        runner._api_call.assert_not_awaited()

    def test_holiday_ocr_helper_handles_dark_jpg_and_transparent_webp(self) -> None:
        dark_jpg = _make_image_bytes(fmt="JPEG", mode="RGB", color=(15, 25, 65))
        webp_rgba = _make_image_bytes(fmt="WEBP", mode="RGBA", color=(0, 0, 0, 0))

        with patch("pytesseract.image_to_string", return_value="С Новым 2027 годом!") as read:
            txt_jpg = extract_holiday_ocr_text(dark_jpg, "postcard.jpg")
            self.assertEqual(read.call_args.kwargs["config"], "--psm 6")
            self.assertIn("С Новым 2027 годом!", txt_jpg)

        with patch("pytesseract.image_to_string", return_value="Yangi yilingiz bilan!") as read:
            txt_webp = extract_holiday_ocr_text(webp_rgba, "sticker.webp", is_sticker=True)
            self.assertEqual(read.call_args.kwargs["config"], "--psm 11")
            self.assertIn("Yangi yilingiz bilan!", txt_webp)

    def test_sticker_retries_long_but_unrecognized_sparse_text(self) -> None:
        image = _make_image_bytes(fmt="WEBP")
        # The sparse pass can confuse Cyrillic letters with Latin lookalikes.
        sparse = "РОББИМ\nACPACHH!\nSTICKER ART"
        block = "РОББИМ\nСИЗНИ\nАСРАСИН!"
        with patch("pytesseract.image_to_string", side_effect=[sparse, block]) as read:
            words = extract_holiday_ocr_text(image, is_sticker=True)
        self.assertEqual([c.kwargs["config"] for c in read.call_args_list], ["--psm 11", "--psm 6"])
        self.assertEqual(words, block)
        key, reply = match_holiday_sticker_or_media(is_sticker=True, ocr_text=words)
        self.assertEqual(key, "blessing")
        self.assertNotRegex(reply.lower(), "hayit|8-mart|bayram")

    def test_sticker_does_not_retry_clear_greetings_or_sales_queries(self) -> None:
        image = _make_image_bytes(fmt="WEBP")
        for text in ("КУНИНГИЗ ХАЙРЛИ ВА ФАЙЗЛИ ЎТСИН!", "Ҳайит муборак!", "RTX 5060 narxi qancha?"):
            with self.subTest(text=text), patch("pytesseract.image_to_string", return_value=text) as read:
                self.assertEqual(extract_holiday_ocr_text(image, is_sticker=True), text)
                read.assert_called_once()

    def test_v6_engine_process_document_bytes_handles_holiday_photos(self) -> None:
        engine = AIDelcomV6Engine(self.store, data_dir=self.tmpdir.name)
        card_jpg = _make_image_bytes(fmt="JPEG", mode="RGB", color=(15, 20, 50))

        # 1) Captioned holiday photo -> immediate 0-token reply without calling Vision
        with patch("v6.engine.extract_text_local", return_value={"ok": True, "ext": "jpg", "method": "local_ocr", "text": "", "lines": []}), patch(
            "v6.engine.analyze_product_image_groq"
        ) as mock_vis:
            res_cap = engine.process_document_bytes(
                "photo.jpg", card_jpg, session_id="dm:photo1", caption="Kirib kelayotgan Yangi yilingiz bilan! 🎄"
            )
        mock_vis.assert_not_called()
        self.assertTrue(res_cap["ok"])
        self.assertTrue(res_cap.get("is_holiday"))
        self.assertIn("Yangi yil bilan", res_cap["reply"])

        # 2) Captionless holiday postcard photo -> OCR reads text on image and replies in Russian
        fake_card_ocr = {
            "ok": True,
            "ext": "jpg",
            "method": "local_tesseract_ocr(eng+rus)",
            "text": "С Новым 2027 годом!\nЖелаю здоровья, счастья и удачи!",
            "lines": ["С Новым 2027 годом!", "Желаю здоровья, счастья и удачи!"],
            "used_ai": False,
        }
        with patch("v6.engine.extract_text_local", return_value=fake_card_ocr), patch(
            "v6.engine.analyze_product_image_groq"
        ) as mock_vis2:
            res_ocr = engine.process_document_bytes("photo.jpg", card_jpg, session_id="dm:photo2")
        mock_vis2.assert_not_called()
        self.assertTrue(res_ocr["ok"])
        self.assertTrue(res_ocr.get("is_holiday"))
        self.assertIn("с новым годом", res_ocr["reply"].lower())

        # 3) Dark postcard where default OCR was empty -> fallback inverted holiday OCR catches it!
        empty_ocr = {"ok": True, "ext": "jpg", "method": "local_ocr", "text": "", "lines": []}
        with patch("v6.engine.extract_text_local", return_value=empty_ocr), patch(
            "v6.engine.extract_holiday_ocr_text", return_value="Yangi yilingiz muborak bo'lsin!"
        ), patch("v6.engine.analyze_product_image_groq") as mock_vis3:
            res_dark = engine.process_document_bytes("photo.jpg", card_jpg, session_id="dm:photo3")
        mock_vis3.assert_not_called()
        self.assertTrue(res_dark["ok"])
        self.assertTrue(res_dark.get("is_holiday"))
        self.assertIn("Yangi yil bilan", res_dark["reply"])

    async def test_bot_api_handles_holiday_stickers_and_captionless_photos(self) -> None:
        runner = TelegramBotAPIRunner(
            store=self.store,
            storage=Mock(),
            cards_db=self.cards_db,
            search_engine=self.zero_search,
        )
        runner._api_call = AsyncMock()
        runner._download_file_bytes = AsyncMock(return_value=_make_image_bytes(fmt="JPEG"))

        # 1) Even a seasonal pack requires visible words on this particular sticker.
        sticker_msg = {
            "chat": {"id": 9901, "type": "private"},
            "from": {"id": 9901, "is_bot": False},
            "business_connection_id": "biz_st",
            "sticker": {"emoji": "🎄", "set_name": "NewYear2027", "file_id": "st_1"},
        }
        with patch("tg_bot_api.extract_holiday_ocr_text", return_value="Yangi yil bilan!"):
            await runner._handle_message(None, "tok", sticker_msg, is_business=True)
        runner._download_file_bytes.assert_awaited_once()
        runner._api_call.assert_awaited_once()
        st_payload = runner._api_call.await_args.args[3]
        self.assertEqual(st_payload["business_connection_id"], "biz_st")
        self.assertIn("Yangi yil bilan", st_payload["text"])

        # 2) Static WEBP sticker with neutral emoji "❤️" but holiday text drawn on sticker (via OCR!)
        runner._api_call.reset_mock()
        runner._download_file_bytes.reset_mock()
        text_sticker_msg = {
            "chat": {"id": 9902, "type": "private"},
            "from": {"id": 9902, "is_bot": False},
            "sticker": {
                "emoji": "❤️",
                "set_name": "CustomUzPack",
                "file_id": "st_webp_1",
                "is_animated": False,
                "is_video": False,
            },
        }
        with patch("tg_bot_api.extract_holiday_ocr_text", return_value="Yangi yilingiz bilan!"):
            await runner._handle_message(None, "tok", text_sticker_msg, is_business=False)
        runner._download_file_bytes.assert_awaited_once()
        runner._api_call.assert_awaited_once()
        self.assertIn("Yangi yil bilan", runner._api_call.await_args.args[3]["text"])

        # 2b) Static WEBP sticker with 🕌 emoji AND "Juma Ayyomi Muborak Bo'lsin !" text -> MUST reply Juma (NEVER Hayit!)
        runner._api_call.reset_mock()
        runner._download_file_bytes.reset_mock()
        juma_mosque_sticker = {
            "chat": {"id": 9906, "type": "private"},
            "from": {"id": 9906, "is_bot": False},
            "sticker": {
                "emoji": "🕌",
                "set_name": "DelcomCustomPack",
                "file_id": "st_juma_webp",
                "is_animated": False,
                "is_video": False,
            },
        }
        with patch("tg_bot_api.extract_holiday_ocr_text", return_value="Juma Ayyomi\nMuborak\nBo'lsin !\nDELCOMUZ"):
            await runner._handle_message(None, "tok", juma_mosque_sticker, is_business=False)
        runner._download_file_bytes.assert_awaited_once()
        runner._api_call.assert_awaited_once()
        juma_reply = runner._api_call.await_args.args[3]["text"]
        self.assertIn("Juma ayyomi muborak", juma_reply)
        self.assertNotIn("Hayit", juma_reply)

        # 3) Captionless holiday photo postcard -> downloads & OCRs -> replies in Russian
        runner._api_call.reset_mock()
        runner._download_file_bytes.reset_mock()
        photo_msg = {
            "chat": {"id": 9903, "type": "private"},
            "from": {"id": 9903, "is_bot": False},
            "photo": [{"file_id": "ph_sm", "file_size": 12000}, {"file_id": "ph_lg", "file_size": 95000}],
        }
        with patch("tg_bot_api.extract_holiday_ocr_text", return_value="С Новым годом!"):
            await runner._handle_message(None, "tok", photo_msg, is_business=False)
        runner._download_file_bytes.assert_awaited_once()
        runner._api_call.assert_awaited_once()
        self.assertIn("с новым годом", runner._api_call.await_args.args[3]["text"].lower())

        # 4) Generic non-holiday sticker stays silent
        runner._api_call.reset_mock()
        runner._download_file_bytes.reset_mock()
        plain_sticker = {
            "chat": {"id": 9904, "type": "private"},
            "from": {"id": 9904, "is_bot": False},
            "sticker": {"emoji": "👍", "set_name": "ThumbsPack", "file_id": "st_ok", "is_animated": True},
        }
        await runner._handle_message(None, "tok", plain_sticker, is_business=False)
        runner._api_call.assert_not_awaited()

        # 5) Unrecognized non-holiday photo -> silent to customer, sends admin notification!
        notify_cb = AsyncMock()
        runner.notify_admin_cb = notify_cb
        runner._api_call.reset_mock()
        runner._download_file_bytes.reset_mock()
        selfie_msg = {
            "chat": {"id": 9905, "type": "private"},
            "from": {"id": 9905, "first_name": "Husanxodja", "username": "husan", "is_bot": False},
            "business_connection_id": "biz_selfie",
            "photo": [{"file_id": "selfie_1", "file_size": 45000}],
        }
        with patch("tg_bot_api.extract_holiday_ocr_text", return_value=""):
            await runner._handle_message(None, "tok", selfie_msg, is_business=True)
        runner._api_call.assert_not_awaited()
        notify_cb.assert_awaited_once()
        alert_msg = notify_cb.await_args.args[0]
        self.assertIn("Tushunarsiz rasm keldi", alert_msg)
        self.assertIn("Husanxodja", alert_msg)
        self.assertIn("9905", alert_msg)

        # 6) Paused chat ignores holiday stickers & photos completely
        self.store.disable_chat(9901)
        runner._api_call.reset_mock()
        runner._download_file_bytes.reset_mock()
        await runner._handle_message(None, "tok", sticker_msg, is_business=True)
        runner._api_call.assert_not_awaited()
        runner._download_file_bytes.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()

