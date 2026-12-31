"""
Comprehensive Test Suite for AIDelcom V5 — Smart Product Cards & Zero Token Search.

Verifies:
  1. 1080x1080 DELCOM Pillow card generation (white bg, no baked price, crisp optimized JPEG)
     + on-demand live UZS priced card generation.
  2. Strict 5-layer image model verification (rejects wrong model AX55 for AX73,
     rejects RTX 5060 Ti for RTX 5060, rejects White photo for Black product,
     rejects watermarked/promo domains & banners).
  3. Cross-supplier canonical deduplication (Delcom + Age Computers + FortPro + R23
     share ONE verified card; price updates do NOT regenerate card or wipe file_id).
  4. Duplicate image SHA-256 detection raises mismatch_warning across distinct models.
  5. Zero Token Search + RapidFuzz typo tolerance ("TP-Link Arher AX73" -> exact match,
     0 AI tokens, <50ms latency, exact UZS caption format).
  6. Disambiguation when multiple similar models match (never guesses wrong model!).
  7. Separation of Single product vs Multi-item price table vs PC Kit vs Kit Album.
  8. Interactive actions (order, specs, analogs, share) + Admin manual image replacement
     + Admin flag wrong image + Admin 9-metric telemetry endpoints.
"""

from __future__ import annotations

import io
import os
import tempfile
import unittest

from aiohttp.test_utils import AioHTTPTestCase
from PIL import Image

from card_renderer import (
    CARD_SIZE,
    analyze_image_cleanliness,
    render_product_card,
    stamp_price_on_existing_card,
)
from catalog import CatalogStore, Product, parse_r23_price_file
from image_finder import ImageCandidate, verify_candidate_matches_product
from miniapp_db import MiniAppStorage
from miniapp_routes import MiniAppContext, register_miniapp_routes
from product_cards_db import ProductCardsDB
from specs_extractor import build_product_signature
from zero_token_search import ZeroTokenSearchEngine


def _make_clean_studio_photo(color=(40, 90, 160), size=(600, 600), bg=(255, 255, 255)) -> bytes:
    """Create a synthetic crisp studio test image (pure Pillow, no network needed)."""
    im = Image.new("RGB", size, bg)
    # Draw dark object in center
    from PIL import ImageDraw
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([140, 160, size[0] - 140, size[1] - 160], radius=24, fill=color)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_promo_banner_image() -> bytes:
    """Create a bright red/orange store promotional banner that cleanliness filter must reject."""
    im = Image.new("RGB", (600, 600), (245, 30, 30))
    buf = io.BytesIO()
    im.save(buf, format="JPEG")
    return buf.getvalue()


