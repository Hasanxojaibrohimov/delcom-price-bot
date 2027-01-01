"""Comprehensive verification suite for AIDelcom V7 (01.01.2027 audit: P0, P1, P2)."""

from __future__ import annotations

import base64
import gzip
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

import bot
from ai_router import SmartModelRouter
from card_renderer import live_stock_label, render_live_product_card
from catalog import (
    CatalogStore,
    Product,
    TASHKENT_TZ,
    match_holiday_greeting,
    normalize_hardware_query,
    resolve_canonical_query_alias,
)
from miniapp_db import MiniAppStorage, check_build_compatibility, extract_specs
from miniapp_routes import MiniAppContext, register_miniapp_routes
from pc_builder import build_pc_for_budget, format_customer_build
from product_cards_db import ProductCardsDB
from smart_cache import APIGuard, SmartCacheStore
from tg_bot_api import TelegramBotAPIRunner, build_start_keyboard
from v6.agent_hub import AIDelcomAgentHub
from v6.free_model_pool import select_free_models
from v6.supplier_snapshots import load_darian
from zero_token_search import ZeroTokenSearchEngine, format_product_caption


def _make_darian_blob(items, dt_str, confirmed_str):
    payload = {"date": dt_str, "confirmed": confirmed_str, "items": items}
    return base64.b64encode(gzip.compress(json.dumps(payload).encode("utf-8"))).decode("ascii")


def _seed_pc_inventory(store: CatalogStore, today: str) -> None:
    store.usd_rate = 12250.0
    store.markup_percent = 10.0
    store.currency_display = "UZS"
    store.auto_reply_enabled = True
    store.set_source_products(
        "delcom",
        [
            Product("CPU-12400", "Intel Core i5-12400F LGA1700", "Intel", "i5-12400F", "CPU", 105, "USD", "8", "Delcom", "Opt", today, ""),
            Product("CPU-12100", "Intel Core i3-12100 LGA1700", "Intel", "i3-12100", "CPU", 95, "USD", "6", "Delcom", "Opt", today, ""),
            Product("CPU-5600", "AMD Ryzen 5 5600 AM4", "AMD", "Ryzen 5 5600", "CPU", 98, "USD", "7", "Delcom", "Opt", today, ""),
            Product("CPU-5600G", "AMD Ryzen 5 5600G AM4", "AMD", "Ryzen 5 5600G", "CPU", 110, "USD", "5", "Delcom", "Opt", today, ""),
            Product("MB-H610", "MB Gigabyte H610M K DDR4 LGA1700", "Gigabyte", "H610M K", "MB", 68, "USD", "10", "Delcom", "Opt", today, ""),
            Product("MB-B550", "MB MSI B550M PRO-VDH DDR4 AM4", "MSI", "B550M PRO-VDH", "MB", 78, "USD", "6", "Delcom", "Opt", today, ""),
            Product("RAM-16", "Kingston Fury Beast 16GB DDR4 3200MHz", "Kingston", "16GB DDR4", "RAM", 32, "USD", "20", "Delcom", "Opt", today, ""),
            Product("RAM-32", "Kingston Fury Beast 32GB (2x16GB) DDR4 3200MHz", "Kingston", "32GB DDR4", "RAM", 62, "USD", "12", "Delcom", "Opt", today, ""),
            Product("SSD-512", "Kingston NV2 512GB M.2 NVMe SSD", "Kingston", "NV2 512GB", "SSD", 35, "USD", "15", "Delcom", "Opt", today, ""),
            Product("SSD-1TB", "Kingston NV3 1TB M.2 NVMe SSD", "Kingston", "NV3 1TB", "SSD", 58, "USD", "10", "Delcom", "Opt", today, ""),
            Product("GPU-4060", "Palit GeForce RTX 4060 Dual 8GB", "Palit", "RTX 4060", "GPU", 295, "USD", "5", "Delcom", "Opt", today, ""),
            Product("GPU-5060", "MSI GeForce RTX 5060 Ventus 2X 8GB", "MSI", "RTX 5060", "GPU", 340, "USD", "4", "Delcom", "Opt", today, ""),
            Product("PSU-650", "DeepCool PF650 650W 80+ PSU", "DeepCool", "PF650", "PSU", 48, "USD", "10", "Delcom", "Opt", today, ""),
            Product("PSU-750", "DeepCool PK750D 750W 80+ Bronze PSU", "DeepCool", "PK750D", "PSU", 62, "USD", "8", "Delcom", "Opt", today, ""),
            Product("CLR-AG400", "PCCooler Paladin 400 Air Cooler 180W", "PCCooler", "Paladin 400", "Cooler", 20, "USD", "12", "Delcom", "Opt", today, ""),
            Product("CASE-ATX", "FP MAX Mid-Tower ATX Gaming Case", "FP MAX", "Mid-Tower ATX", "Case", 36, "USD", "9", "Delcom", "Opt", today, ""),
        ],
        today,
    )


