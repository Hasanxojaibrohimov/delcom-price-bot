"""
Tests for Product Photo Recognition (Local OCR signals + Groq Vision fallback + strict catalog matching).

Verifies that:
  - Product box photos (e.g. Gigabyte H610M K DDR4 motherboard) NEVER trigger Smart Tender
    and NEVER quote wrong-category products (e.g. Gigabyte keyboard).
  - Both Groq Vision and offline local OCR (with chipset OCR-confusion repair) accurately
    match the exact brand + category + model + sub-model + DDR variant in the catalog.
  - Missing models, ambiguous/keypad-only photos (Grandstream), Station Midi labels,
    multi-item list photos, and captions with quantities are all handled safely.
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from catalog import CatalogStore, Product
from v6.engine import AIDelcomV6Engine
from v6.smart_document import (
    classify_hardware_category,
    extract_model_codes_from_text,
    extract_photo_signals_local,
)

TODAY = datetime.now().strftime("%Y-%m-%d")


def _make_dummy_jpeg() -> bytes:
    img = Image.new("RGB", (320, 200), color=(20, 20, 20))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _prod(sku: str, brand: str, name: str, params: str, price: float) -> Product:
    return Product(
        sku=sku,
        name=name,
        brand=brand,
        model="",
        params=params,
        price=price,
        currency="USD",
        stock="15",
        source="delcom",
        price_type="retail",
        date=TODAY,
        source_url="",
    )


class TestProductPhotoRecognition(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = CatalogStore()
        self.store.set_source_products(
            "delcom",
            [
                _prod("KB-1", "Gigabyte", "Клавиатура Gigabyte GK-KM6300 (Клава+мышь)", "", 10.5),
                _prod("MB-1", "Biostar", "MOTHERBOARD BIOSTAR H610MH D5", "LGA1700 DDR5", 56.0),
                _prod("MB-2", "MSI", "MB MSI PRO H610M-S DDR4 LGA1700", "LGA1700 DDR4", 57.0),
                _prod("MB-3", "Gigabyte", "MB Gigabyte H610M K DDR4 LGA1700", "LGA1700 DDR4", 58.0),
                _prod("MB-4", "Gigabyte", "MB Gigabyte H610M S2H DDR4 LGA1700", "LGA1700 DDR4", 64.0),
                _prod("MB-5", "Gigabyte", "MB Gigabyte H610M K DDR5 LGA1700", "LGA1700 DDR5", 66.0),
                _prod("MB-6", "ASUS", "MB ASUS PRIME H610M-F D4 DDR4", "LGA1700 DDR4", 58.0),
                _prod("PH-1", "Grandstream", "IP-телефон Grandstream GXP1610", "VoIP SIP", 42.0),
                _prod("PH-2", "Grandstream", "Адаптер питания Grandstream GXP1610 Adapter", "", 8.0),
                _prod("SP-1", "Yandex", "Умная колонка Яндекс Станция Миди", "", 155.0),
                _prod("SP-2", "Yandex", "Чехол для Яндекс Станция Миди", "", 12.0),
                _prod("GPU-1", "Palit", "Palit GeForce RTX 5060 Dual 8GB", "8GB GDDR7", 340.0),
                _prod("MON-1", "LG", 'Monitor LG 24" IPS 100Hz', "24 IPS 100Hz", 115.0),
            ],
            TODAY,
        )
        self.engine = AIDelcomV6Engine(self.store, data_dir=self._tmp.name)
        self.dummy_jpg = _make_dummy_jpeg()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_gigabyte_h610m_garbled_ocr_never_quotes_keyboard_or_tender(self) -> None:
        """Reproduces exact Telegram screenshot OCR output for GIGABYTE H610M K DDR4 box."""
        fake_ocr = {
            "ok": True,
            "ext": "jpg",
            "method": "local_tesseract_ocr(eng+rus)",
            "text": 'GIGABYTE\nBIAS\nHBIOM K DORA \\\nO [55A 1700\nULTRA DURABLE" MOTHERBOAR',
            "lines": [
                "GIGABYTE",
                "BIAS",
                "HBIOM K DORA \\",
                "O [55A 1700",
                'ULTRA DURABLE" MOTHERBOAR',
            ],
            "used_ai": False,
        }
        with patch("v6.engine.extract_text_local", return_value=fake_ocr), patch(
            "v6.engine.analyze_product_image_groq", return_value=None
        ):
            res = self.engine.process_document_bytes("photo.jpg", self.dummy_jpg, session_id="u_mb1")

        self.assertTrue(res["ok"])
        reply = res["reply"]
        self.assertNotIn("TENDER TAHLILI", reply)
        self.assertNotIn("Клавиатура", reply)
        self.assertNotIn("GK-KM6300", reply)
        self.assertNotIn("S2H", reply)
        self.assertNotIn("DDR5", reply)
        self.assertNotIn("MSI", reply)
        self.assertNotIn("BIOSTAR", reply)
        self.assertIn("MB Gigabyte H610M K DDR4 LGA1700", reply)
        self.assertIn("so‘m", reply)

    def test_gigabyte_h610m_via_groq_vision_and_caption_qty(self) -> None:
        """Groq Vision cleanly identifies the motherboard and respects quantity in user caption."""
        fake_ocr = {
            "ok": True,
            "ext": "jpg",
            "method": "local_tesseract_ocr(eng+rus)",
            "text": "GIGABYTE\nHBIOM",
            "lines": ["GIGABYTE", "HBIOM"],
            "used_ai": False,
        }
        fake_vision = {
            "ok": True,
            "provider": "groq_vision(qwen/qwen3.8-27b)",
            "image_type": "single_product",
            "brand": "Gigabyte",
            "category": "mb",
            "model": "H610M K DDR4",
            "variant": "DDR4 LGA1700",
            "full_name": "Gigabyte H610M K DDR4 Motherboard",
            "visible_text": "GIGABYTE UD ULTRA DURABLE H610M K DDR4 LGA 1700",
            "confidence": "high",
            "items": [],
            "input_tokens": 2100,
            "output_tokens": 90,
        }
        with patch("v6.engine.extract_text_local", return_value=fake_ocr), patch(
            "v6.engine.analyze_product_image_groq", return_value=fake_vision
        ):
            res = self.engine.process_document_bytes(
                "photo.jpg", self.dummy_jpg, session_id="u_mb2", caption="3 dona narxi qancha?"
            )

        self.assertTrue(res["ok"])
        reply = res["reply"]
        self.assertNotIn("TENDER TAHLILI", reply)
        self.assertNotIn("Клавиатура", reply)
        self.assertIn("MB Gigabyte H610M K DDR4 LGA1700", reply)
        self.assertIn("3 dona =", reply)

    def test_missing_exact_motherboard_model_never_quotes_wrong_product(self) -> None:
        """If recognized motherboard model is NOT in catalog, never quote keyboard or another chipset."""
        fake_ocr = {
            "ok": True,
            "ext": "jpg",
            "method": "local_tesseract_ocr(eng+rus)",
            "text": "GIGABYTE\nZ790 AORUS ELITE AX",
            "lines": ["GIGABYTE", "Z790 AORUS ELITE AX"],
            "used_ai": False,
        }
        fake_vision = {
            "ok": True,
            "provider": "groq_vision(qwen/qwen3.8-27b)",
            "image_type": "single_product",
            "brand": "Gigabyte",
            "category": "mb",
            "model": "Z790 AORUS ELITE AX",
            "variant": "DDR5",
            "full_name": "Gigabyte Z790 AORUS ELITE AX",
            "visible_text": "GIGABYTE Z790 AORUS ELITE AX MOTHERBOARD",
            "confidence": "high",
            "items": [],
            "input_tokens": 2100,
            "output_tokens": 80,
        }
        with patch("v6.engine.extract_text_local", return_value=fake_ocr), patch(
            "v6.engine.analyze_product_image_groq", return_value=fake_vision
        ):
            res = self.engine.process_document_bytes("photo.jpg", self.dummy_jpg, session_id="u_mb3")

        self.assertTrue(res["ok"])
        reply = res["reply"]
        self.assertIn("Z790 AORUS ELITE AX", reply)
        self.assertIn("topilmadi", reply.lower())
        self.assertNotIn("Клавиатура", reply)
        self.assertNotIn("H610M", reply)

    def test_grandstream_keypad_without_model_code_asks_for_model(self) -> None:
        fake_ocr = {
            "ok": True,
            "ext": "jpg",
            "method": "local_tesseract_ocr(eng+rus)",
            "text": "GRANDSTREAM\n1 2 3 4 5 6 7 8 9\n2026-12-27",
            "lines": ["GRANDSTREAM", "1 2 3 4 5 6 7 8 9", "2026-12-27"],
            "used_ai": False,
        }
        with patch("v6.engine.extract_text_local", return_value=fake_ocr), patch(
            "v6.engine.analyze_product_image_groq", return_value=None
        ):
            res = self.engine.process_document_bytes("photo.jpg", self.dummy_jpg, session_id="u_gs1")

        self.assertTrue(res["ok"])
        self.assertIn("Grandstream", res["reply"])
        self.assertIn("Aniq modelni tasdiqlay olmadim", res["reply"])
        self.assertNotIn("GXP1610", res["reply"])

    def test_grandstream_exact_model_sticker_zero_token_and_excludes_adapter(self) -> None:
        fake_ocr = {
            "ok": True,
            "ext": "jpg",
            "method": "local_tesseract_ocr(eng+rus)",
            "text": "GRANDSTREAM\nModel: GXP1610",
            "lines": ["GRANDSTREAM", "Model: GXP1610"],
            "used_ai": False,
        }
        with patch("v6.engine.extract_text_local", return_value=fake_ocr), patch(
            "v6.engine.analyze_product_image_groq"
        ) as mock_vis:
            res = self.engine.process_document_bytes("photo.jpg", self.dummy_jpg, session_id="u_gs2")

        mock_vis.assert_not_called()
        self.assertTrue(res["ok"])
        self.assertIn("Grandstream GXP1610", res["reply"])
        self.assertNotIn("Адаптер", res["reply"])

    def test_yandex_station_midi_label_zero_token_and_excludes_case(self) -> None:
        fake_ocr = {
            "ok": True,
            "ext": "jpg",
            "method": "local_tesseract_ocr(eng+rus)",
            "text": "Яндекс Станция Миди",
            "lines": ["Яндекс Станция Миди"],
            "used_ai": False,
        }
        with patch("v6.engine.extract_text_local", return_value=fake_ocr), patch(
            "v6.engine.analyze_product_image_groq"
        ) as mock_vis:
            res = self.engine.process_document_bytes("photo.jpg", self.dummy_jpg, session_id="u_ym1")

        mock_vis.assert_not_called()
        self.assertTrue(res["ok"])
        self.assertIn("Станция Миди", res["reply"])
        self.assertNotIn("Чехол", res["reply"])

    def test_multi_item_quantity_list_photo_still_routes_to_tender(self) -> None:
        fake_ocr = {
            "ok": True,
            "ext": "jpg",
            "method": "local_tesseract_ocr(eng+rus)",
            "text": "2x Palit GeForce RTX 5060 Dual 8GB\n3x Monitor LG 24 IPS 100Hz",
            "lines": [
                "2x Palit GeForce RTX 5060 Dual 8GB",
                "3x Monitor LG 24 IPS 100Hz",
            ],
            "used_ai": False,
        }
        with patch("v6.engine.extract_text_local", return_value=fake_ocr):
            res = self.engine.process_document_bytes("list.jpg", self.dummy_jpg, session_id="u_t1")

        self.assertTrue(res["ok"])
        self.assertIn("TENDER TAHLILI", res["reply"])
        self.assertIn("tender", res)

    def test_vision_not_hardware_returns_polite_message(self) -> None:
        fake_ocr = {"ok": True, "ext": "jpg", "method": "local_tesseract_ocr(eng+rus)", "text": "", "lines": []}
        fake_vision = {
            "ok": True,
            "provider": "groq_vision(qwen/qwen3.8-27b)",
            "image_type": "not_hardware",
            "brand": "",
            "category": "other",
            "model": "",
            "variant": "",
            "full_name": "",
            "visible_text": "",
            "confidence": "high",
            "items": [],
            "input_tokens": 2050,
            "output_tokens": 40,
        }
        with patch("v6.engine.extract_text_local", return_value=fake_ocr), patch(
            "v6.engine.analyze_product_image_groq", return_value=fake_vision
        ):
            res = self.engine.process_document_bytes("selfie.jpg", self.dummy_jpg, session_id="u_nh1")

        self.assertTrue(res["ok"])
        self.assertTrue(res.get("unrecognized_photo"))
        self.assertTrue(res.get("needs_admin_review"))
        self.assertIn("aniqlanmadi", res["reply"].lower())
        self.assertNotIn("TENDER TAHLILI", res["reply"])

    def test_personal_selfie_with_ocr_noise_marks_unrecognized_photo_for_admin_notify(self) -> None:
        """A selfie with random background OCR noise must flag unrecognized_photo=True so bot notifies owner instead of replying awkwardly."""
        fake_ocr = {
            "ok": True,
            "ext": "jpg",
            "method": "local_tesseract_ocr(eng+rus)",
            "text": "16h2",
            "lines": ["16h2"],
            "used_ai": False,
        }
        with patch("v6.engine.extract_text_local", return_value=fake_ocr), patch(
            "v6.engine.analyze_product_image_groq", return_value=None
        ):
            res = self.engine.process_document_bytes("selfie.jpg", self.dummy_jpg, session_id="u_selfie")

        self.assertTrue(res.get("unrecognized_photo"))
        self.assertTrue(res.get("needs_admin_review"))
        self.assertTrue(bool(res.get("notify_admin_reason")))

        empty_ocr = {"ok": True, "ext": "jpg", "method": "local_tesseract_ocr(eng+rus)", "text": "", "lines": []}
        with patch("v6.engine.extract_text_local", return_value=empty_ocr), patch(
            "v6.engine.extract_holiday_ocr_text", return_value=""
        ), patch("v6.engine.analyze_product_image_groq", return_value=None):
            res_empty = self.engine.process_document_bytes("blank.jpg", self.dummy_jpg, session_id="u_blank")

        self.assertFalse(res_empty["ok"])
        self.assertTrue(res_empty.get("unrecognized_photo"))
        self.assertTrue(res_empty.get("needs_admin_review"))

    def test_model_code_and_category_helpers(self) -> None:
        self.assertIn("H610M", extract_model_codes_from_text("GIGABYTE H610M K DDR4 LGA 1700"))
        self.assertNotIn("DDR4", extract_model_codes_from_text("GIGABYTE H610M K DDR4 LGA 1700"))
        self.assertNotIn("LGA1700", extract_model_codes_from_text("GIGABYTE H610M K DDR4 LGA 1700"))
        self.assertEqual(classify_hardware_category("Клавиатура Gigabyte GK-KM6300 (Клава+мышь)", "", "Gigabyte"), "keyboard")
        self.assertEqual(classify_hardware_category("MB Gigabyte H610M K DDR4 LGA1700", "", "Gigabyte"), "mb")

        sig = extract_photo_signals_local(["GIGABYTE", "HBIOM К DORA", "MOTHERBOAR"])
        self.assertEqual(sig["brand"], "Gigabyte")
        self.assertEqual(sig["category"], "mb")
        self.assertIn("H610M", sig["repaired_codes"])
        self.assertIn("K", sig["submodel_tokens"])
        self.assertEqual(sig["ram_type"], "DDR4")


if __name__ == "__main__":
    unittest.main()
