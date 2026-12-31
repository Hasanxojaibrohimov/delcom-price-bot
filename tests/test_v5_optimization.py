"""
Comprehensive Automated Test Suite for AIDelcom V5 — Token Optimization & Smart Model Router.

Verifies all 9 requirement groups:
  1. Hybrid zero-AI search, RapidFuzz typo handling, Regex categorization, Python math & compatibility
  2. 3-Level Smart Model Router (Level 0 / Level 1 / Level 2) & compact context (top 5-10 candidates only)
  3. Smart Cache (query cache, product spec cache, analog cache, zero stale prices on update)
  4. Cost-effective price list processing (Delcom, Age, FortPro, R23; SHA-256 dedup; delta sync; TG last_post_id)
  5. Pure-Python Table, Excel (.xlsx) & PDF (.pdf) generation (0 AI tokens, UZS only)
  6. API Guard (per-user rate limits, concurrent coalescing, budget caps, graceful local fallback)
  7. Admin Monitoring (all 9 metrics via /api/admin/monitoring & Telegram .stats)
  8. UZS-only customer pricing & zero supplier/cost leaks
"""

import asyncio
import io
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase
from openpyxl import Workbook, load_workbook

import bot as bot_mod
from ai_router import RoutedIntent, SmartModelRouter
from catalog import (
    CatalogStore,
    Product,
    parse_r23_csv,
    parse_r23_xlsx,
    strip_supplier_artifacts,
)
from exporters import format_compare_table, format_uzs_table, generate_excel_bytes, generate_pdf_bytes
from miniapp_db import MiniAppStorage
from miniapp_routes import MiniAppContext, register_miniapp_routes
from smart_cache import APIGuard, SmartCacheStore, estimate_tokens


