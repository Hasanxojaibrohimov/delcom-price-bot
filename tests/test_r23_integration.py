"""
Comprehensive automated tests for R23 supplier integration into AIDelcom:
  1. Legacy BIFF .xls automatic parsing (real bundled_data/r23_2026-12-23.xls)
  2. Strict no-fabrication: missing-price rows skipped & reported in errors
  3. Preservation of Delcom, Age Computers, and FortPro alongside R23
  4. Canonical model-based duplicate detection & cross-supplier price comparison
  5. Cheapest in-stock variant finder (excluding out-of-stock offers)
  6. PC Builder calculator integration using R23 components
  7. Strict Case & Cooler priority for Delcom FP MAX and PCCooler
  8. Customer-facing replies strictly in UZS (so'm) only, zero supplier leaks
  9. Auto-update diff & live reload when a newer R23 price list is uploaded
"""

from __future__ import annotations

import base64
import io
import os
import sys
import tempfile
import unittest
import zipfile

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from catalog import (
    CatalogStore,
    Product,
    apply_admin_setting_command,
    compute_model_key,
    diff_source_products,
    parse_r23_xls_with_report,
)
from miniapp_db import MiniAppStorage, build_auto_presets, build_catalog_items, classify_product
from miniapp_routes import MiniAppContext, register_miniapp_routes
from pc_builder import build_pc_for_budget, classify_inventory, format_customer_build

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
R23_XLS_PATH = os.path.join(REPO_ROOT, "bundled_data", "r23_2026-12-23.xls")