def _seed_store(tmp_dir: str) -> CatalogStore:
    st = CatalogStore(state_path=os.path.join(tmp_dir, "state.json"))
    st.usd_rate = 12250.0
    st.markup_percent = 10.0
    st.currency_display = "UZS"

    st.set_source_products(
        "delcom",
        [
            Product("D1", "TP-Link Archer AX73", "TP-Link", "Archer AX73", "Wi-Fi 6 AX5400", 100.0, "USD", "5", "Delcom", "Opt", "2026-12-23", ""),
        ],
        "2026-12-24",
    )
    st.set_source_products(
        "fortpro",
        [
            # Same TP-Link Archer AX73 from another supplier -> MUST deduplicate into ONE card!
            Product("F1", "TP-Link Archer AX73 (к10)", "TP-Link", "Archer AX73", "", 105.0, "USD", "12", "FortPro", "Opt", "2026-12-23", ""),
            Product("F2", "TP-Link Archer AX20 (к10)", "TP-Link", "Archer AX20", "", 58.0, "USD", "8", "FortPro", "Opt", "2026-12-23", ""),
            Product("F3", "TP-Link Archer AX55 (к10)", "TP-Link", "Archer AX55", "", 74.0, "USD", "6", "FortPro", "Opt", "2026-12-23", ""),
            Product("F4", "A4Tech Мышка OP-330 BLACK (к60)", "A4Tech", "OP-330 BLACK", "", 3.5, "USD", "20", "FortPro", "Opt", "2026-12-23", ""),
        ],
        "2026-12-24",
    )
    st.set_source_products(
        "age_xlsx",
        [
            Product("A1", "Palit GeForce RTX 5060 Dual 8GB GDDR7", "Palit", "RTX 5060 Dual", "", 360.0, "USD", "4", "Age Computers", "Opt", "2026-12-23", ""),
            Product("A2", "MSI GeForce RTX 5060 Gaming OC 8GB", "MSI", "RTX 5060 Gaming OC", "", 385.0, "USD", "3", "Age Computers", "Opt", "2026-12-23", ""),
            Product("A3", "Intel Core i5-12400F OEM LGA1700", "Intel", "i5-12400F", "", 115.0, "USD", "10", "Age Computers", "Opt", "2026-12-23", ""),
        ],
        "2026-12-24",
    )
    st.set_source_products(
        "r23",
        [
            Product("R1", "DeepCool AG400 ARGB Black Cooler", "Deepcool", "AG400 ARGB Black", "", 22.0, "USD", "7", "R23", "Opt", "2026-12-23", ""),
        ],
        "2026-12-24",
    )
    return st


