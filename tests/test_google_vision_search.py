"""Unit & integration tests for Google Cloud Vision Web Detection + OCR photo search."""

from __future__ import annotations

from datetime import datetime
import io
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from catalog import CatalogStore, Product, TASHKENT_TZ
from product_cards_db import ProductCardsDB
from tg_bot_api import TelegramBotAPIRunner
from v6.engine import AIDelcomV6Engine
from v6.google_vision_search import (
    _cache_lock,
    _daily_usage,
    _result_cache,
    analyze_image_google_vision,
    classify_google_vision_result,
    get_google_vision_status,
    is_google_vision_active_today,
    is_google_vision_enabled,
)
from zero_token_search import ZeroTokenSearchEngine


def _make_jpeg_bytes(color=(15, 25, 65)) -> bytes:
    img = Image.new("RGB", (240, 160), color=color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


class _FakeHTTPResp:
    def __init__(self, payload: dict) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestGoogleVisionPhotoSearch(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        with _cache_lock:
            _result_cache.clear()
            _daily_usage.clear()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.store = CatalogStore(state_path=os.path.join(self.tmpdir.name, "state.json"))
        self.store.usd_rate = 12500.0
        self.store.markup_percent = 10.0
        self.store.auto_reply_enabled = True
        self.store.set_source_products(
            "delcom",
            [
                Product("MB-H610", "MB Gigabyte H610M K DDR4 LGA1700", "Gigabyte", "H610M K", "LGA1700 DDR4", 58.0, "USD", "10", "delcom", "retail", "2026-12-31", ""),
                Product("GPU-5060", "Palit GeForce RTX 5060 Dual 8GB", "Palit", "RTX 5060", "8GB GDDR7", 340.0, "USD", "5", "delcom", "retail", "2026-12-31", ""),
            ],
            "2026-12-31",
        )
        self.cards_db = ProductCardsDB(
            db_path=os.path.join(self.tmpdir.name, "cards.db"),
            cards_dir=os.path.join(self.tmpdir.name, "cards"),
        )
        self.zero_search = ZeroTokenSearchEngine(store=self.store, cards_db=self.cards_db)
        self.engine = AIDelcomV6Engine(self.store, data_dir=self.tmpdir.name)
        self.dummy_jpg = _make_jpeg_bytes()

    def test_date_window_only_active_dec_31_and_jan_1_uzt(self) -> None:
        dec31 = datetime(2026, 12, 31, 18, 30, tzinfo=TASHKENT_TZ)
        jan01 = datetime(2027, 1, 1, 12, 0, tzinfo=TASHKENT_TZ)
        jan02 = datetime(2027, 1, 2, 0, 5, tzinfo=TASHKENT_TZ)

        with patch.dict(
            os.environ,
            {
                "GOOGLE_CLOUD_VISION_API_KEY": "test-key",
                "GOOGLE_VISION_ENABLED": "1",
                "V7_LOCAL_ONLY": "1",
            },
            clear=True,
        ):
            self.assertTrue(is_google_vision_active_today(dec31))
            self.assertTrue(is_google_vision_active_today(jan01))
            self.assertFalse(is_google_vision_active_today(jan02))
            self.assertTrue(is_google_vision_enabled(dec31))
            self.assertTrue(is_google_vision_enabled(jan01))
            self.assertFalse(is_google_vision_enabled(jan02))

            status = get_google_vision_status(dec31)
            self.assertTrue(status["enabled"])
            self.assertEqual(status["dates"], "2026-12-31,2027-01-01")

        # Without explicit GOOGLE_VISION_ENABLED=1 under V7_LOCAL_ONLY=1, stays fail-closed
        with patch.dict(
            os.environ,
            {"GOOGLE_CLOUD_VISION_API_KEY": "test-key", "V7_LOCAL_ONLY": "1"},
            clear=True,
        ):
            self.assertFalse(is_google_vision_enabled(dec31))

    def test_classify_visual_new_year_juma_hayit_hardware_and_selfie(self) -> None:
        # 1) Textless decorative New Year tree/fireworks postcard recognized by Google Web Detection
        ny_visual = classify_google_vision_result(
            {
                "full_text": "",
                "best_guess_labels": ["happy new year 2027 wallpaper"],
                "web_entities": [{"description": "New Year's Day", "score": 0.92}, {"description": "Christmas tree", "score": 0.85}],
                "page_titles": [],
                "labels": [{"description": "Christmas tree", "score": 0.94}],
            }
        )
        self.assertEqual(ny_visual["kind"], "holiday")
        self.assertEqual(ny_visual["holiday_key"], "new_year")
        self.assertIn("Yangi yil bilan", ny_visual["reply"])

        # 2) Russian New Year postcard matched via Google pagesWithMatchingImages
        ny_ru = classify_google_vision_result(
            {
                "full_text": "",
                "best_guess_labels": ["открытка с новым годом 2027"],
                "web_entities": [{"description": "New Year", "score": 0.88}],
                "page_titles": ["Красивые открытки с Новым 2027 годом"],
                "labels": [],
            }
        )
        self.assertEqual(ny_ru["kind"], "holiday")
        self.assertEqual(ny_ru["holiday_key"], "new_year")
        self.assertIn("с новым годом", ny_ru["reply"].lower())

        # 3) Juma vs Hayit strict separation via Google Web Detection
        juma_res = classify_google_vision_result(
            {
                "full_text": "",
                "best_guess_labels": ["juma muborak rasmlar"],
                "web_entities": [{"description": "Juma", "score": 0.8}],
                "page_titles": ["Juma ayyomi muborak tabriklar"],
                "labels": [{"description": "Mosque", "score": 0.9}],
            }
        )
        self.assertEqual(juma_res["kind"], "holiday")
        self.assertEqual(juma_res["holiday_key"], "juma")
        self.assertIn("Juma ayyomi", juma_res["reply"])
        self.assertNotIn("Hayit", juma_res["reply"])

        hayit_res = classify_google_vision_result(
            {
                "full_text": "",
                "best_guess_labels": ["ramazon hayit muborak"],
                "web_entities": [{"description": "Eid al-Fitr", "score": 0.9}],
                "page_titles": [],
                "labels": [],
            }
        )
        self.assertEqual(hayit_res["kind"], "holiday")
        self.assertEqual(hayit_res["holiday_key"], "eid")
        self.assertIn("Hayit ayyomi", hayit_res["reply"])

        # 4) Hardware product identified by Google Web Detection -> never misclassified as holiday
        hw_res = classify_google_vision_result(
            {
                "full_text": "GIGABYTE H610M K DDR4",
                "best_guess_labels": ["gigabyte h610m k ddr4 motherboard"],
                "web_entities": [{"description": "Gigabyte Technology", "score": 0.9}],
                "page_titles": ["Motherboard Gigabyte H610M K DDR4 LGA1700"],
                "labels": [{"description": "Motherboard", "score": 0.95}],
            }
        )
        self.assertEqual(hw_res["kind"], "hardware")
        self.assertEqual(hw_res["signals"]["brand"], "Gigabyte")

        # 5) Personal selfie -> unrecognized (silent to customer, summary sent to admin!)
        selfie_res = classify_google_vision_result(
            {
                "full_text": "",
                "best_guess_labels": ["two men selfie night"],
                "web_entities": [],
                "page_titles": [],
                "labels": [{"description": "Selfie", "score": 0.96}, {"description": "Person", "score": 0.95}],
            }
        )
        self.assertEqual(selfie_res["kind"], "unrecognized")
        self.assertIn("two men selfie night", selfie_res["summary"])

    def test_analyze_image_google_vision_api_call_and_sha256_cache(self) -> None:
        dec31 = datetime(2026, 12, 31, 19, 0, tzinfo=TASHKENT_TZ)
        fake_api_response = {
            "responses": [
                {
                    "fullTextAnnotation": {"text": "С Новым 2027 годом!"},
                    "webDetection": {
                        "bestGuessLabels": [{"label": "с новым годом открытка"}],
                        "webEntities": [{"description": "New Year's Day", "score": 0.91}],
                    },
                    "labelAnnotations": [{"description": "Greeting card", "score": 0.9}],
                }
            ]
        }
        with patch.dict(
            os.environ,
            {
                "GOOGLE_CLOUD_VISION_API_KEY": "fake-gv-key",
                "GOOGLE_VISION_ENABLED": "1",
                "GOOGLE_VISION_DATES": "2026-12-31,2027-01-01",
                "V7_LOCAL_ONLY": "1",
            },
            clear=True,
        ), patch("urllib.request.urlopen", return_value=_FakeHTTPResp(fake_api_response)) as mock_http:
            res1 = analyze_image_google_vision(self.dummy_jpg, now_uzt=dec31)
            res2 = analyze_image_google_vision(self.dummy_jpg, now_uzt=dec31)

        # Second identical forwarded image MUST hit SHA-256 cache (only 1 Google API call!)
        mock_http.assert_called_once()
        self.assertIsNotNone(res1)
        self.assertEqual(res1["kind"], "holiday")
        self.assertEqual(res1["holiday_key"], "new_year")
        self.assertFalse(res1["cached"])
        self.assertTrue(res2["cached"])

    def test_v6_engine_uses_google_vision_for_holiday_hardware_and_unrecognized(self) -> None:
        empty_ocr = {"ok": True, "ext": "jpg", "method": "local_ocr", "text": "", "lines": []}

        # A) Google Vision detects textless New Year artwork -> replies warmly!
        with patch("v6.engine.extract_text_local", return_value=empty_ocr), patch(
            "v6.engine.extract_holiday_ocr_text", return_value=""
        ), patch(
            "v6.engine.analyze_image_google_vision",
            return_value={
                "ok": True,
                "kind": "holiday",
                "holiday_key": "new_year",
                "reply": "Rahmat! Sizni ham Yangi yil bilan chin dildan tabriklaymiz! 🎉✨",
                "best_guess": "happy new year 2027",
                "provider": "google_cloud_vision(web_detection)",
            },
        ):
            res_hol = self.engine.process_document_bytes("card.jpg", self.dummy_jpg, session_id="u_gv1")
        self.assertTrue(res_hol["ok"])
        self.assertTrue(res_hol.get("is_holiday"))
        self.assertIn("Yangi yil bilan", res_hol["reply"])

        # B) Google Vision detects Gigabyte H610M K DDR4 -> matches exact catalog item & live UZS price!
        hw_classified = classify_google_vision_result(
            {
                "full_text": "GIGABYTE H610M K DDR4",
                "best_guess_labels": ["gigabyte h610m k ddr4"],
                "web_entities": [{"description": "Gigabyte", "score": 0.9}],
                "page_titles": [],
                "labels": [{"description": "Motherboard", "score": 0.9}],
            }
        )
        hw_classified["provider"] = "google_cloud_vision(web_detection)"
        with patch("v6.engine.extract_text_local", return_value=empty_ocr), patch(
            "v6.engine.extract_holiday_ocr_text", return_value=""
        ), patch("v6.engine.analyze_image_google_vision", return_value=hw_classified):
            res_hw = self.engine.process_document_bytes("mb.jpg", self.dummy_jpg, session_id="u_gv2")
        self.assertTrue(res_hw["ok"])
        self.assertIn("MB Gigabyte H610M K DDR4 LGA1700", res_hw["reply"])
        self.assertIn("so‘m", res_hw["reply"])

        # C) Google Vision sees a selfie -> stays unrecognized & includes Google guess for admin notification!
        with patch("v6.engine.extract_text_local", return_value=empty_ocr), patch(
            "v6.engine.extract_holiday_ocr_text", return_value=""
        ), patch(
            "v6.engine.analyze_image_google_vision",
            return_value={
                "ok": True,
                "kind": "unrecognized",
                "best_guess": "selfie portrait",
                "summary": "selfie portrait",
                "provider": "google_cloud_vision(web_detection)",
            },
        ):
            res_selfie = self.engine.process_document_bytes("selfie.jpg", self.dummy_jpg, session_id="u_gv3")
        self.assertTrue(res_selfie.get("unrecognized_photo"))
        self.assertIn("Google taxmini: selfie portrait", res_selfie.get("notify_admin_reason", ""))

    async def test_bot_api_uses_google_vision_fallback_for_photos(self) -> None:
        notify_cb = AsyncMock()
        runner = TelegramBotAPIRunner(
            store=self.store,
            storage=Mock(),
            cards_db=self.cards_db,
            search_engine=self.zero_search,
            notify_admin_cb=notify_cb,
        )
        runner._api_call = AsyncMock()
        runner._download_file_bytes = AsyncMock(return_value=self.dummy_jpg)

        photo_msg = {
            "chat": {"id": 8855, "type": "private"},
            "from": {"id": 8855, "first_name": "Ali", "is_bot": False},
            "photo": [{"file_id": "ny_art_1", "file_size": 50000}],
        }
        with patch("tg_bot_api.extract_holiday_ocr_text", return_value=""), patch(
            "tg_bot_api.is_google_vision_enabled", return_value=True
        ), patch(
            "tg_bot_api.analyze_image_google_vision",
            return_value={
                "ok": True,
                "kind": "holiday",
                "holiday_key": "new_year",
                "reply": "Rahmat! Sizni ham Yangi yil bilan chin dildan tabriklaymiz! 🎉✨",
                "best_guess": "new year tree",
            },
        ):
            await runner._handle_message(None, "tok", photo_msg, is_business=False)

        runner._api_call.assert_awaited_once()
        self.assertIn("Yangi yil bilan", runner._api_call.await_args.args[3]["text"])
        notify_cb.assert_not_awaited()

    def test_groq_photo_vision_date_scoped_override_holiday_and_cache(self) -> None:
        from v6.smart_document import (
            _groq_vision_cache,
            _groq_vision_lock,
            analyze_product_image_groq,
            is_photo_vision_override_active,
            set_photo_vision_api_key,
        )

        with _groq_vision_lock:
            _groq_vision_cache.clear()
        set_photo_vision_api_key("fake-groq-key")
        self.addCleanup(set_photo_vision_api_key, "")

        dec31 = datetime(2026, 12, 31, 20, 0, tzinfo=TASHKENT_TZ)
        jan01 = datetime(2027, 1, 1, 10, 0, tzinfo=TASHKENT_TZ)
        jan02 = datetime(2027, 1, 2, 0, 1, tzinfo=TASHKENT_TZ)

        with patch.dict(
            os.environ,
            {
                "V7_LOCAL_ONLY": "1",
                "V7_GROQ_MEDIA": "0",
                "PHOTO_VISION_FALLBACK": "1",
                "PHOTO_VISION_DATES": "2026-12-31,2027-01-01",
            },
            clear=True,
        ):
            # Make calls without an explicit now independent of the CI calendar.
            clock = self.enterContext(patch("v6.smart_document.datetime", wraps=datetime))
            clock.now.return_value = dec31
            self.assertTrue(is_photo_vision_override_active(dec31))
            self.assertTrue(is_photo_vision_override_active(jan01))
            self.assertFalse(is_photo_vision_override_active(jan02))
            # AISwitch.media_allowed("groq_vision") MUST allow vision even when V7_GROQ_MEDIA=0!
            self.assertTrue(self.engine.ai_switch.media_allowed("groq_vision"))
            self.assertFalse(self.engine.ai_switch.media_allowed("groq_voice"))

            fake_groq_resp = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "image_type": "holiday_greeting",
                                    "holiday_type": "new_year",
                                    "language": "uz",
                                    "scene_summary": "Decorated Christmas tree with 2027 lights",
                                    "brand": "",
                                    "category": "other",
                                    "model": "",
                                    "variant": "",
                                    "full_name": "",
                                    "visible_text": "KIRIB KELAYOTGAN 2027-YIL BILAN!",
                                    "confidence": "high",
                                    "items": [],
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 900, "completion_tokens": 60},
            }
            with patch("urllib.request.urlopen", return_value=_FakeHTTPResp(fake_groq_resp)) as mock_http:
                vis1 = analyze_product_image_groq(self.dummy_jpg)
                vis2 = analyze_product_image_groq(self.dummy_jpg)

            # Second identical image hits SHA-256 cache (only 1 Groq call!)
            mock_http.assert_called_once()
            self.assertIsNotNone(vis1)
            self.assertEqual(vis1["image_type"], "holiday_greeting")
            self.assertEqual(vis1["holiday_type"], "new_year")
            self.assertFalse(vis1["cached"])
            self.assertTrue(vis2["cached"])

            # Engine runs inverted dark-card OCR even when default OCR returned noisy fragment "2027"
            noisy_ocr = {"ok": True, "ext": "jpg", "method": "local_ocr", "text": "2027", "lines": ["2027"]}
            with patch("v6.engine.extract_text_local", return_value=noisy_ocr), patch(
                "v6.engine.extract_holiday_ocr_text", return_value="2027-YIL BILAN!\nMUSTAHKAM SOG'LIK!"
            ), patch("v6.engine.analyze_image_google_vision", return_value=None), patch(
                "v6.engine.analyze_product_image_groq"
            ) as mock_gv_not_needed:
                res_inv = self.engine.process_document_bytes("ny_dark.jpg", self.dummy_jpg, session_id="u_pv0")
            mock_gv_not_needed.assert_not_called()
            self.assertTrue(res_inv["ok"])
            self.assertTrue(res_inv.get("is_holiday"))
            self.assertIn("Yangi yil bilan", res_inv["reply"])

            # Engine falls back to Groq Vision when both OCR passes miss stylized gold font
            empty_ocr = {"ok": True, "ext": "jpg", "method": "local_ocr", "text": "", "lines": []}
            with patch("v6.engine.extract_text_local", return_value=empty_ocr), patch(
                "v6.engine.extract_holiday_ocr_text", return_value=""
            ), patch("v6.engine.analyze_image_google_vision", return_value=None), patch(
                "v6.engine.analyze_product_image_groq", return_value=vis1
            ):
                res = self.engine.process_document_bytes("ny_tree.jpg", self.dummy_jpg, session_id="u_pv1")
            self.assertTrue(res["ok"])
            self.assertTrue(res.get("is_holiday"))
            self.assertIn("Yangi yil bilan", res["reply"])


if __name__ == "__main__":
    unittest.main()