def _build_rich_sample_catalog(store: CatalogStore) -> None:
    delcom = [
        Product("DEL-1", "APEX P1 PLUS Gaming Case", "APEX", "P1 PLUS", "", 55, "USD", "Bor", "Delcom", "Opt", "2026-12-22", ""),
        Product("DEL-2", "Deepcool CC550 4F Mid-Tower Case", "Deepcool", "CC550", "", 38, "USD", "Bor", "Delcom", "Opt", "2026-12-22", ""),
        Product("DEL-3", "Deepcool AG400 Black CPU Cooler", "Deepcool", "AG400", "", 22, "USD", "Bor", "Delcom", "Opt", "2026-12-22", ""),
        Product("DEL-4", "Deepcool AK620 Dual Tower Cooler 260W", "Deepcool", "AK620", "", 58, "USD", "Bor", "Delcom", "Opt", "2026-12-22", ""),
    ]
    age = [
        Product("i5-12400F", "Intel-Core i5 - 12400F, 2.7 GHz, LGA1700", "Intel", "i5-12400F", "", 110, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("i5-13400F", "Intel-Core i5 - 13400F, 2.5 GHz, LGA1700", "Intel", "i5-13400F", "", 145, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("i5-14400F", "Intel-Core i5 - 14400F, 2.5 GHz, LGA1700", "Intel", "i5-14400F", "", 160, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("R5-5600", "AMD Ryzen 5 5600 AM4", "AMD", "5600", "", 105, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("R5-7500F", "AMD Ryzen 5 7500F AM5", "AMD", "7500F", "", 155, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("MB-H610", "MB Gigabyte H610M H DDR4 LGA1700", "Gigabyte", "H610M", "", 68, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("MB-B760", "MB Gigabyte B760M DS3H DDR4 LGA1700", "Gigabyte", "B760M", "", 95, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("MB-B550", "MB MSI B550M PRO-VDH AM4 DDR4", "MSI", "B550M", "", 90, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("MB-B650", "MB MSI PRO B650M-P AM5 DDR5", "MSI", "B650M", "", 135, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("RAM-K16", "Kingston Fury DDR4 16GB 3200MHz", "Kingston", "DDR4-16", "", 36, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("RAM-A16", "Adata XPG DDR4 16GB 3200MHz", "Adata", "DDR4-16", "", 34, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("RAM-D5", "Adata DDR5 16GB 5600MHz", "Adata", "DDR5-16", "", 65, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("SSD-512", "SSD M.2 Kingston NV3 512GB NVMe", "Kingston", "NV3-512", "", 38, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("SSD-1TB", "SSD M.2 Kingston NV3 1TB NVMe", "Kingston", "NV3-1TB", "", 62, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("GPU-5060", "Zotac 8GB GeForce RTX 5060 TWIN EDGE", "Zotac", "RTX5060", "", 350, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("GPU-5060TI", "MSI GeForce RTX 5060 Ti 16GB Ventus", "MSI", "RTX5060TI", "", 470, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("GPU-5070", "Gigabyte GeForce RTX 5070 12GB Windforce", "Gigabyte", "RTX5070", "", 620, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("GPU-4060", "MSI GeForce RTX 4060 8GB VENTUS 2X", "MSI", "RTX4060", "", 310, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("GPU-3060", "Palit GeForce RTX 3060 12GB Dual", "Palit", "RTX3060", "", 275, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("PSU-650", "Deepcool PK650D 650W 80+ Bronze", "Deepcool", "PK650D", "", 52, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("PSU-750", "Deepcool PQ750G 750W 80+ Gold", "Deepcool", "PQ750G", "", 85, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("MON-24", 'Монитор MSI Pro MP243X 24" FHD IPS 100Hz', "MSI", "MP243X", "", 105, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("KB-FK10", "A4Tech FK10 Клавиатура USB", "A4Tech", "FK10", "", 12, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
        Product("MS-G102", "Logitech G102 Lightsync Мышь Gaming", "Logitech", "G102", "", 20, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
    ]
    fortpro = [
        Product("FP-1", "SSD M.2 Lexar NM620 512GB NVMe", "Lexar", "NM620", "", 36, "USD", "15", "FortPro", "Opt", "2026-12-23", ""),
        Product("FP-2", "Deepcool PF650 650W 80+", "Deepcool", "PF650", "", 48, "USD", "8", "FortPro", "Opt", "2026-12-23", ""),
        Product("FP-3", "Redragon M607 Griffin Mouse", "Redragon", "M607", "", 16, "USD", "10", "FortPro", "Opt", "2026-12-23", ""),
    ]
    r23 = [
        Product("R23-1", "R23 Palit GeForce RTX 5060 8GB Infinity", "Palit", "RTX5060", "", 340, "USD", "6", "R23", "Opt", "2026-12-23", ""),
        Product("R23-2", "R23 Kingston DDR4 32GB 3200MHz Kit", "Kingston", "DDR4-32", "", 66, "USD", "12", "R23", "Opt", "2026-12-23", ""),
    ]
    store.set_source_products("delcom", delcom, "2026-12-24 10:00 UTC")
    store.set_source_products("age_xlsx", age, "2026-12-24 10:00 UTC")
    store.set_source_products("fortpro", fortpro, "2026-12-24 10:00 UTC")
    store.set_source_products("r23", r23, "2026-12-24 10:00 UTC")


class TestV5CoreOptimization(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store = CatalogStore(state_path=os.path.join(self.tmpdir.name, "state.json"))
        self.store.usd_rate = 12250.0
        self.store.markup_percent = 10.0
        self.store.currency_display = "UZS"
        self.guard = APIGuard(self.store.cache_store)
        self.router = SmartModelRouter(guard=self.guard)
        _build_rich_sample_catalog(self.store)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_uzs_only_pricing_and_zero_supplier_leaks(self) -> None:
        # Product search
        res = self.store.handle_query("RTX 5060 narxi qancha")
        self.assertTrue(res["should_reply"])
        self.assertEqual(res["router_level"], 0)
        self.assertEqual(res["input_tokens"], 0)
        reply = str(res["reply"])
        self.assertIn("so'm", reply)
        self.assertNotIn("$", reply)
        for bad in ("delcom", "age computer", "fortpro", "r23"):
            self.assertNotIn(bad, reply.lower())

        # PC Builder UZS-only check
        b_res = self.store.handle_query("800$ ga gaming kompyuter yig'ib ber", session_id="s_uzs")
        self.assertTrue(b_res["should_reply"])
        self.assertEqual(b_res["router_level"], 0)
        self.assertIn("so'm", str(b_res["reply"]))
        self.assertNotIn("$", str(b_res["reply"]))

    def test_rapidfuzz_typo_correction_level0(self) -> None:
        typo_cases = [
            ("protsesor i5 12400f narxi", "12400f"),
            ("vidyokarta rtx 5060 bormi", "5060"),
            ("klaviyatura fk10 qancha", "fk10"),
            ("gigabite b760m narxi", "b760"),
            ("kingstoon nv3 1tb", "nv3"),
        ]
        for query, expected in typo_cases:
            res = self.store.handle_query(query)
            self.assertTrue(res["should_reply"], f"Typo failed: {query}")
            self.assertEqual(res["router_level"], 0)
            self.assertIn(expected, str(res["reply"]).lower())

        # Must NOT false-match unrelated numeric model (Edifier M60 vs Redragon M607)
        no_hit = self.store.handle_query("Edifier M60 сколько стоит?")
        self.assertFalse(no_hit["should_reply"])

    def test_price_comparison_and_technical_analogs_with_cache(self) -> None:
        # Price comparison (0 tokens)
        cmp_res = self.store.handle_query("RTX 5060 vs RTX 4060 solishtir")
        self.assertTrue(cmp_res["should_reply"])
        self.assertTrue(cmp_res.get("is_compare"))
        self.assertEqual(cmp_res["router_level"], 0)
        self.assertIn("ENG ARZON", str(cmp_res["reply"]))
        self.assertIn("so'm", str(cmp_res["reply"]))

        # Technical analog (first call -> rule-based Level 0; second call -> analog_cache!)
        a1 = self.store.handle_query("i5 12400f o'rniga analog bormi", use_cache=False)
        self.assertTrue(a1["should_reply"])
        self.assertTrue(a1.get("is_analog"))
        self.assertEqual(a1["router_level"], 0)
        self.assertIn("13400f", str(a1["reply"]).lower())

        a2 = self.store.handle_query("i5 12400f o'rniga analog bormi", use_cache=False)
        self.assertTrue(a2["cache_hit"])
        self.assertEqual(a2["router_level"], 0)

    def test_smart_cache_invalidation_prevents_stale_prices(self) -> None:
        r1 = self.store.handle_query("Deepcool AG400 narxi")
        self.assertTrue(r1["should_reply"])
        self.assertFalse(r1["cache_hit"])

        # Second identical query MUST hit Smart Query Cache
        r2 = self.store.handle_query("Deepcool AG400 narxi")
        self.assertTrue(r2["cache_hit"])
        self.assertEqual(r1["reply"], r2["reply"])

        # Upload new price for Deepcool AG400 ($22 -> $30): cache MUST invalidate immediately!
        updated_delcom = list(self.store.by_source["delcom"])
        updated_delcom[2] = Product("DEL-3", "Deepcool AG400 Black CPU Cooler", "Deepcool", "AG400", "", 30, "USD", "Bor", "Delcom", "Opt", "2026-12-24", "")
        delta = self.store.set_source_products("delcom", updated_delcom, "2026-12-24 12:00 UTC")
        self.assertEqual(delta["updated"], 1)
        self.assertEqual(delta["unchanged"], 3)

        r3 = self.store.handle_query("Deepcool AG400 narxi")
        self.assertFalse(r3["cache_hit"])
        self.assertNotEqual(r1["reply"], r3["reply"])

        # Changing USD rate must also invalidate price cache immediately
        self.store.usd_rate = 13000.0
        self.store.save_state()
        r4 = self.store.handle_query("Deepcool AG400 narxi")
        self.assertFalse(r4["cache_hit"])
        self.assertNotEqual(r3["reply"], r4["reply"])

    def test_r23_xlsx_and_csv_parsers_and_spec_cache(self) -> None:
        # Generate real R23 Excel file in memory
        wb = Workbook()
        ws = wb.active
        ws.append(["Артикул", "Наименование", "Остаток", "Цена USD"])
        ws.append(["R23-CPU1", "Intel Core i7-14700F LGA1700", 5, 295])
        ws.append(["R23-ZERO", "Out of stock GPU RTX 4090", 0, 1500])
        buf = io.BytesIO()
        wb.save(buf)

        parsed_x = parse_r23_xlsx(buf.getvalue(), file_date="2026-12-24")
        self.assertEqual(len(parsed_x), 1)
        self.assertEqual(parsed_x[0].source, "R23")
        self.assertEqual(parsed_x[0].price, 295.0)

        csv_raw = "SKU;Наименование;Остаток;Цена\nR23-SSD;SSD Samsung 990 PRO 1TB NVMe;7;115\n".encode("utf-8")
        parsed_c = parse_r23_csv(csv_raw, file_date="2026-12-24")
        self.assertEqual(len(parsed_c), 1)
        self.assertEqual(parsed_c[0].source, "R23")

        # Verify persistent product_specs_cache was populated during delta sync
        self.assertGreater(self.store.cache_store.count_cached_specs(), 10)

    def test_excel_and_pdf_exporters_zero_ai(self) -> None:
        rows = [
            {"slot": "CPU", "name": "Intel Core i5-12400F", "qty": 1, "unit_uzs": 1482000, "total_uzs": 1482000},
            {"slot": "GPU", "name": "Zotac RTX 5060 8GB (Кириллица тест)", "qty": 1, "unit_uzs": 4716000, "total_uzs": 4716000},
        ]
        tbl = format_uzs_table(rows, title="Test Jadval")
        self.assertIn("6 198 000", tbl)
        self.assertNotIn("$", tbl)

        xlsx_bytes = generate_excel_bytes(rows, title="Test Excel")
        self.assertTrue(xlsx_bytes.startswith(b"PK"))
        wb = load_workbook(io.BytesIO(xlsx_bytes))
        ws = wb.active
        self.assertEqual(ws["C5"].value, "Intel Core i5-12400F")
        self.assertIn("=SUM(", str(ws["F7"].value))

        pdf_bytes = generate_pdf_bytes(rows, title="Test PDF")
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        self.assertGreater(len(pdf_bytes), 1000)

    def test_ai_context_minimization_and_router_levels(self) -> None:
        # Top 5-10 candidates only (never whole catalog!)
        cands = self.store.prefilter_candidates("rtx 5060", limit=10)
        self.assertLessEqual(len(cands), 10)
        self.assertGreaterEqual(len(cands), 5)

        sys_p, user_p, max_tok = self.router._build_compact_prompt(
            level=2,
            text="RTX 4070 Super analogi kerak",
            usd_rate=12250.0,
            candidates=cands,
            is_analog=True,
        )
        self.assertLess(estimate_tokens(sys_p + user_p), 450)
        self.assertLessEqual(max_tok, 200)

        # Verify Level 0 vs Level 2 routing decisions
        r_simple = self.router.route_local("i5 12400f narxi")
        self.assertEqual(r_simple.level, 0)
        r_tender = self.router.route_local("Tender texnik topshiriq: 10 dona kamida 16 yadro server Xeon ECC")
        self.assertEqual(r_tender.intent, "tender")

    def test_api_guard_rate_limit_budget_fallback_and_coalescing(self) -> None:
        # Rate limit check
        self.guard.user_rpm_limit = 3
        for _ in range(3):
            ok, _ = self.guard.check_user_rate_limit("u1")
            self.assertTrue(ok)
        ok4, reason4 = self.guard.check_user_rate_limit("u1")
        self.assertFalse(ok4)
        self.assertEqual(reason4, "user_rate_limit_exceeded")

        # Budget cap -> blocks AI and degrades gracefully to local search
        self.guard.daily_cost_limit_usd = 0.01
        self.store.cache_store.record_telemetry(
            user_id="u2", query_type="tender", level=2, provider="openai_L2", model="gpt-4o",
            input_tokens=500, output_tokens=200, cost_usd=0.02, latency_ms=800,
        )
        allow, why = self.guard.allow_ai_call(user_id="u2", estimated_cost_usd=0.005)
        self.assertFalse(allow)
        self.assertEqual(why, "daily_cost_limit_reached")

        # Concurrent request coalescing -> runs factory ONCE for 5 concurrent identical requests
        async def _test_coalesce() -> None:
            calls = 0

            async def _work() -> str:
                nonlocal calls
                calls += 1
                await asyncio.sleep(0.03)
                return "done"

            results = await asyncio.gather(*[self.guard.coalesce("same_key", _work) for _ in range(5)])
            self.assertEqual(calls, 1)
            self.assertEqual(sum(1 for _, c in results if c), 4)

        asyncio.run(_test_coalesce())

    def test_incremental_telegram_sync_saves_last_post_id(self) -> None:
        """Verify Telegram channel sync uses min_id=last_post_id on subsequent runs instead of re-reading full history."""
        from datetime import datetime, timezone

        class FakeMsg:
            def __init__(self, mid: int, text: str) -> None:
                self.id = mid
                self.message = text
                self.date = datetime(2026, 12, 24, tzinfo=timezone.utc)

        class FakeTGClient:
            def __init__(self) -> None:
                self.seen_kwargs = []
                self.messages = [
                    FakeMsg(105, "ASUS RTX 5060 8GB\nЦена: 350$"),
                    FakeMsg(101, "MSI B760M DDR4\nЦена: 95$"),
                ]

            async def iter_messages(self, channel: str, **kwargs):
                self.seen_kwargs.append(dict(kwargs))
                min_id = int(kwargs.get("min_id", 0))
                for m in self.messages:
                    if m.id > min_id:
                        yield m

        old_store = bot_mod.store
        bot_mod.store = self.store
        try:
            fake_client = FakeTGClient()
            asyncio.run(bot_mod.sync_telegram_channel_posts(fake_client, "delcomuz", "Delcom", "delcom_inc", limit=100))
            self.assertNotIn("min_id", fake_client.seen_kwargs[0])
            st1 = self.store.cache_store.get_sync_state("delcom_inc")
            self.assertEqual(st1["last_post_id"], 105)

            # Add 1 new post (id=108) and sync again -> MUST pass min_id=105!
            fake_client.messages.insert(0, FakeMsg(108, "Deepcool AK400 Cooler\nЦена: 25$"))
            asyncio.run(bot_mod.sync_telegram_channel_posts(fake_client, "delcomuz", "Delcom", "delcom_inc", limit=100))
            self.assertEqual(fake_client.seen_kwargs[1].get("min_id"), 105)
            st2 = self.store.cache_store.get_sync_state("delcom_inc")
            self.assertEqual(st2["last_post_id"], 108)
            self.assertEqual(len(self.store.by_source["delcom_inc"]), 3)
        finally:
            bot_mod.store = old_store


class TestV5HTTPAndMonitoringAPI(AioHTTPTestCase):
    async def get_client(self, server):
        from unittest.mock import patch
        self.enterContext(patch.dict("os.environ", ADMIN_PIN="fixture-admin"))
        client = await super().get_client(server)
        client.session.headers["X-Admin-Pin"] = "fixture-admin"
        return client

    async def get_application(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.old_store = bot_mod.store
        self.old_guard = bot_mod.api_guard
        self.old_router = bot_mod.ai_router
        self.old_storage = bot_mod.miniapp_storage

        bot_mod.store = CatalogStore(state_path=os.path.join(self.tmpdir.name, "state.json"))
        bot_mod.store.usd_rate = 12250.0
        bot_mod.store.markup_percent = 10.0
        bot_mod.store.currency_display = "UZS"
        _build_rich_sample_catalog(bot_mod.store)
        bot_mod.api_guard = APIGuard(bot_mod.store.cache_store)
        bot_mod.ai_router = SmartModelRouter(guard=bot_mod.api_guard)
        bot_mod.miniapp_storage = MiniAppStorage(db_path=os.path.join(self.tmpdir.name, "miniapp.db"))
        return bot_mod.build_web_app(client=None)

    async def tearDownAsync(self):
        await super().tearDownAsync()
        bot_mod.store = self.old_store
        bot_mod.api_guard = self.old_guard
        bot_mod.ai_router = self.old_router
        bot_mod.miniapp_storage = self.old_storage
        self.tmpdir.cleanup()

    async def test_v5_endpoints_and_admin_monitoring_9_metrics(self):
        # 1. Health check reports v5.0.0
        h = await (await self.client.get("/health")).json()
        self.assertTrue(h["ok"])
        self.assertIn(h["version"], ("5.0.0", "6.0.0", "7.0.0"))
        self.assertIn("v5_monitoring", h)

        # 2. Quote endpoint (Level 0, UZS-only) + repeat cache hit
        q1 = await (await self.client.post("/api/v1/quote", json={"text": "800$ ga gaming kompyuter yig'ib ber", "session_id": "web_s1", "record_profit": False})).json()
        self.assertTrue(q1["should_reply"])
        self.assertEqual(q1["router_level"], 0)
        self.assertNotIn("$", q1["reply"])

        q2 = await (await self.client.post("/api/v1/quote", json={"text": "800$ ga gaming kompyuter yig'ib ber", "session_id": "web_s2", "record_profit": False})).json()
        self.assertTrue(q2["cache_hit"])

        # 3. Analog endpoint
        ana = await (await self.client.get("/api/v1/analog?q=i5+12400f")).json()
        self.assertTrue(ana["ok"] and ana["should_reply"])
        self.assertGreaterEqual(len(ana["analogs"]), 1)

        # 4. Zero-AI Excel & PDF export endpoints
        ex_resp = await self.client.post("/api/v1/export/excel", json={"session_id": "web_s1"})
        self.assertEqual(ex_resp.status, 200)
        ex_bytes = await ex_resp.read()
        self.assertTrue(ex_bytes.startswith(b"PK"))

        pdf_resp = await self.client.post("/api/v1/export/pdf", json={"session_id": "web_s1"})
        self.assertEqual(pdf_resp.status, 200)
        pdf_bytes = await pdf_resp.read()
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

        # 5. Admin Monitoring endpoint contains all 9 required metrics
        mon_resp = await (await self.client.get("/api/admin/monitoring")).json()
        self.assertTrue(mon_resp["ok"])
        m = mon_resp["monitoring"]
        for key in (
            "daily_requests",
            "non_ai_requests",
            "ai_calls",
            "input_tokens",
            "output_tokens",
            "cost_by_model",
            "daily_cost_usd",
            "monthly_cost_usd",
            "cache_hit_rate_pct",
            "avg_latency_ms",
            "saved_tokens",
        ):
            self.assertIn(key, m, f"Missing monitoring metric: {key}")
        self.assertGreaterEqual(m["daily_requests"], 4)
        self.assertGreater(m["saved_tokens"], 5000)


if __name__ == "__main__":
    unittest.main()
