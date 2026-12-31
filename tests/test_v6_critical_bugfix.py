"""
AIDelcom V6 Critical Bugfix Verification Suite.

Covers all 10 mandatory requirements:
  1. All 6 TP-Link 840 queries map to the exact same product (in-stock & out-of-stock)
  2. Multi-supplier search picks cheapest in-stock across Delcom / Age / FortPro / R23
  3. Customer-facing prices are strictly UZS (so'm) only — never USD/$ or supplier leaks
  4. Never stays silent when product is missing (polite reply + smart same-category alternatives)
  5. Zero AI tokens used (router_level == 0, input_tokens == 0, output_tokens == 0)
  6. Saved Messages anti-echo guard prevents infinite loops
  7. sync_age_pinned_excel detects BOTH newer unpinned .xlsx posts AND in-place edited pinned .xlsx files
  8. Health Check (/health & /api/v6/admin/system/health) validates server + product search + Telegram reply delivery
  9. Public HTTP /api/v1/quote answers all 6 queries with 0 tokens and UZS-only pricing
"""

import asyncio
import io
import os
import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

import openpyxl
from aiohttp.test_utils import AioHTTPTestCase

import bot as bot_mod
from catalog import (
    CatalogStore,
    Product,
    normalize_hardware_query,
    resolve_canonical_query_alias,
)
from product_cards_db import ProductCardsDB
from zero_token_search import ZeroTokenSearchEngine


TPLINK_840_QUERIES = [
    "840 tplink",
    "Router tplink 840",
    "TP-Link TL-WR840N",
    "tplink840",
    "роутер 840",
    "wifi router 840",
]


def _prod(
    sku: str,
    name: str,
    brand: str,
    price: float,
    source: str,
    stock: str = "Bor",
    currency: str = "USD",
) -> Product:
    return Product(
        sku=sku,
        name=name,
        brand=brand,
        model=name,
        params="",
        price=price,
        currency=currency,
        stock=stock,
        source=source,
        price_type="Opt",
        date="2026-12-25",
        source_url="",
    )