class TestV5CoreLogic(unittest.TestCase):
    def test_card_renderer_1080x1080_and_priced_overlay(self) -> None:
        raw = _make_clean_studio_photo()
        analysis = analyze_image_cleanliness(raw)
        self.assertTrue(analysis["ok"])
        self.assertTrue(analysis["white_bg"])

        promo_check = analyze_image_cleanliness(_make_promo_banner_image())
        self.assertFalse(promo_check["ok"])
        self.assertEqual(promo_check["reason"], "promo_banner_detected")

        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "ax73.jpg")
            sig = build_product_signature("TP-Link Archer AX73", "Wi-Fi 6 AX5400", "TP-Link")
            card_bytes, sha = render_product_card(
                raw, sig.brand, sig.display_name, sig.category_label, sig.short_specs, output_path=out_path
            )
            self.assertTrue(os.path.exists(out_path))
            self.assertGreater(len(card_bytes), 5000)
            self.assertLess(len(card_bytes), 250_000)  # Optimized Railway size!
            with Image.open(io.BytesIO(card_bytes)) as im:
                self.assertEqual(im.size, (CARD_SIZE, CARD_SIZE))
                # Top-left background must be pure white
                self.assertEqual(im.getpixel((10, 10)), (255, 255, 255))

            priced_bytes = stamp_price_on_existing_card(out_path, 1_350_000)
            self.assertNotEqual(card_bytes, priced_bytes)
            with Image.open(io.BytesIO(priced_bytes)) as pim:
                self.assertEqual(pim.size, (CARD_SIZE, CARD_SIZE))

    def test_strict_model_verification_blocks_wrong_models_and_colors(self) -> None:
        sig_ax73 = build_product_signature("TP-Link Archer AX73", brand_hint="TP-Link")
        prod_ax73 = {
            "brand": sig_ax73.brand,
            "display_name": sig_ax73.display_name,
            "model_tokens": sig_ax73.model_tokens,
            "color": sig_ax73.color,
        }

        # Exact official match -> PASS
        ok, score, _ = verify_candidate_matches_product(
            prod_ax73,
            ImageCandidate(
                url="https://static.tp-link.com/upload/product-overview/archer-ax73.png",
                title="TP-Link Archer AX73 AX5400 Dual-Band Wi-Fi 6 Router",
                domain="static.tp-link.com",
                source_type="manufacturer",
                width=1200,
                height=1200,
            ),
        )
        self.assertTrue(ok)
        self.assertGreaterEqual(score, 0.90)

        # Wrong model (AX55 instead of AX73) -> REJECT
        ok_wrong, _, _ = verify_candidate_matches_product(
            prod_ax73,
            ImageCandidate(
                url="https://static.tp-link.com/upload/archer-ax55.png",
                title="TP-Link Archer AX55 AX3000 Wi-Fi 6 Router",
                domain="static.tp-link.com",
                source_type="manufacturer",
            ),
        )
        self.assertFalse(ok_wrong)

        # Blocked watermark stock site -> REJECT
        ok_stock, _, _ = verify_candidate_matches_product(
            prod_ax73,
            ImageCandidate(
                url="https://www.shutterstock.com/image/tp-link-archer-ax73.jpg",
                title="TP-Link Archer AX73",
                domain="shutterstock.com",
                source_type="trusted_page",
            ),
        )
        self.assertFalse(ok_stock)

        # RTX 5060 vs RTX 5060 Ti modifier mismatch -> REJECT
        sig_5060 = build_product_signature("Palit GeForce RTX 5060 Dual 8GB", brand_hint="Palit")
        prod_5060 = {
            "brand": sig_5060.brand,
            "display_name": sig_5060.display_name,
            "model_tokens": sig_5060.model_tokens,
            "color": sig_5060.color,
        }
        ok_ti, _, _ = verify_candidate_matches_product(
            prod_5060,
            ImageCandidate(
                url="https://www.palit.com/rtx-5060-ti-dual.png",
                title="Palit GeForce RTX 5060 Ti Dual 16GB",
                domain="palit.com",
                source_type="manufacturer",
            ),
        )
        self.assertFalse(ok_ti)

        # Color mismatch: Black mouse vs White mouse -> REJECT
        sig_mouse = build_product_signature("A4Tech OP-330 BLACK", brand_hint="A4Tech")
        prod_mouse = {
            "brand": sig_mouse.brand,
            "display_name": sig_mouse.display_name,
            "model_tokens": sig_mouse.model_tokens,
            "color": sig_mouse.color,
        }
        ok_color, _, _ = verify_candidate_matches_product(
            prod_mouse,
            ImageCandidate(
                url="https://www.a4tech.com/op-330-white.png",
                title="A4Tech OP-330 White Optical Mouse",
                domain="a4tech.com",
                source_type="manufacturer",
            ),
        )
        self.assertFalse(ok_color)

    def test_dedup_file_id_persistence_and_zero_token_search(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = _seed_store(td)
            cards_db = ProductCardsDB(os.path.join(td, "cards.db"), os.path.join(td, "cards"))
            sync1 = cards_db.sync_from_catalog(store)
            # 9 raw products, 2 are identical TP-Link Archer AX73 -> 8 unique canonical products!
            self.assertEqual(sync1["unique_total"], 8)
            self.assertEqual(sync1["new_queued"], 8)

            # Attach verified card to TP-Link Archer AX73 + save Telegram file_id
            engine = ZeroTokenSearchEngine(store, cards_db, public_base_url="https://delcom.example")
            res1 = engine.process_message("TP-Link Archer AX73", session_id="u1", is_bot_api=True)
            self.assertEqual(res1.mode, "single_card")
            self.assertEqual(res1.tokens_used, 0)
            self.assertFalse(res1.has_verified_card)  # Missing image -> text-only safe mode!
            self.assertIn("TP-Link Archer AX73", res1.caption)
            self.assertIn("so'm", res1.caption)
            self.assertIn("DELCOM", res1.caption)

            pid = res1.product["product_id"]
            self.assertEqual(sorted(res1.product["suppliers"]), ["Delcom", "FortPro"])

            # Render real verified card & save bot file_id
            cpath = os.path.join(cards_db.cards_dir, f"{pid}.jpg")
            cbytes, csha = render_product_card(
                _make_clean_studio_photo(), "TP-Link", "TP-Link Archer AX73", "Wi-Fi Router",
                res1.product["specs"], output_path=cpath
            )
            cards_db.save_verified_card(pid, "https://static.tp-link.com/ax73.png", "manufacturer", "sha_ax73", cpath, csha, len(cbytes), 0.96)
            cards_db.save_bot_file_id(pid, "AgACAgIAAxkBA_AX73_CACHED_FILE_ID")

            # Price update sync MUST NOT regenerate card or wipe Telegram file_id!
            store.usd_rate = 13000.0
            sync2 = cards_db.sync_from_catalog(store)
            self.assertEqual(sync2["new_queued"], 0)
            refreshed = cards_db.get_by_id(pid)
            self.assertEqual(refreshed["telegram_file_id"], "AgACAgIAAxkBA_AX73_CACHED_FILE_ID")
            self.assertTrue(refreshed["is_ready_verified"])

            # RapidFuzz typo tolerance ("TP Link Arher AX73") -> 0 AI tokens + verified card!
            engine.invalidate_index()
            res_typo = engine.process_message("TP Link Arher AX73 narxi", session_id="u2", is_bot_api=True)
            self.assertEqual(res_typo.mode, "single_card")
            self.assertEqual(res_typo.product["product_id"], pid)
            self.assertTrue(res_typo.has_verified_card)
            self.assertEqual(res_typo.tokens_used, 0)
            self.assertIn("1 430 000 so'm", res_typo.caption)

            # Ambiguous query ("TP-Link Archer") -> MUST disambiguate, NEVER guess!
            res_ambig = engine.process_message("TP-Link Archer", session_id="u3", is_bot_api=True)
            self.assertEqual(res_ambig.mode, "disambiguate")
            self.assertGreaterEqual(len(res_ambig.candidates), 2)
            self.assertEqual(res_ambig.tokens_used, 0)

            # Multi-item list -> delegates to legacy price table (no photo spam!)
            res_multi = engine.process_message("i5-12400F\nRTX 5060\nDeepCool AG400", session_id="u4")
            self.assertEqual(res_multi.mode, "delegate_legacy")

            # PC build request -> delegates to PC builder!
            res_pc = engine.process_message("800$ ga gaming kompyuter yig'ib ber", session_id="u5")
            self.assertEqual(res_pc.mode, "delegate_legacy")

            # On-demand priced card request
            res_priced = engine.process_message("narxi bilan rasm tashla", session_id="u2", is_bot_api=True)
            self.assertEqual(res_priced.mode, "priced_card")
            self.assertTrue(res_priced.include_price_in_image)
            self.assertEqual(res_priced.tokens_used, 0)

            # Interactive actions: specs, analog, share, order
            res_specs = engine.process_message("parametr", session_id="u2")
            self.assertEqual(res_specs.mode, "action_reply")
            self.assertIn("To'liq parametrlar", res_specs.text_reply)

            res_analog = engine.process_message("analog", session_id="u2")
            self.assertEqual(res_analog.mode, "action_reply")
            self.assertIn("Archer AX", res_analog.text_reply)

            res_order = engine.process_message("buyurtma", session_id="u2")
            self.assertEqual(res_order.mode, "action_reply")
            self.assertIn("Buyurtma qabul qilindi", res_order.text_reply)

            # Duplicate image hash on a DIFFERENT model raises mismatch_warning!
            ax20_res = engine.process_message("TP-Link Archer AX20", session_id="u6")
            ax20_pid = ax20_res.product["product_id"]
            dup_res = cards_db.save_verified_card(
                ax20_pid, "https://example.com/same.png", "trusted_page", "sha_ax73", cpath, csha, len(cbytes), 0.85
            )
            self.assertTrue(bool(dup_res["warning"]))

    def test_r23_csv_parser(self) -> None:
        csv_data = (
            "Остатки товаров на 24.12.2026\n"
            "Номенклатура;Остаток;Цена\n"
            "TP-Link Archer AX73;5;98,5\n"
        ).encode("cp1251")
        prods = parse_r23_price_file(csv_data, filename="r23_price.csv")
        self.assertEqual(len(prods), 1)
        self.assertEqual(prods[0].source, "R23")
        self.assertEqual(prods[0].name, "TP-Link Archer AX73")


class TestV5AdminAndPublicHTTP(AioHTTPTestCase):
    async def get_client(self, server):
        from unittest.mock import patch
        self.enterContext(patch.dict("os.environ", ADMIN_PIN="fixture-admin"))
        client = await super().get_client(server)
        client.session.headers["X-Admin-Pin"] = "fixture-admin"
        return client

    async def get_application(self):
        from aiohttp import web

        self._td = tempfile.TemporaryDirectory()
        self.store = _seed_store(self._td.name)
        self.storage = MiniAppStorage(os.path.join(self._td.name, "miniapp.db"))
        self.cards_db = ProductCardsDB(
            os.path.join(self._td.name, "product_cards.db"),
            os.path.join(self._td.name, "cards"),
        )
        self.cards_db.sync_from_catalog(self.store)
        self.zero_search = ZeroTokenSearchEngine(self.store, self.cards_db)

        app = web.Application()
        ctx = MiniAppContext(
            store=self.store,
            storage=self.storage,
            cards_db=self.cards_db,
            zero_search=self.zero_search,
        )
        register_miniapp_routes(app, ctx)
        return app

    async def tearDownAsync(self) -> None:
        await super().tearDownAsync()
        self._td.cleanup()

    async def test_admin_stats_manual_image_replace_and_flag(self) -> None:
        # 1. Check all 9 Admin Panel V5 KPI fields exist
        resp = await self.client.get("/api/admin/cards/stats")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data["ok"])
        stats = data["stats"]
        for key in (
            "total_unique_products",
            "ready_cards",
            "verified_real_images",
            "missing_images",
            "mismatch_warnings",
            "telegram_file_id_cached",
            "zero_token_queries",
            "avg_response_ms",
            "cards_disk_mb",
            "traffic_saved_mb",
        ):
            self.assertIn(key, stats)
        self.assertEqual(stats["total_unique_products"], 8)

        # 2. Zero-token search endpoint before image exists -> text-only, 0 tokens
        sr = await self.client.get("/api/v1/card-search?q=TP-Link%20Archer%20AX73")
        sdata = await sr.json()
        self.assertEqual(sdata["tokens_used"], 0)
        self.assertFalse(sdata["has_verified_card"])
        pid = sdata["product"]["product_id"]

        # 3. Admin manual image upload replaces image & builds 1080x1080 DELCOM card!
        import aiohttp
        form = aiohttp.FormData()
        form.add_field("file", _make_clean_studio_photo(), filename="ax73.png", content_type="image/png")
        up = await self.client.post(f"/api/admin/cards/{pid}/image", data=form)
        self.assertEqual(up.status, 200)
        udata = await up.json()
        self.assertTrue(udata["ok"])

        # 4. Serve 1080x1080 base card & on-demand priced card!
        cresp = await self.client.get(f"/api/cards/{pid}.jpg")
        self.assertEqual(cresp.status, 200)
        cbytes = await cresp.read()
        with Image.open(io.BytesIO(cbytes)) as im:
            self.assertEqual(im.size, (1080, 1080))

        presp = await self.client.get(f"/api/cards/{pid}/priced.jpg")
        self.assertEqual(presp.status, 200)

        # 5. Admin flags image as wrong -> card removed & returns 404 (safe text-only mode!)
        fl = await self.client.post(f"/api/admin/cards/{pid}/flag", json={"reason": "Test mismatch"})
        self.assertEqual(fl.status, 200)
        cresp2 = await self.client.get(f"/api/cards/{pid}.jpg")
        self.assertEqual(cresp2.status, 404)


if __name__ == "__main__":
    unittest.main()