def _build_minimal_xlsx_bytes(rows_data: list[list[object]]) -> bytes:
    """Create a tiny valid .xlsx in memory to test R23 update diff / re-upload flow."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="TDSheet" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            "</Relationships>",
        )
        xml_rows = []
        for r_idx, row in enumerate(rows_data, 1):
            cells = []
            for c_idx, val in enumerate(row):
                col = chr(ord("A") + c_idx)
                if val is None or val == "":
                    continue
                if isinstance(val, (int, float)):
                    cells.append(f'<c r="{col}{r_idx}"><v>{val}</v></c>')
                else:
                    esc = str(val).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                    cells.append(f'<c r="{col}{r_idx}" t="inlineStr"><is><t>{esc}</t></is></c>')
            xml_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
        z.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData>{"".join(xml_rows)}</sheetData></worksheet>',
        )
    return buf.getvalue()


class TestR23Integration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store = CatalogStore(state_path=os.path.join(self.tmpdir.name, "state.json"))
        self.store.usd_rate = 12250.0
        self.store.markup_percent = 10.0
        self.store.currency_display = "UZS"
        self.store.auto_reply_enabled = True

        with open(R23_XLS_PATH, "rb") as f:
            self.r23_bytes = f.read()
        self.r23_items, self.r23_report = parse_r23_xls_with_report(
            self.r23_bytes, filename="price 23.12.2026(1).xls"
        )
        self.store.set_source_products("r23", self.r23_items, "test")

        # Existing suppliers preserved alongside R23
        self.store.set_source_products(
            "delcom",
            [
                Product("DEL-1", "APEX P1 PLUS GR FP MAX", "FP MAX", "APEX P1 PLUS", "Case", 52.0, "USD", "Bor", "Delcom", "Opt", "2026-12-23", "https://t.me/delcomuz/1"),
                Product("DEL-2", "PCCooler GI-X6 Blue Cooler", "PCCooler", "GI-X6 Blue", "Cooler", 18.0, "USD", "Bor", "Delcom", "Opt", "2026-12-23", "https://t.me/delcomuz/2"),
                Product("DEL-3", "HF-662 LGA Cooler", "Delcom", "HF-662", "Cooler", 17.0, "USD", "Bor", "Delcom", "Opt", "2026-12-23", "https://t.me/delcomuz/3"),
            ],
            "test",
        )
        self.store.set_source_products(
            "age_xlsx",
            [
                Product("AGE-1", "Intel-Core i5 - 12400F, 2.7 GHz, LGA1700", "Intel", "i5-12400F", "", 110.0, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
                Product("AGE-2", "MB ASUS PRIME H610M-F D4 R2.0 LGA1700", "ASUS", "PRIME H610M-F D4 R2.0", "", 72.0, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
                Product("AGE-3", "Kingston DDR4 16GB 3200MHz", "Kingston", "DDR4-16", "", 36.0, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
                Product("AGE-4", "Zotac 8GB GeForce RTX5060 TWIN EDGE", "Zotac", "RTX5060", "", 380.0, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
                Product("AGE-5", "Deepcool PF600 600W 80+", "Deepcool", "PF600", "", 48.0, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", ""),
            ],
            "test",
        )
        self.store.set_source_products(
            "fortpro",
            [
                Product("FP-1", "Процессор Intel Core i5-12400F OEM", "Intel", "i5-12400F", "", 118.0, "USD", "4", "FortPro", "Opt", "2026-12-23", ""),
                Product("FP-2", "Корпус Cougar Archon 2 RGB Black", "Cougar", "Archon 2 RGB Black", "", 65.0, "USD", "3", "FortPro", "Opt", "2026-12-23", ""),
                Product("FP-3", "SSD M.2 Kingston 512GB NVMe", "Kingston", "NV3-512", "", 45.0, "USD", "10", "FortPro", "Opt", "2026-12-23", ""),
            ],
            "test",
        )

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_1_r23_legacy_xls_parsing_and_no_fabrication(self) -> None:
        self.assertEqual(self.r23_report["detected_date"], "2026-12-23")
        self.assertEqual(self.r23_report["total_product_rows"], 415)
        self.assertEqual(self.r23_report["loaded_count"], 407)
        self.assertEqual(self.r23_report["in_stock_count"], 407)
        self.assertEqual(self.r23_report["skipped_no_price"], 8)
        self.assertEqual(len(self.r23_report["errors"]), 8)

        # Every loaded item must have real positive price, stock, model, and source="R23"
        for p in self.r23_items:
            self.assertEqual(p.source, "R23")
            self.assertGreater(p.price, 0)
            self.assertTrue(p.name and p.model and p.model_key)
            self.assertEqual(p.stock, "Bor")

        # Existing suppliers remain intact
        counts = self.store.counts()
        self.assertEqual(counts["delcom"], 3)
        self.assertEqual(counts["age_xlsx"], 5)
        self.assertEqual(counts["fortpro"], 3)
        self.assertEqual(counts["r23"], 407)
        self.assertEqual(counts["total"], 418)

    def test_2_model_duplicate_detection_and_cheapest_available(self) -> None:
        # i5-12400F exists in Age ($110), FortPro ($118), and R23 ($126) -> same model_key!
        cmp_cpu = self.store.compare_suppliers(query="i5 12400f", only_duplicates=True)
        self.assertTrue(cmp_cpu, "Expected i5-12400F duplicate across suppliers")
        g_cpu = cmp_cpu[0]
        self.assertEqual(g_cpu["model_key"], "cpu:i512400f")
        self.assertEqual(g_cpu["suppliers_count"], 3)
        self.assertEqual(g_cpu["cheapest_available"]["source"], "Age Computers")
        self.assertEqual(g_cpu["cheapest_available"]["cost_usd"], 110.0)

        # ASUS PRIME H610M-F D4 R2.0 exists in R23 ($59) and Age ($72) -> R23 is cheapest!
        cmp_mb = self.store.compare_suppliers(query="ASUS PRIME H610M-F D4 R2.0", only_duplicates=True)
        self.assertTrue(cmp_mb, "Expected ASUS PRIME H610M-F D4 R2.0 duplicate across R23 and Age")
        self.assertEqual(cmp_mb[0]["cheapest_available"]["source"], "R23")
        self.assertEqual(cmp_mb[0]["cheapest_available"]["cost_usd"], 59.0)

        # Cougar Archon 2 RGB Black: R23 ($59) vs FortPro ($65) -> R23 wins!
        cheapest_case = self.store.find_cheapest_available("COUGAR ARCHON 2 RGB BLACK")
        self.assertIsNotNone(cheapest_case)
        self.assertEqual(cheapest_case["cheapest_available"]["source"], "R23")
        self.assertEqual(cheapest_case["cheapest_available"]["cost_usd"], 59.0)

        # Out-of-stock cheaper item must NOT be picked as cheapest available
        oos_cpu = Product("OOS-1", "CPU I5-12400F INTEL", "Intel", "I5-12400F", "", 50.0, "USD", "0", "R23", "Opt", "2026-12-23", "")
        self.store.by_source["r23"].append(oos_cpu)
        ch = self.store.find_cheapest_available("i5 12400f")
        self.assertEqual(ch["cheapest_available"]["cost_usd"], 110.0)
        self.store.by_source["r23"].remove(oos_cpu)

        # Admin .compare command works cleanly
        cmd_out = apply_admin_setting_command(".compare i5 12400f", self.store)
        self.assertIn("Age Computers", cmd_out)
        self.assertIn("FortPro", cmd_out)
        self.assertIn("R23", cmd_out)
        self.assertIn("🏆", cmd_out)

    def test_3_pc_builder_uses_r23_and_preserves_delcom_fpmax_pccooler_priority(self) -> None:
        pools = classify_inventory(self.store)
        # Verify R23 items entered PC Builder pools
        r23_in_pools = {slot: [x for x in items if x.product.source == "R23"] for slot, items in pools.items()}
        self.assertGreater(len(r23_in_pools["cpu"]), 5, "R23 CPUs should populate PC builder")
        self.assertGreater(len(r23_in_pools["mb"]), 8, "R23 Motherboards should populate PC builder")
        self.assertGreater(len(r23_in_pools["gpu"]), 3, "R23 GPUs should populate PC builder")
        self.assertGreater(len(r23_in_pools["psu"]), 5, "R23 PSUs should populate PC builder")
        self.assertGreater(len(r23_in_pools["case"]), 10, "R23 Cases should populate PC builder")
        self.assertGreater(len(r23_in_pools["cooler"]), 4, "R23 Coolers should populate PC builder")
        self.assertGreater(len(r23_in_pools["ssd"]), 3, "R23 SSDs should populate PC builder")
        self.assertGreater(len(r23_in_pools["monitor"]), 5, "R23 Monitors should populate PC builder")

        # Build PC at $900: Delcom FP MAX Case & Delcom PCCooler Cooler MUST win over R23/Age/FortPro
        build = build_pc_for_budget(self.store, budget_usd=900.0, role="gaming")
        self.assertIsNotNone(build)
        self.assertTrue(build.compatible)
        part_map = {slot: part for slot, part, _q in build.parts}
        self.assertEqual(part_map["case"].product.source, "Delcom")
        self.assertIn("fp max", part_map["case"].product.name.lower())
        self.assertEqual(part_map["cooler"].product.source, "Delcom")
        self.assertIn("pccooler", part_map["cooler"].product.name.lower())

        # Also verify PC builder can build using ONLY R23 parts (proving full R23 compatibility)
        r23_only_store = CatalogStore(state_path=os.path.join(self.tmpdir.name, "r23_only.json"))
        r23_only_store.usd_rate = 12250.0
        r23_only_store.markup_percent = 10.0
        r23_only_store.currency_display = "UZS"
        r23_only_store.set_source_products("r23", self.r23_items, "test")
        r23_build = build_pc_for_budget(r23_only_store, budget_usd=1200.0, role="gaming")
        self.assertIsNotNone(r23_build)
        self.assertTrue(r23_build.compatible)
        self.assertTrue(all(p.product.source == "R23" for _, p, _ in r23_build.parts))

    def test_4_customer_replies_strictly_uzs_only_and_zero_supplier_leaks(self) -> None:
        forbidden = ["$", "usd", "delcom", "age computer", "fortpro", "r23", "tannarx", "sof foyda"]

        # 1) Single-item query (R23-only product: BAMBU LAB A1)
        r_single = self.store.handle_query("Bambu Lab A1 narxi qancha", include_admin=True)
        self.assertTrue(r_single["should_reply"])
        rep_single = str(r_single["reply"])
        self.assertIn("so'm", rep_single)
        for bad in forbidden:
            self.assertNotIn(bad, rep_single.lower(), f"Forbidden '{bad}' leaked in single reply:\n{rep_single}")
        self.assertIn("[R23 |", str(r_single["admin_reply"]))

        # 2) Budget PC build reply
        r_build = self.store.handle_query("900$ gaming kompyuter yig'ib ber", include_admin=True)
        self.assertTrue(r_build["should_reply"])
        rep_build = str(r_build["reply"])
        self.assertIn("so'm", rep_build)
        for bad in forbidden:
            self.assertNotIn(bad, rep_build.lower(), f"Forbidden '{bad}' leaked in build reply:\n{rep_build}")

        # 3) Custom multi-line config reply
        r_cfg = self.store.handle_query("CPU: i5 12400F\nMB: ASUS PRIME H610M-F D4 R2.0\nPSU: COUGAR ATLAS 600", include_admin=True)
        self.assertTrue(r_cfg["should_reply"])
        rep_cfg = str(r_cfg["reply"])
        self.assertIn("so'm", rep_cfg)
        for bad in forbidden:
            self.assertNotIn(bad, rep_cfg.lower(), f"Forbidden '{bad}' leaked in config reply:\n{rep_cfg}")

        # 4) Public search API helper
        pub = self.store.search_public("COUGAR ATLAS 600", limit=3)
        self.assertTrue(pub)
        self.assertIn("so'm", str(pub[0]["price_formatted"]))
        self.assertNotIn("$", str(pub[0]["price_formatted"]))

    def test_5_r23_auto_update_diff(self) -> None:
        # Simulate uploading a newer R23 sheet: 1 price changed, 1 new item added, rest removed
        updated_bytes = _build_minimal_xlsx_bytes(
            [
                ["", "Присе товаров", "", "", ""],
                ["", "Папка", "Товар", "Цена", "Ост"],
                ["", "CPU", "", "", ""],
                ["", "", "CPU I5-12400F INTEL", 105.0, "Да"],  # updated price (126 -> 105)
                ["", "", "CPU I5-14600KF INTEL", 210.0, "Да"],  # newly added
                ["", "", "CPU I3-12100F INTEL", 98.0, "Да"],  # unchanged
                ["", "", "CPU BROKEN NO PRICE INTEL", "", "Да"],  # skipped no price
            ]
        )
        new_items, rep = parse_r23_xls_with_report(updated_bytes, filename="price 24.12.2026.xls")
        diff = diff_source_products(self.r23_items, new_items)
        self.assertEqual(rep["detected_date"], "2026-12-24")
        self.assertEqual(rep["loaded_count"], 3)
        self.assertEqual(rep["skipped_no_price"], 1)
        self.assertEqual(diff["added"], 1)
        self.assertEqual(diff["updated"], 1)
        self.assertEqual(diff["unchanged"], 1)
        self.assertEqual(diff["removed"], 405)


class TestR23AdminAPI(AioHTTPTestCase):
    async def get_client(self, server):
        from unittest.mock import patch
        self.enterContext(patch.dict("os.environ", ADMIN_PIN="fixture-admin"))
        client = await super().get_client(server)
        client.session.headers["X-Admin-Pin"] = "fixture-admin"
        return client

    async def get_application(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store = CatalogStore(state_path=os.path.join(self.tmpdir.name, "state.json"))
        self.store.usd_rate = 12250.0
        self.store.markup_percent = 10.0
        self.store.currency_display = "UZS"
        self.store.set_source_products(
            "age_xlsx",
            [Product("AGE-1", "Intel-Core i5 - 12400F, LGA1700", "Intel", "i5-12400F", "", 110.0, "USD", "Bor", "Age Computers", "Opt", "2026-12-22", "")],
            "now",
        )
        self.storage = MiniAppStorage(db_path=os.path.join(self.tmpdir.name, "miniapp.db"))
        app = web.Application()
        self.ctx = MiniAppContext(store=self.store, storage=self.storage, tg_client=None)
        register_miniapp_routes(app, self.ctx)
        return app

    async def tearDownAsync(self):
        await super().tearDownAsync()
        self.tmpdir.cleanup()

    async def test_admin_upload_r23_and_compare_api(self):
        with open(R23_XLS_PATH, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")

        resp = await self.client.post(
            "/api/admin/upload-r23",
            json={"filename": "price 23.12.2026(1).xls", "content_b64": b64},
        )
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["report"]["loaded_count"], 407)
        self.assertEqual(data["report"]["skipped_no_price"], 8)
        self.assertEqual(data["diff"]["added"], 407)
        self.assertEqual(data["counts"]["r23"], 407)

        # Verify compare API detects i5-12400F across Age ($110) and R23 ($126)
        cmp_resp = await self.client.get("/api/admin/compare?q=i5+12400f&duplicates_only=1")
        self.assertEqual(cmp_resp.status, 200)
        cmp_data = await cmp_resp.json()
        self.assertTrue(cmp_data["ok"])
        self.assertGreaterEqual(cmp_data["count"], 1)
        self.assertEqual(cmp_data["cheapest_available"]["cheapest_available"]["source"], "Age Computers")

        # Verify Mini App public bootstrap hides R23 supplier name
        boot_resp = await self.client.get("/api/miniapp/bootstrap")
        self.assertEqual(boot_resp.status, 200)
        boot_txt = await boot_resp.text()
        self.assertNotIn('"R23"', boot_txt)
        self.assertNotIn("Age Computers", boot_txt)


if __name__ == "__main__":
    unittest.main()