class V7Jan2027AuditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.today = datetime.now(TASHKENT_TZ).date().isoformat()
        self.cache = SmartCacheStore(os.path.join(self.tmpdir.name, "cache.db"))
        self.store = CatalogStore(os.path.join(self.tmpdir.name, "state.json"), cache_store=self.cache)
        self.store.currency_display = "UZS"
        self.store.auto_reply_enabled = True
        self.cards_db = ProductCardsDB(
            os.path.join(self.tmpdir.name, "cards.db"),
            os.path.join(self.tmpdir.name, "cards"),
        )
        self.storage = MiniAppStorage(os.path.join(self.tmpdir.name, "miniapp.db"))

    # ------------------------------------------------------------------
    # P0: Darian E153 strictly 74 monitors only
    # ------------------------------------------------------------------
    def test_p0_darian_e153_imports_strictly_74_monitors_and_excludes_other_goods(self) -> None:
        monitors = [
            [f"E153-{i:03d}", f'Samsung Odyssey 24" IPS Monitor S{i}', "Samsung", f"S{i}", 110 + i]
            for i in range(74)
        ]
        other_goods = [
            ["E153-TV1", 'Samsung Smart TV 55" 4K', "Samsung", "UE55", 450],
            ["E153-KB1", "Logitech K120 Keyboard", "Logitech", "K120", 12],
            ["E153-BR1", "Kronshteyn Monitor Bracket NB F80", "NB", "F80", 22],
            ["E153-RT1", "TP-Link Archer C6 Router", "TP-Link", "Archer C6", 35],
        ]
        blob_mixed = _make_darian_blob(monitors + other_goods, self.today, self.today)
        with patch.dict(os.environ, {"DARIAN_E153_GZ": blob_mixed}):
            load_darian(self.store, self.today)

        self.assertEqual(self.store.counts()["darian"], 74)
        darian_items = self.store.by_source["darian"]
        self.assertTrue(all(p.params == "Monitor" for p in darian_items))
        self.assertTrue(all(p.sku.startswith("E153-") for p in darian_items))
        skus = {p.sku for p in darian_items}
        for bad in ("E153-TV1", "E153-KB1", "E153-BR1", "E153-RT1"):
            self.assertNotIn(bad, skus)

        # If a non-monitor replaces one of the 74 monitors (only 73 real monitors), feed is rejected
        store2 = CatalogStore(os.path.join(self.tmpdir.name, "state2.json"))
        blob_incomplete = _make_darian_blob(monitors[:73] + [other_goods[0]], self.today, self.today)
        with patch.dict(os.environ, {"DARIAN_E153_GZ": blob_incomplete}):
            load_darian(store2, self.today)
        self.assertEqual(store2.counts()["darian"], 0)

    # ------------------------------------------------------------------
    # P0: Single product returns DELCOM-branded white-background original photo card
    # ------------------------------------------------------------------
    async def test_p0_single_product_returns_white_bg_delcom_original_photo_card(self) -> None:
        # Same product carried by 2 suppliers (tests multi-supplier canonical dedup too)
        self.store.set_source_products(
            "delcom",
            [Product("DEL-AX73", "TP-Link Archer AX73 Wi-Fi 6 Router", "TP-Link", "Archer AX73", "Wi-Fi 6", 108, "USD", "5", "Delcom", "Opt", self.today, "")],
            self.today,
        )
        self.store.set_source_products(
            "age_xlsx",
            [Product("AGE-AX73", "TP-Link Archer AX73 Wi-Fi 6 Router", "TP-Link", "Archer AX73", "Wi-Fi 6", 104, "USD", "12", "Age Computers", "Opt", self.today, "")],
            self.today,
        )
        self.cards_db.sync_from_catalog(self.store)
        row = self.cards_db.list_all_for_search()[0]

        # Raw non-template studio photo with off-white (240, 240, 240) border and dark product center
        raw_path = os.path.join(self.tmpdir.name, "cards", f"{row['product_id']}_raw.jpg")
        os.makedirs(os.path.dirname(raw_path), exist_ok=True)
        img = Image.new("RGB", (720, 540), (238, 238, 238))
        img.paste((25, 35, 55), (200, 140, 520, 400))
        img.save(raw_path, format="JPEG")
        self.cards_db.save_verified_card(
            product_id=row["product_id"],
            original_image_url="https://static.tp-link.com/archer-ax73.jpg",
            image_source="manufacturer",
            image_sha256="sha_ax73",
            verification_score=0.98,
            card_path=raw_path,
            card_sha256="card_ax73",
            card_size_bytes=os.path.getsize(raw_path),
        )

        fresh = self.cards_db.get_by_id(row["product_id"])
        card_bytes = render_live_product_card(fresh, int(fresh["price_uzs"]))
        with Image.open(io.BytesIO(card_bytes)) as rendered:
            self.assertEqual(rendered.size, (1080, 1350))
            # Pure white background corners
            self.assertGreaterEqual(min(rendered.getpixel((10, 10))), 250)
            self.assertGreaterEqual(min(rendered.getpixel((1068, 10))), 250)
            # DELCOM dark logo square drawn at top-left (x=56..104, y=40..88)
            self.assertLess(max(rendered.getpixel((62, 64))), 80)
            # Original product pixels preserved in showcase center
            self.assertLess(max(rendered.getpixel((540, 495))), 100)

        # Multi-supplier identical title still resolves to 1 card in bot._catalog_reply_cards
        with patch.object(bot, "store", self.store), patch.object(bot, "cards_db", self.cards_db):
            resolved = bot._catalog_reply_cards("Assalomu alaykum!\n\n• TP-Link Archer AX73 Wi-Fi 6 Router\n   💰 Narxi: 1 408 000 so'm", 1)
            self.assertEqual(len(resolved), 1)
            self.assertEqual(resolved[0]["product_id"], row["product_id"])

        # Bot API single-product search sends sendPhoto with DELCOM card and UZS-only caption
        zsearch = ZeroTokenSearchEngine(self.store, self.cards_db)
        runner = TelegramBotAPIRunner(self.store, self.storage, self.cards_db, zsearch)
        runner._api_call = AsyncMock(return_value={"ok": True})
        await runner._handle_message(
            None,
            "tok",
            {"chat": {"id": 101, "type": "private"}, "from": {"id": 101}, "text": "TP-Link Archer AX73 narxi"},
            is_business=False,
        )
        self.assertEqual(runner._api_call.await_args.args[2], "sendPhoto")
        fields = {opts["name"]: value for opts, _, value in runner._api_call.await_args.kwargs["form"]._fields}
        self.assertIn("so'm", fields["caption"])
        self.assertNotIn("$", fields["caption"])
        self.assertNotIn("USD", fields["caption"])

    # ------------------------------------------------------------------
    # P1: Holiday text & photo greetings (including captioned postcards)
    # ------------------------------------------------------------------
    async def test_p1_holiday_text_and_captioned_photo_greetings(self) -> None:
        cases = [
            ("Yangi 2027 yilingiz bilan!", "new_year", "Yangi yil bilan"),
            ("2027-yil bilan!", "new_year", "Yangi yil bilan"),
            ("С Новым 2027 годом!", "new_year", "Новым годом"),
            ("Happy New Year 2027!", "new_year", "Happy New Year"),
            ("Juma muborak bo'lsin!", "juma", "Juma ayyomi"),
            ("Ramazon Hayitingiz muborak!", "eid", "Hayit ayyomi"),
            ("Navro'z bayramingiz muborak!", "navroz", "Navro‘z"),
        ]
        for msg, expected_key, expected_substr in cases:
            hit = match_holiday_greeting(msg)
            self.assertIsNotNone(hit, f"Missed holiday greeting: {msg}")
            self.assertEqual(hit[0], expected_key)
            self.assertIn(expected_substr, hit[1])

        # Must never hijack real hardware price query
        self.assertIsNone(match_holiday_greeting("Yangi yilingiz bilan! TP-Link Archer AX73 narxi qancha?"))

        # Holiday postcard photo sent with a short greeting caption ("Assalomu alaykum") must still OCR & reply
        zsearch = ZeroTokenSearchEngine(self.store, self.cards_db)
        runner = TelegramBotAPIRunner(self.store, self.storage, self.cards_db, zsearch)
        runner._api_call = AsyncMock(return_value={"ok": True})
        runner._download_file_bytes = AsyncMock(return_value=b"fake-postcard-jpg")
        photo_msg = {
            "chat": {"id": 202, "type": "private"},
            "from": {"id": 202},
            "caption": "Assalomu alaykum",
            "photo": [{"file_id": "holiday_card_1", "file_size": 12000}],
        }
        with patch("tg_bot_api.extract_holiday_ocr_text", return_value="Yangi 2027 yilingiz bilan!"):
            await runner._handle_message(None, "tok", photo_msg, is_business=False)
        runner._api_call.assert_awaited()
        sent_text = runner._api_call.await_args.args[3]["text"]
        self.assertIn("Yangi yil bilan", sent_text)

    # ------------------------------------------------------------------
    # P1: Wi-Fi Router Smart Search & Typo Detection (Telegram + Mini App)
    # ------------------------------------------------------------------
    async def test_p1_wifi_router_smart_search_and_typo_detection(self) -> None:
        self.store.set_source_products(
            "delcom",
            [
                Product("R1", "TP-Link TL-WR840N Wi-Fi Router 300Mbps", "TP-Link", "TL-WR840N", "Router", 14, "USD", "10", "Delcom", "Opt", self.today, ""),
                Product("R2", "TP-Link Archer AX73 AX5400 Dual-Band Wi-Fi 6 Router", "TP-Link", "Archer AX73", "Router", 105, "USD", "6", "Delcom", "Opt", self.today, ""),
                Product("R3", "Mercusys MR20 AC750 Dual-Band Router", "Mercusys", "MR20", "Router", 19, "USD", "8", "Delcom", "Opt", self.today, ""),
                Product("R4", "MikroTik hAP ac2 Router", "MikroTik", "hAP ac2", "Router", 65, "USD", "4", "Delcom", "Opt", self.today, ""),
                Product("MB1", "MB Gigabyte H610M D3H WIFI DDR4 LGA1700", "Gigabyte", "H610M D3H WIFI", "MB", 85, "USD", "5", "Delcom", "Opt", self.today, ""),
            ],
            self.today,
        )
        self.cards_db.sync_from_catalog(self.store)
        zsearch = ZeroTokenSearchEngine(self.store, self.cards_db)

        # Typo normalization checks
        self.assertEqual(normalize_hardware_query("vayfay roter"), "wifi router")
        self.assertEqual(normalize_hardware_query("tipilink rouetr 840"), "tp-link router 840")
        self.assertEqual(normalize_hardware_query("arher ax73"), "archer ax73")
        self.assertEqual(resolve_canonical_query_alias("tplink840")["canonical_label"], "TP-Link TL-WR840N")
        # Motherboard with WIFI must NOT be misclassified as router
        self.assertNotEqual(resolve_canonical_query_alias("H610M D3H WIFI")["category"], "router")

        # Zero-token search handles router typos cleanly and never returns motherboard
        for q in ("vayfay roter 840", "tplink840", "tipilink rouetr 840", "arher ax73", "merkusys mr20", "mikrotek hap ac2"):
            hits = zsearch.search_candidates(q, limit=5)
            self.assertTrue(hits, f"Expected router match for typo query: {q}")
            self.assertTrue(all("H610M" not in h[1]["display_name"] for h in hits), f"Motherboard leaked for {q}")

        # Motherboard with WIFI still found properly
        mb_hits = zsearch.search_candidates("H610M D3H WIFI", limit=3)
        self.assertTrue(mb_hits and "H610M" in mb_hits[0][1]["display_name"])

        # Mini App /api/miniapp/products Smart Search handles typos & wifi router queries
        app = web.Application()
        ctx = MiniAppContext(store=self.store, storage=self.storage, cards_db=self.cards_db, zero_search=zsearch)
        register_miniapp_routes(app, ctx)
        async with TestClient(TestServer(app)) as client:
            for q in ("wifi router", "wi-fi router", "vayfay roter", "rotuer", "tplink840", "arher ax73", "merkusys mr20"):
                resp = await client.get("/api/miniapp/products", params={"q": q})
                self.assertEqual(resp.status, 200)
                data = await resp.json()
                self.assertGreater(data["total"], 0, f"MiniApp search returned 0 for {q!r}")
                self.assertTrue(all("H610M" not in it["name"] for it in data["items"]))

    # ------------------------------------------------------------------
    # P1: PC Builder button, UZS budget, and component compatibility
    # ------------------------------------------------------------------
    async def test_p1_pc_builder_button_budget_and_compatibility(self) -> None:
        _seed_pc_inventory(self.store, self.today)
        self.cards_db.sync_from_catalog(self.store)
        zsearch = ZeroTokenSearchEngine(self.store, self.cards_db)

        # 1) /start includes "Kompyuter yig‘ish" inline button + Mini App configurator when https URL is configured
        runner = TelegramBotAPIRunner(
            self.store, self.storage, self.cards_db, zsearch, public_base_url="https://delcom.example.com"
        )
        runner._api_call = AsyncMock(return_value={"ok": True})
        await runner._handle_message(
            None,
            "tok",
            {"chat": {"id": 303, "type": "private"}, "from": {"id": 303}, "text": "/start"},
            is_business=False,
        )
        start_payload = runner._api_call.await_args.args[3]
        kb_rows = start_payload["reply_markup"]["inline_keyboard"]
        self.assertEqual(kb_rows[0][0]["callback_data"], "pcbuild:menu")
        self.assertIn("Kompyuter yig", kb_rows[0][0]["text"])
        self.assertEqual(kb_rows[1][0]["web_app"]["url"], "https://delcom.example.com")

        # 2) Pressing "Kompyuter yig‘ish" shows UZS budget options
        runner._api_call.reset_mock()
        await runner._handle_callback(
            None,
            "tok",
            {"id": "cb1", "data": "pcbuild:menu", "from": {"id": 303}, "message": {"chat": {"id": 303}}},
        )
        menu_payload = runner._api_call.await_args.args[3]
        self.assertIn("so‘m", json.dumps(menu_payload["reply_markup"], ensure_ascii=False))
        self.assertNotIn("$", json.dumps(menu_payload, ensure_ascii=False))

        # 3) Selecting 10 mln so'm gaming budget produces compatible, UZS-only build
        runner._api_call.reset_mock()
        await runner._handle_callback(
            None,
            "tok",
            {"id": "cb2", "data": "pcbuild:10:gaming", "from": {"id": 303}, "message": {"chat": {"id": 303}}},
        )
        build_text = runner._api_call.await_args.args[3]["text"]
        self.assertIn("Moslik tekshirildi", build_text)
        self.assertIn("so'm", build_text)
        self.assertNotIn("$", build_text)
        self.assertNotIn("USD", build_text)

        # 4) MiniApp compatibility guard catches socket mismatch, DDR mismatch, underpowered PSU, and ATX-in-mATX case
        bad_parts = {
            "cpu": {"specs": extract_specs("Intel Core i5-14400F LGA1700", "cpu")},
            "mb": {"specs": extract_specs("MB MSI B550 GAMING PLUS ATX DDR4 AM4", "mb")},
            "ram": {"specs": extract_specs("Kingston 16GB DDR5 5600MHz", "ram")},
            "gpu": {"specs": extract_specs("RTX 5070 12GB", "gpu")},
            "psu": {"specs": extract_specs("DeepCool 400W PSU", "psu")},
            "case": {"specs": extract_specs("Micro-ATX Mini-Tower Case", "case")},
        }
        compat = check_build_compatibility(bad_parts)
        self.assertFalse(compat["compatible"])
        joined_uz = " | ".join(i["uz"] for i in compat["issues"])
        self.assertIn("soket mos emas", joined_uz)
        self.assertIn("xotira turi mos emas", joined_uz)
        self.assertIn("Blok pitaniya quvvati", joined_uz)
        self.assertIn("M-ATX korpusga sig'maydi", joined_uz)

    # ------------------------------------------------------------------
    # P1: Multi-supplier comparison, confirmed price/stock only, UZS-only customer display
    # ------------------------------------------------------------------
    def test_p1_supplier_comparison_verified_price_stock_and_uzs_only(self) -> None:
        stale_date = (datetime.now(TASHKENT_TZ).date() - timedelta(days=90)).isoformat()
        self.store.set_source_products(
            "fortpro",
            [Product("FP-1", "Kingston NV2 1TB NVMe SSD", "Kingston", "NV2 1TB", "SSD", 40, "USD", "10", "FortPro", "Opt", stale_date, "")],
            stale_date,
        )
        self.store.set_source_products(
            "age_xlsx",
            [Product("AG-1", "Kingston NV2 1TB NVMe SSD", "Kingston", "NV2 1TB", "SSD", 55, "USD", "Aniqlashtiriladi", "Age Computers", "Opt", self.today, "")],
            self.today,
        )
        self.store.set_source_products(
            "r23",
            [Product("R23-1", "Kingston NV2 1TB NVMe SSD", "Kingston", "NV2 1TB", "SSD", 58, "USD", "7", "R23", "Opt", self.today, "")],
            self.today,
        )
        self.store.set_source_products(
            "unidis",
            [Product("UN-1", "Kingston NV2 1TB NVMe SSD", "Kingston", "NV2 1TB", "SSD", 61, "USD", "4", "Unidis", "Opt", self.today, "")],
            self.today,
        )

        # ProductCardsDB ignores stale $40 offer and unconfirmed "Aniqlashtiriladi" $55 offer, picking verified R23 $58 (7 dona)
        self.cards_db.sync_from_catalog(self.store)
        row = self.cards_db.list_all_for_search()[0]
        self.assertEqual(row["supplier"], "R23")
        self.assertTrue(row["in_stock"])
        self.assertEqual(row["stock_qty"], "7")
        self.assertEqual(live_stock_label(row), ("Omborda bor: 7 dona", True))

        # Customer caption & CatalogStore search strictly UZS-only (no $ or USD, no supplier names)
        caption = format_product_caption(row, live_price_uzs=row["price_uzs"])
        self.assertIn("so'm", caption)
        self.assertIn("Mavjud (7 dona)", caption)
        for forbidden in ("$", "USD", "R23", "FortPro", "Age Computers", "Unidis"):
            self.assertNotIn(forbidden, caption)

        pub = self.store.search_public("Kingston NV2 1TB")
        self.assertTrue(pub)
        self.assertIn("so'm", str(pub[0]["price_formatted"]))
        self.assertNotIn("$", str(pub[0]["price_formatted"]))

        # Unconfirmed stock ("Bor" without numeric qty) never claims confirmed count
        self.assertEqual(live_stock_label({"stock_qty": "Bor", "in_stock": True})[1], False)

    # ------------------------------------------------------------------
    # P2: V7 agents connectivity, free limits & AI token minimization
    # ------------------------------------------------------------------
    async def test_p2_v7_agents_free_limits_and_zero_token_search_cards(self) -> None:
        _seed_pc_inventory(self.store, self.today)
        self.cards_db.sync_from_catalog(self.store)
        guard = APIGuard(self.cache)
        with patch.dict(os.environ, {"V7_LOCAL_ONLY": "1"}, clear=False):
            router = SmartModelRouter(guard=guard)
            hub = AIDelcomAgentHub(store=self.store, ai_router=router)

            # 1) All 20 V7 specialist agents connected + system_guardian exposes free limits
            self.assertEqual(len(hub.list_agents()), 20)
            sys_status = await hub.run_agent("system_guardian", {})
            self.assertTrue(sys_status["ok"])
            self.assertEqual(sys_status["agents_connected"], 20)
            self.assertEqual(sys_status["v7_external_providers_catalog"], 20)
            self.assertEqual(sys_status["paid_providers_disabled"], 5)
            self.assertTrue(sys_status["local_only"])
            self.assertIn("daily_token_limit", sys_status["free_limits"])
            self.assertIn("user_daily_ai_limit", sys_status["free_limits"])

            # 2) Free model pool strictly rejects paid models and only accepts zero-price :free text models
            selected = select_free_models(
                {
                    "data": [
                        {"id": "vendor/free-text:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"output_modalities": ["text"]}},
                        {"id": "vendor/paid:free", "pricing": {"prompt": "0.001", "completion": "0"}, "architecture": {"output_modalities": ["text"]}},
                        {"id": "vendor/not-free-tag", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"output_modalities": ["text"]}},
                    ]
                }
            )
            self.assertEqual(selected, ["vendor/free-text:free"])

            # 3) APIGuard enforces free daily token limit & per-user RPM limit
            guard.daily_token_limit = 100
            self.cache.record_telemetry(user_id="u1", query_type="mixed_nlu", level=1, provider="groq", model="llama-3.1-8b-instant", input_tokens=80, output_tokens=30)
            ok, reason = guard.allow_ai_call(user_id="u1")
            self.assertFalse(ok)
            self.assertEqual(reason, "daily_token_limit_reached")

            # 4) Simple search, PC build, and ready product cards consume 0 AI tokens
            zsearch = ZeroTokenSearchEngine(self.store, self.cards_db)
            router._call_openai_compat = AsyncMock()
            router._call_gemini = AsyncMock()
            zt = zsearch.process_message("RTX 5060", session_id="u2")
            self.assertEqual(zt.tokens_used, 0)
            self.assertIn(zt.mode, ("single_card", "priced_card"))
            build = build_pc_for_budget(self.store, budget_usd=800.0, role="gaming")
            self.assertIsNotNone(build)
            self.assertIn("so'm", format_customer_build(build, currency_display="UZS", usd_rate=self.store.usd_rate))
            router._call_openai_compat.assert_not_awaited()
            router._call_gemini.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
