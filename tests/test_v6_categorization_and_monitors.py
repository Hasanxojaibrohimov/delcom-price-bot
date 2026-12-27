"""
Tests for AIDelcom V6 Universal Product Categorization, Supplier Category Auto-Correction,
Monitor Specs & Front-View Verification, No Unconfirmed Warranty/Availability, UZS-Only Pricing,
Stale Card Cache Invalidation, and Zero-Token Search.
"""

from __future__ import annotations

import io
import os
import sqlite3
import tempfile
import unittest

from PIL import Image, ImageDraw

from card_renderer import analyze_monitor_front_view, render_product_card
from catalog import CatalogStore, Product
from image_finder import ImageCandidate, verify_candidate_matches_product
from miniapp_db import classify_product, sanitize_supplier_category_params
from product_cards_db import ProductCardsDB
from specs_extractor import build_product_signature, refine_category
from zero_token_search import ZeroTokenSearchEngine, format_full_specs_message, format_product_caption


def _make_monitor_front_png() -> bytes:
    """Synthetic wide front-facing monitor photo on transparent/white background."""
    im = Image.new("RGBA", (800, 600), (255, 255, 255, 0))
    d = ImageDraw.Draw(im)
    # Bezel (16:9 wide)
    d.rectangle([80, 60, 720, 420], fill=(20, 22, 26, 255))
    # Colorful active display content inside screen
    d.rectangle([95, 75, 705, 400], fill=(40, 120, 210, 255))
    d.rectangle([140, 110, 420, 340], fill=(230, 90, 60, 255))
    d.rectangle([440, 140, 660, 360], fill=(80, 210, 140, 255))
    # Stand
    d.rectangle([380, 420, 420, 500], fill=(30, 32, 36, 255))
    d.rectangle([300, 500, 500, 525], fill=(30, 32, 36, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_monitor_side_jpg() -> bytes:
    """Synthetic narrow side-profile monitor photo on white background (must be rejected!)."""
    im = Image.new("RGB", (800, 800), (255, 255, 255))
    d = ImageDraw.Draw(im)
    # Narrow tall side profile (~180px wide x 560px tall -> fg_aspect ~0.32)
    d.rectangle([340, 100, 400, 520], fill=(35, 35, 38))
    d.rectangle([400, 240, 460, 620], fill=(45, 45, 50))
    d.rectangle([310, 620, 490, 650], fill=(35, 35, 38))
    buf = io.BytesIO()
    im.save(buf, format="JPEG")
    return buf.getvalue()


def _make_monitor_rear_jpg() -> bytes:
    """Synthetic uniformly dark matte rear/back panel of a monitor."""
    im = Image.new("RGB", (800, 640), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([60, 40, 740, 460], fill=(24, 24, 26))
    d.rectangle([375, 460, 425, 560], fill=(28, 28, 30))
    d.rectangle([280, 560, 520, 590], fill=(28, 28, 30))
    buf = io.BytesIO()
    im.save(buf, format="JPEG")
    return buf.getvalue()


class TestUniversalCategorization(unittest.TestCase):
    def test_hp_omen_27qs_g2_is_monitor_even_with_wrong_supplier_category(self) -> None:
        raw_name = (
            'HP - 27" OMEN 27qs G2 [2H] Gaming Monitor, IPS, 1ms, 280 Hz, '
            'QHD (2560 x 1440),HDMI; Audio; USB hub; DisplayPort (AW3V0AA) (маркировка)'
        )
        # Even if supplier puts it under "Ноутбуки", classifier MUST classify as monitor
        self.assertEqual(classify_product(raw_name, params="Ноутбуки", brand="HP"), "monitor")
        self.assertEqual(refine_category(raw_name, params="Ноутбуки", brand="HP"), "monitor")

        cleaned_params, corrected = sanitize_supplier_category_params(raw_name, "Ноутбуки", "HP")
        self.assertTrue(corrected)
        self.assertEqual(cleaned_params, "")

        sig = build_product_signature(raw_name, params="Ноутбуки", brand_hint="HP")
        self.assertEqual(sig.category, "monitor")
        self.assertEqual(sig.category_label, "Monitor")
        self.assertEqual(sig.short_specs, ["27”", "IPS", "280 Hz", "1 ms", "QHD 2560×1440"])
        self.assertNotIn("маркировка", sig.display_name.lower())
        # Must NOT contain fabricated unconfirmed warranty
        for sp in sig.short_specs:
            self.assertNotIn("kafolat", sp.lower())
            self.assertNotIn("noutbuk", sp.lower())
        for k, v in sig.full_specs:
            self.assertNotIn("kafolat", k.lower())
            self.assertNotIn("kafolat", v.lower())

    def test_monitors_across_brands_never_misclassified(self) -> None:
        monitors = [
            'HP - 27" OMEN 27s Gaming Monitor, IPS, 240 Hz, FHD (1920 x 1080), HDMI, DisplayPort (780G5AA)',
            'HP - 34" OMEN 34c G2 [2H] Gaming Monitor, VA, 180 Hz, WQHD (3440 x 1440),HDMI; DisplayPort (AV4C1AA)',
            'Lenovo - 25" LOQ 25-10 Gaming Monitor, IPS, 0.5ms, 280Hz, FHD (1920x1080), 2xHDMI, DP, Tilt, Black (68EFGAC6EU)',
            'LG - 27" 27GS85Q-B UltraGear, IPS, 1mc, 200Hz, QHD (2560×1440), HDMI+Display Port (27GS85Q-B.ADG)',
            'Samsung - 27" LS27FG502SIXCI Odyssey OLED G5 G50SF, OLED, 180Hz, 0.03mc, QHD (2560x1440), HDMI+DP, Black',
            'Lenovo - 32" L32-4e Gaming Monitos, VA, 4ms, 144Hz, FHD (1920x1080), VGA, HDMI, DP, Black (68A9KAC3EU)',
            'Lenovo - 34" L34W-4C Monitos, VA, 1ms, 120Hz, UWQHD (3440x1440), 350 nits, HDMI, DP, White',
            'Lenovo - 27" ThinkVision T27QD-4V, IPS WLED, 120Hz, 4mc, QHD (2560x1440), HDMI+DP+TypeC',
            'BenQ - 27" GW2791P Desktop Monitor, IPS, 120Hz, 5mc, FHD (1920x1080), HDMI+DP, Black',
            'PORTABLE MONITOR ARZOPA Z3FC 16 Inch 2.5k 180hz',
        ]
        for m in monitors:
            self.assertEqual(classify_product(m, params="Ноутбуки"), "monitor", f"Failed monitor: {m}")

    def test_genuine_laptops_stay_laptops_while_aio_peripherals_and_bags_do_not(self) -> None:
        laptops = [
            'HP Omen 16-am0077ci (Intel Core i7-14650HX/ DDR5 24GB/ SSD 1TB/ 16.0 FHD IPS 165Hz/ 8GB RTX 5070/ NoOS/ RU)',
            'HP Omen MAX 16-ah0019ci (Intel Core Ultra 9-275HX / DDR5 64GB/ SSD 2TB/ 16 WQXGA IPS 240hz/ 24GB RTX5090)',
            'GIGABYTE AERO X16 (AMD Ryzen AI 7-350/ DDR5 16GB/ SSD 1TB/ 16.0" QHD IPS 165Hz/ 8GB RTX 5050/ NoOS/ RU)',
            'Lenovo LOQ 15ARP10E (AMD Ryzen 5-150/ DDR5 16GB/ SSD 512GB/ 15.6" FHD IPS 144Hz/ 6GB RTX3050)',
            'ASUS Zenbook Dual Monitor (i9-13900H / 32GB DDR5 / 1TB NVMe / RTX 4060 8GB)',
            'Acer Gadget E10 (AMD Ryzen 5-3500/ DDR4 8GB/ SSD 256GB)',
        ]
        for lp in laptops:
            self.assertEqual(classify_product(lp), "laptop", f"Expected laptop: {lp}")

        # AIO / Monobloks must NOT be laptops
        aios = [
            'Lenovo IdeaCentre AIO 27IRH9 (Intel Core i7-13620H/ DDR5 8GB/ SSD 512GB/ 27" FHD/ wireless keyboard + mouse)',
            'HP OmniStudio X 32-c0011ci (Intel Core Ultra 5-226V/ DDR5 16GB/ SSD 512GB/ 31,5" 4K UHD IPS/ key + mouse)',
            'HP 27-cr1005l (Intel Core Ultra 5-125U/ DDR5 16GB/ SSD 512GB/ 27" FHD IPS/ key + mouse/ NoOS)',
            'Acer Aspire C24A (Intel Core i5-13420H/ DDR4 16GB/ SSD 512GB/ 23.8" FHD IPS/ key+mouse)',
            'Lenovo YOGA 32ILL10 (Intel Core Ultra 7-258V/ LPDDR5X 32GB/ SSD 1TB/ 32" 4K UHD IPS/ RTX 4050)',
            'HP EliteOne 870 G9 (Intel Core i7-14700/ DDR5 16GB/ SSD 512GB/ 27" FHD IPS)',
        ]
        for aio in aios:
            self.assertNotEqual(classify_product(aio), "laptop", f"AIO misclassified as laptop: {aio}")
            self.assertEqual(refine_category(aio), "monoblok", f"Expected monoblok label: {aio}")

        # Peripherals & accessories with gaming sub-brand names
        expected = [
            ("HP OMEN Vector Essential Mouse", "mouse"),
            ("Беспроводная игровая мышь Defender Katana GM-511", "mouse"),
            ("Мышь проводная Redragon PREDATOR M612-RGB", "mouse"),
            ("A4Tech Мышка Bloody R80 PLUS SKULL (к20)", "mouse"),
            ("HP OMEN Encoder Keyboard", "keyboard"),
            ("Lenovo Legion K500 RGB", "keyboard"),
            ("Комбо клавиатура+мышь+коврик Redragon S107-2", "keyboard"),
            ("HP OMEN Headset MINDFRAME PRIME", "headset"),
            ("Подставка для наушников+USB хаб Redragon SCEPTER PRO HA300", "other"),
            ("Lenovo IdeaPad Gaming Cloth Mouse Pad M (285 * 300 * 3 mm)", "other"),
            ("HP Omen Transceptor Backpack", "other"),
            ("FP MAX FOX 850W 80+ Gold Full Modular", "psu"),
            ("Корпус Gamdias ATLAS E2 CG (3 Built-in 120mm ARGB Fans, Customized Monitor for System Information)", "case"),
            ("MB ASUS PRIME B760M-A-CSM DDR5 (support 3 monitors)", "mb"),
            ('SHIP SC5406.11.100 19" 6U Tarmoq shkafi', "other"),
        ]
        for name, exp_cat in expected:
            self.assertEqual(classify_product(name), exp_cat, f"Wrong category for: {name}")


class TestMonitorFrontViewAndCacheInvalidation(unittest.TestCase):
    def test_front_view_analyzer_rejects_side_and_prefers_front_over_rear(self) -> None:
        front = analyze_monitor_front_view(_make_monitor_front_png())
        side = analyze_monitor_front_view(_make_monitor_side_jpg())
        rear = analyze_monitor_front_view(_make_monitor_rear_jpg())

        self.assertTrue(front["ok"])
        self.assertTrue(front["is_front_likely"])
        self.assertFalse(side["ok"])
        self.assertIn("side_profile", side["reason"])
        self.assertTrue(rear["rear_suspected"])
        self.assertGreater(front["front_score"], rear["front_score"])

    def test_verify_candidate_rejects_g1_and_side_urls_for_hp_omen_27qs_g2(self) -> None:
        sig = build_product_signature(
            'HP - 27" OMEN 27qs G2 [2H] Gaming Monitor, IPS, 1ms, 280 Hz, QHD (2560 x 1440) (AW3V0AA)',
            brand_hint="HP",
        )
        prod = {
            "brand": sig.brand,
            "display_name": sig.display_name,
            "model_tokens": sig.model_tokens,
            "color": sig.color,
            "category": sig.category,
        }
        # Front-view G2 studio image -> PASS
        ok_front, sc, _ = verify_candidate_matches_product(
            prod,
            ImageCandidate(
                url="https://neocomputer.md/image/cache/data/Monitors/HP/HP_OMEN_27qs_G2_Black_1-800x800.jpg",
                title="Монитор HP OMEN 27qs G2 Black",
                domain="neocomputer.md",
                source_type="supplier_catalog",
                width=800,
                height=800,
            ),
        )
        self.assertTrue(ok_front)
        self.assertGreaterEqual(sc, 0.85)

        # Side-view URL -> REJECT
        ok_side, _, reason_side = verify_candidate_matches_product(
            prod,
            ImageCandidate(
                url="https://www.hp.com/images/omen-27qs-g2-side-profile.png",
                title="HP OMEN 27qs G2 Gaming Monitor",
                domain="hp.com",
                source_type="manufacturer",
            ),
        )
        self.assertFalse(ok_side)
        self.assertEqual(reason_side, "monitor_non_front_url")

        # Older G1 (missing G2 modifier) -> REJECT
        ok_g1, _, _ = verify_candidate_matches_product(
            prod,
            ImageCandidate(
                url="https://www.hp.com/images/omen-27qs-front.png",
                title="HP OMEN 27qs 240Hz Gaming Monitor",
                domain="hp.com",
                source_type="manufacturer",
            ),
        )
        self.assertFalse(ok_g1)

    def test_stale_card_invalidation_no_unconfirmed_warranty_or_stock_uzs_only_zero_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            st = CatalogStore(state_path=os.path.join(td, "state.json"))
            st.usd_rate = 12400.0
            st.markup_percent = 1.0
            st.currency_display = "UZS"
            monitor_name = (
                'HP - 27" OMEN 27qs G2 [2H] Gaming Monitor, IPS, 1ms, 280 Hz, '
                'QHD (2560 x 1440),HDMI; Audio; USB hub; DisplayPort (AW3V0AA) (маркировка)'
            )
            st.set_source_products(
                "age_xlsx",
                [
                    Product(
                        sku="AW3V0AA",
                        name=monitor_name,
                        brand="HP",
                        model="AW3V0AA",
                        params="Ноутбуки",
                        price=399.0,
                        currency="USD",
                        stock="Bor",  # Unconfirmed text stock!
                        source="Age Computers",
                        price_type="Opt",
                        date="2026-12-27",
                        source_url="Price of Age Computers.xlsx",
                    )
                ],
                "2026-12-27",
            )
            db = ProductCardsDB(os.path.join(td, "cards.db"), os.path.join(td, "cards"))
            db.sync_from_catalog(st)

            # Simulate an OLD corrupted DB card from before the fix (laptop + Rasmiy kafolat bilan + cached file_id)
            prod = db.list_all_for_search()[0]
            old_card = os.path.join(db.cards_dir, f"{prod['product_id']}.jpg")
            render_product_card(_make_monitor_side_jpg(), "HP", prod["display_name"], "Noutbuk", ["Kategoriya: Noutbuk", "Rasmiy kafolat bilan"], output_path=old_card)
            with sqlite3.connect(db.db_path) as conn:
                conn.execute(
                    """
                    UPDATE product_cards SET
                        category='laptop', category_label='Noutbuk',
                        specs_json='["Original HP mahsuloti", "Kategoriya: Noutbuk", "Rasmiy kafolat bilan"]',
                        stock_status='Mavjud (tasdiqlangan)',
                        card_path=?, card_sha256='oldsha', card_size_bytes=50000,
                        telegram_file_id='OLD_BOT_FID', telethon_file_id='OLD_UT_FID',
                        image_verified='verified', original_image_url='https://bad.example/side.jpg'
                    WHERE product_id=?
                    """,
                    (old_card, prod["product_id"]),
                )

            # Running sync_from_catalog MUST fix category, update specs, remove old card, clear file_ids, and clear unconfirmed stock!
            sync_res = db.sync_from_catalog(st)
            self.assertEqual(sync_res["categories_fixed"], 1)
            self.assertEqual(sync_res["cards_invalidated"], 1)
            self.assertFalse(os.path.exists(old_card))

            fixed = db.get_by_id(prod["product_id"])
            self.assertEqual(fixed["category"], "monitor")
            self.assertEqual(fixed["category_label"], "Monitor")
            self.assertEqual(fixed["specs"], ["27”", "IPS", "280 Hz", "1 ms", "QHD 2560×1440"])
            self.assertEqual(fixed["stock_status"], "")
            self.assertEqual(fixed["telegram_file_id"], "")
            self.assertEqual(fixed["telethon_file_id"], "")
            self.assertEqual(fixed["original_image_url"], "")
            self.assertEqual(fixed["image_verified"], "pending")

            # Verify ZeroTokenSearchEngine caption: 0 AI tokens, UZS only, exact specs, no unconfirmed warranty/stock!
            zt = ZeroTokenSearchEngine(st, db)
            res = zt.process_message("HP OMEN 27qs G2", session_id="u_test", is_bot_api=True)
            self.assertEqual(res.mode, "single_card")
            self.assertEqual(res.tokens_used, 0)
            self.assertIn("27” • IPS • 280 Hz • 1 ms • QHD 2560×1440", res.caption)
            self.assertIn("so'm", res.caption)
            self.assertNotIn("$", res.caption)
            self.assertNotIn("USD", res.caption)
            self.assertNotIn("Noutbuk", res.caption)
            self.assertNotIn("kafolat", res.caption.lower())
            self.assertNotIn("tasdiqlangan", res.caption.lower())
            self.assertNotIn("Mavjudligi", res.caption)

            full_msg = format_full_specs_message(fixed)
            self.assertIn("so'm", full_msg)
            self.assertNotIn("$", full_msg)
            self.assertNotIn("kafolat", full_msg.lower())
            self.assertNotIn("Mavjudligi", full_msg)


if __name__ == "__main__":
    unittest.main()