def _make_age_xlsx_bytes(rows: list[tuple[str, str, float]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Export"
    ws.append(["Наименование", "Модель", "Цена"])
    for name, model, price in rows:
        ws.append([name, model, price])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class TestV6CriticalBugfixSearchAndEquivalence(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store = CatalogStore(state_path=os.path.join(self.tmpdir.name, "state.json"))
        self.store.usd_rate = 12800.0
        self.store.markup_mode = "percent"
        self.store.markup_percent = 10.0
        self.store.currency_display = "uzs"

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_canonical_alias_normalization_for_all_6_queries(self) -> None:
        targets = set()
        for q in TPLINK_840_QUERIES:
            norm = normalize_hardware_query(q)
            self.assertTrue(len(norm) >= 3)
            alias = resolve_canonical_query_alias(q)
            self.assertTrue(alias.get("matched_alias"), f"Alias not resolved for {q!r}")
            targets.add(alias["canonical_label"])
            self.assertEqual(alias["category"], "router")
        self.assertEqual(targets, {"TP-Link TL-WR840N"})

    def test_all_6_queries_pick_same_cheapest_in_stock_product_uzs_only_zero_tokens(self) -> None:
        # Multi-supplier catalog with distractors + an out-of-stock cheaper entry
        self.store.set_source_products(
            "delcom",
            [
                _prod("D1", "TP-Link TL-WR840N", "TP-Link", 18.0, "Delcom", "Bor"),
                _prod("D2", "HP EliteOne 840 G9 All-in-One", "HP", 950.0, "Delcom", "Bor"),
            ],
            "2026-12-25",
        )
        self.store.set_source_products(
            "age_xlsx",
            [
                _prod("A1", "Роутер TP-Link TL-WR840N 300Mbps", "TP-Link", 15.0, "Age Computers", "Есть"),
                _prod("A2", "TP-Link TL-WR841N", "TP-Link", 14.0, "Age Computers", "Есть"),
                _prod("A3", "MSI PRO B840M-B AM5", "MSI", 125.0, "Age Computers", "Есть"),
            ],
            "2026-12-25",
        )
        self.store.set_source_products(
            "fortpro",
            [
                _prod("F1", "TP-Link TL-WR840N Wi-Fi", "TP-Link", 14.0, "FortPro", "В наличии"),
                _prod("F2", "TP-Link TL-WR840N", "TP-Link", 5.0, "FortPro", "Нет в наличии"),
                _prod("F3", "Toshiba 4TB HDWT840 HDD", "Toshiba", 110.0, "FortPro", "В наличии"),
            ],
            "2026-12-25",
        )
        self.store.set_source_products(
            "r23",
            [
                _prod("R1", "TP-Link TL-WR840N", "TP-Link", 12.0, "R23", "10"),
            ],
            "2026-12-25",
        )

        cards_db = ProductCardsDB(
            db_path=os.path.join(self.tmpdir.name, "cards.db"),
            cards_dir=os.path.join(self.tmpdir.name, "cards"),
        )
        cards_db.sync_from_catalog(self.store)
        zsearch = ZeroTokenSearchEngine(store=self.store, cards_db=cards_db)

        # Expected sell price for cheapest in-stock R23 ($12 * 1.10 * 12800)
        r23_prod = self.store.by_source["r23"][0]
        _, expected_sell_uzs = self.store.compute_unit_prices(r23_prod.price, r23_prod.currency, r23_prod)
        expected_str = f"{expected_sell_uzs:,}".replace(",", " ")

        matched_product_ids = set()
        for q in TPLINK_840_QUERIES:
            zt = zsearch.process_message(q, session_id=f"u_{q}", include_admin=True)
            self.assertIn(zt.mode, ("single_card", "priced_card"), f"Expected card for {q!r}, got {zt.mode}")
            self.assertIsNotNone(zt.product)
            self.assertIn("840", zt.product["display_name"])
            self.assertNotIn("HP", zt.product["display_name"])
            self.assertNotIn("MSI", zt.product["display_name"])
            self.assertEqual(zt.product["supplier"], "R23", f"Expected cheapest supplier R23 for {q!r}")
            matched_product_ids.add(zt.product["product_id"])
            # Customer caption: strictly UZS only, no $, no supplier name
            self.assertIn("so'm", zt.caption)
            self.assertIn(expected_str, zt.caption)
            self.assertNotIn("$", zt.caption)
            self.assertNotIn("USD", zt.caption.upper())
            self.assertNotIn("R23", zt.caption)
            self.assertNotIn("Age Computers", zt.caption)

            # Also verify CatalogStore.handle_query path
            hq = self.store.handle_query(q, include_admin=True, reply_on_no_match=True)
            self.assertTrue(hq["should_reply"])
            self.assertFalse(hq.get("not_found"))
            self.assertEqual(hq.get("router_level", 0), 0)
            self.assertIn("so'm", hq["reply"])
            self.assertNotIn("$", hq["reply"])

        # All 6 queries MUST map to the EXACT same product_id!
        self.assertEqual(len(matched_product_ids), 1, f"All 6 queries must hit 1 product_id, got {matched_product_ids}")

    def test_all_6_queries_when_840_missing_never_silent_no_distractors_uzs_only(self) -> None:
        # Mirror live production scenario: TL-WR840N is absent, TL-WR841N is available, distractors contain '840'
        self.store.set_source_products(
            "age_xlsx",
            [
                _prod("A1", "TP-Link TL-WR841N", "TP-Link", 13.5, "Age Computers", "Есть"),
                _prod("A2", "HP EliteOne 840 G9", "HP", 950.0, "Age Computers", "Есть"),
                _prod("A3", "MSI PRO B840M-B", "MSI", 125.0, "Age Computers", "Есть"),
                _prod("A4", "Toshiba HDWT840 4TB", "Toshiba", 110.0, "Age Computers", "Есть"),
            ],
            "2026-12-25",
        )
        cards_db = ProductCardsDB(
            db_path=os.path.join(self.tmpdir.name, "cards.db"),
            cards_dir=os.path.join(self.tmpdir.name, "cards"),
        )
        cards_db.sync_from_catalog(self.store)
        zsearch = ZeroTokenSearchEngine(store=self.store, cards_db=cards_db)

        canonical_targets = set()
        for q in TPLINK_840_QUERIES:
            zt = zsearch.process_message(q, session_id=f"nf_{q}")
            # ZeroTokenSearchEngine must NOT match HP/MSI/Toshiba or falsely match WR841N as exact WR840N
            self.assertEqual(zt.mode, "delegate_legacy", f"Query {q!r} should delegate cleanly when 840 absent, got {zt.mode}")

            hq = self.store.handle_query(q, reply_on_no_match=True)
            self.assertTrue(hq["should_reply"], f"Bot stayed silent on {q!r}!")
            self.assertTrue(hq.get("not_found"))
            canonical_targets.add(hq.get("canonical_target"))
            reply = hq["reply"]
            self.assertIn("TP-Link TL-WR840N", reply)
            self.assertIn("TP-Link TL-WR841N", reply)
            self.assertIn("so'm", reply)
            self.assertNotIn("$", reply)
            self.assertNotIn("HP EliteOne", reply)
            self.assertNotIn("B840M", reply)
            self.assertNotIn("Toshiba", reply)

        self.assertEqual(canonical_targets, {"TP-Link TL-WR840N"})

    def test_unknown_product_never_stays_silent_when_reply_on_no_match_true(self) -> None:
        self.store.set_source_products(
            "delcom",
            [_prod("D1", "TP-Link TL-WR841N", "TP-Link", 15.0, "Delcom", "Bor")],
            "2026-12-25",
        )
        hq = self.store.handle_query("SuperUltraMegaWidget 9999X", reply_on_no_match=True)
        self.assertTrue(hq["should_reply"])
        self.assertTrue(hq.get("not_found"))
        self.assertNotIn("$", hq["reply"])
        self.assertTrue(len(hq["reply"]) > 20)

    def test_saved_messages_anti_echo_guard(self) -> None:
        sample = "✅ AIDelcom V6 test javob — 172 000 so'm"
        bot_mod._remember_saved_bot_text(sample)
        self.assertTrue(bot_mod.is_saved_bot_echo(None, sample))
        self.assertFalse(bot_mod.is_saved_bot_echo(9999991, "840 tplink"))
        bot_mod._remember_saved_bot_msg(SimpleNamespace(id=7771234))
        self.assertTrue(bot_mod.is_saved_bot_echo(7771234, "anything"))


class TestAgeExcelSyncFreshness(unittest.TestCase):
    def test_sync_age_prefers_newer_unpinned_and_detects_edited_pinned(self) -> None:
        old_bytes = _make_age_xlsx_bytes([("TP-Link TL-WR841N", "TL-WR841N", 14.0)])
        new_bytes = _make_age_xlsx_bytes([
            ("TP-Link TL-WR840N", "TL-WR840N", 12.0),
            ("TP-Link TL-WR841N", "TL-WR841N", 13.5),
        ])

        class _FakeMsg:
            def __init__(self, msg_id: int, doc_id: int, fname: str, payload: bytes, dt: datetime, edit_dt=None):
                self.id = msg_id
                self.document = SimpleNamespace(id=doc_id)
                self.file = SimpleNamespace(name=fname)
                self.date = dt
                self.edit_date = edit_dt
                self._payload = payload

            async def download_media(self, _kind):
                return self._payload

        class _FakeClient:
            def __init__(self, pinned_list, recent_list):
                self.pinned_list = pinned_list
                self.recent_list = recent_list

            async def iter_messages(self, _channel, filter=None, limit=10):
                src = self.pinned_list if filter is not None else self.recent_list
                for m in src[:limit]:
                    yield m

        orig_data_dir = bot_mod.DATA_DIR
        orig_store = bot_mod.store
        orig_cards_db = bot_mod.cards_db
        orig_zsearch = bot_mod.zero_search
        orig_v6 = bot_mod.v6_engine
        with tempfile.TemporaryDirectory() as tmp:
            try:
                bot_mod.DATA_DIR = tmp
                bot_mod.store = CatalogStore(state_path=os.path.join(tmp, "state.json"))
                bot_mod.cards_db = ProductCardsDB(db_path=os.path.join(tmp, "cards.db"), cards_dir=os.path.join(tmp, "cards"))
                bot_mod.zero_search = ZeroTokenSearchEngine(store=bot_mod.store, cards_db=bot_mod.cards_db)

                # Case 1: Older pinned file (Dec 21) vs newer unpinned file (Dec 25) -> must pick Dec 25!
                m_pinned_old = _FakeMsg(29251, 1001, "Age_2026-12-21.xlsx", old_bytes, datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc))
                m_recent_new = _FakeMsg(29310, 1002, "Age_2026-12-25.xlsx", new_bytes, datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc))
                client1 = _FakeClient([m_pinned_old], [m_recent_new, m_pinned_old])
                cnt1 = asyncio.run(bot_mod.sync_age_pinned_excel(client1))
                self.assertEqual(cnt1, 2)
                self.assertTrue(any("840" in p.name for p in bot_mod.store.by_source.get("age_xlsx", [])))

                # Case 2: Same msg_id=29310 edited in-place with new doc_id + edit_date + 3rd product -> must re-download!
                edited_bytes = _make_age_xlsx_bytes([
                    ("TP-Link TL-WR840N", "TL-WR840N", 11.5),
                    ("TP-Link TL-WR841N", "TL-WR841N", 13.0),
                    ("TP-Link Archer AX23", "Archer AX23", 42.0),
                ])
                m_edited = _FakeMsg(
                    29310,
                    1003,
                    "Age_2026-12-25.xlsx",
                    edited_bytes,
                    datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc),
                    edit_dt=datetime(2026, 12, 25, 15, 30, tzinfo=timezone.utc),
                )
                client2 = _FakeClient([m_edited], [m_edited])
                cnt2 = asyncio.run(bot_mod.sync_age_pinned_excel(client2))
                self.assertEqual(cnt2, 3)
            finally:
                bot_mod.DATA_DIR = orig_data_dir
                bot_mod.store = orig_store
                bot_mod.cards_db = orig_cards_db
                bot_mod.zero_search = orig_zsearch
                bot_mod.v6_engine = orig_v6


class TestV6HealthAndQuoteHTTP(AioHTTPTestCase):
    async def get_client(self, server):
        from unittest.mock import patch
        self.enterContext(patch.dict("os.environ", ADMIN_PIN="fixture-admin"))
        client = await super().get_client(server)
        client.session.headers["X-Admin-Pin"] = "fixture-admin"
        return client

    async def get_application(self):
        self._orig_delcom = list(bot_mod.store.by_source.get("delcom", []))
        self._orig_r23 = list(bot_mod.store.by_source.get("r23", []))
        self._orig_tg_connected = bot_mod.tg_connected
        self._orig_probe_ts = bot_mod._LAST_HEALTH_TG_PROBE_TS
        bot_mod._LAST_HEALTH_TG_PROBE_TS = 0.0

        bot_mod.store.set_source_products(
            "delcom",
            [_prod("D840", "TP-Link TL-WR840N", "TP-Link", 16.0, "Delcom", "Bor")],
            "2026-12-25",
        )
        bot_mod.store.set_source_products(
            "r23",
            [_prod("R840", "TP-Link TL-WR840N", "TP-Link", 12.0, "R23", "10")],
            "2026-12-25",
        )
        bot_mod.sync_cards_incremental()

        sent_messages = []
        self._sent_messages = sent_messages

        class _MockTGClient:
            def is_connected(self):
                return True

            async def send_message(self, target, text):
                sent_messages.append((target, text))
                return SimpleNamespace(id=55500 + len(sent_messages))

        bot_mod.tg_connected = True
        bot_mod.telegram_reply_stats["dm_listener_active"] = True
        bot_mod.telegram_reply_stats["saved_messages_listener_active"] = True
        return bot_mod.build_web_app(client=_MockTGClient())

    async def tearDownAsync(self):
        bot_mod.store.set_source_products("delcom", self._orig_delcom, "2026-12-25")
        bot_mod.store.set_source_products("r23", self._orig_r23, "2026-12-25")
        bot_mod.tg_connected = self._orig_tg_connected
        bot_mod._LAST_HEALTH_TG_PROBE_TS = self._orig_probe_ts
        await super().tearDownAsync()

    async def test_health_checks_search_and_telegram_delivery_probe(self):
        resp = await self.client.get("/health?probe_telegram=1")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data["ok"])
        self.assertIn("search_health", data)
        self.assertTrue(data["search_health"]["ok"])
        self.assertTrue(data["search_health"]["tplink_840_equivalence_ok"])
        self.assertEqual(data["search_health"]["tokens_used"], 0)
        self.assertIn("telegram_reply_health", data)
        self.assertTrue(data["telegram_reply_health"]["ok"])
        self.assertTrue(data["telegram_reply_health"]["active_probe"]["sent"])
        self.assertEqual(len(self._sent_messages), 1)

        # Also check /api/v6/admin/system/health includes search_health & telegram_reply_health
        resp2 = await self.client.get("/api/v6/admin/system/health")
        self.assertEqual(resp2.status, 200)
        d2 = await resp2.json()
        self.assertTrue(d2["ok"])
        self.assertIn("search_health", d2)
        self.assertIn("telegram_reply_health", d2)

    async def test_api_v1_quote_answers_all_6_queries_uzs_only_zero_tokens(self):
        for q in TPLINK_840_QUERIES:
            resp = await self.client.post("/api/v1/quote", json={"text": q, "session_id": f"http_{q}"})
            self.assertEqual(resp.status, 200)
            data = await resp.json()
            self.assertTrue(data["should_reply"], f"/api/v1/quote silent for {q!r}")
            self.assertEqual(data.get("router_level", 0), 0)
            self.assertEqual(data.get("input_tokens", 0), 0)
            self.assertEqual(data.get("output_tokens", 0), 0)
            self.assertIn("so'm", data["reply"])
            self.assertNotIn("$", data["reply"])


if __name__ == "__main__":
    unittest.main()
