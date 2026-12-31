"""
Automated verification tests for:
  1. Automatic version, commit ID, and deploy date in .bot status & /health
  2. Age Excel unknown date ('noma'lum') fix via docProps/core.xml, meta, & backfill
  3. Real AIDelcom V6 live wiring inside bot.py (Smart Memory, Smart Profit discount floor, Zero-Token telemetry, selftest)
  4. Zero regressions to V5 functionality & strict 0-token operation.
"""

from __future__ import annotations

import asyncio
import io
import os
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiohttp.test_utils import AioHTTPTestCase

import bot
from catalog import CatalogStore, Product, extract_iso_date, extract_xlsx_date, parse_age_xlsx


def _make_sample_age_xlsx(modified_iso: str = "2026-12-23T11:30:00Z") -> bytes:
    """Build a minimal valid Age Computers .xlsx with Export sheet and docProps/core.xml."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "docProps/core.xml",
            (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/" '
                'xmlns:dcterms="http://purl.org/dc/terms/">'
                f"<dcterms:created>{modified_iso}</dcterms:created>"
                f"<dcterms:modified>{modified_iso}</dcterms:modified>"
                "</cp:coreProperties>"
            ),
        )
        z.writestr(
            "xl/workbook.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets><sheet name="Export" sheetId="1" r:id="rId1"/></sheets>'
                "</workbook>"
            ),
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                "</Relationships>"
            ),
        )
        z.writestr(
            "xl/worksheets/sheet1.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData>"
                '<row r="1">'
                '<c r="A1" t="inlineStr"><is><t>Zotac GeForce RTX 5060 8GB Twin Edge</t></is></c>'
                '<c r="B1" t="inlineStr"><is><t>ZT-5060</t></is></c>'
                '<c r="C1"><v>345</v></c>'
                "</row>"
                '<row r="2">'
                '<c r="A2" t="inlineStr"><is><t>Intel Core i5-12400F LGA1700</t></is></c>'
                '<c r="B2" t="inlineStr"><is><t>I5-12400F</t></is></c>'
                '<c r="C2"><v>110</v></c>'
                "</row>"
                "</sheetData>"
                "</worksheet>"
            ),
        )
    return buf.getvalue()


class TestV6StatusAndAgeDate(unittest.TestCase):
    def test_extract_iso_date_and_xlsx_core_xml_date(self) -> None:
        self.assertEqual(extract_iso_date("age_latest.xlsx"), "")
        self.assertEqual(extract_iso_date("Price_23.12.2026.xlsx"), "2026-12-23")
        self.assertEqual(extract_iso_date("r23_2026-12-23.xls"), "2026-12-23")

        raw = _make_sample_age_xlsx("2026-12-23T09:15:00Z")
        self.assertEqual(extract_xlsx_date(raw, fallback_date="age_latest.xlsx"), "2026-12-23")

        items = parse_age_xlsx(raw, file_date="age_latest.xlsx")
        self.assertEqual(len(items), 2)
        self.assertTrue(all(p.date == "2026-12-23" for p in items))

        with tempfile.TemporaryDirectory() as tmp:
            st = CatalogStore(state_path=os.path.join(tmp, "state.json"))
            st.set_source_products("age_xlsx", items, "2026-12-25 12:00 UTC")
            rep = st.freshness_report()["age_xlsx"]
            self.assertEqual(rep["latest_date"], "2026-12-23")
            self.assertNotEqual(rep["latest_date"], "nomaʼlum")
            self.assertIsNotNone(rep["age_days"])

    def test_build_info_and_dynamic_bot_status_text(self) -> None:
        old_sha = os.environ.get("RAILWAY_GIT_COMMIT_SHA")
        old_branch = os.environ.get("RAILWAY_GIT_BRANCH")
        old_dep = os.environ.get("DEPLOYED_AT")
        try:
            os.environ["RAILWAY_GIT_COMMIT_SHA"] = "abcdef1234567890"
            os.environ["RAILWAY_GIT_BRANCH"] = "main"
            os.environ["DEPLOYED_AT"] = "2026-12-25T17:30:00Z"
            info = bot.get_build_info(force_refresh=True)
            self.assertEqual(info["version"], "7.0.0")
            self.assertEqual(info["commit_short"], "abcdef1")
            self.assertEqual(info["branch"], "main")
            self.assertIn("2026-12-25 22:30 UZT", info["deployed_at_uzt"])

            status_txt = bot.format_bot_status_text()
            self.assertIn("AIDelcom V7", status_txt)
            self.assertIn("v7.0.0", status_txt)
            self.assertIn("abcdef1", status_txt)
            self.assertIn("2026-12-25 22:30 UZT", status_txt)
            self.assertNotIn("AIDelcom V5", status_txt)
        finally:
            if old_sha is None:
                os.environ.pop("RAILWAY_GIT_COMMIT_SHA", None)
            else:
                os.environ["RAILWAY_GIT_COMMIT_SHA"] = old_sha
            if old_branch is None:
                os.environ.pop("RAILWAY_GIT_BRANCH", None)
            else:
                os.environ["RAILWAY_GIT_BRANCH"] = old_branch
            if old_dep is None:
                os.environ.pop("DEPLOYED_AT", None)
            else:
                os.environ["DEPLOYED_AT"] = old_dep
            bot.get_build_info(force_refresh=True)

    def test_backfill_age_xlsx_date_preserves_products(self) -> None:
        orig_items = list(bot.store.by_source.get("age_xlsx", []))
        orig_data_dir = bot.DATA_DIR
        with tempfile.TemporaryDirectory() as tmp:
            try:
                bot.DATA_DIR = tmp
                p1 = Product("A1", "RTX 5060", "Zotac", "RTX5060", "", 345, "USD", "Bor", "Age Computers", "Opt", "age_latest.xlsx", "")
                p2 = Product("A2", "i5-12400F", "Intel", "i5-12400F", "", 110, "USD", "Bor", "Age Computers", "Opt", "", "")
                bot.store.by_source["age_xlsx"] = [p1, p2]
                self.assertEqual(bot.store.freshness_report()["age_xlsx"]["latest_date"], "nomaʼlum")

                changed = bot._backfill_age_xlsx_date("2026-12-24", filename="Price.xlsx", file_hash="abc", msg_id=29251)
                self.assertTrue(changed)
                self.assertEqual(len(bot.store.by_source["age_xlsx"]), 2)
                self.assertEqual(bot.store.freshness_report()["age_xlsx"]["latest_date"], "2026-12-24")
                self.assertTrue(os.path.exists(os.path.join(tmp, "age_meta.json")))
            finally:
                bot.store.by_source["age_xlsx"] = orig_items
                bot.DATA_DIR = orig_data_dir

    def test_v6_live_wiring_memory_discount_and_selftest(self) -> None:
        from tests.test_v6_smart_sales_pro import _build_rich_catalog

        orig_by_source = {k: list(v) for k, v in bot.store.by_source.items()}
        today = datetime.now().strftime("%Y-%m-%d")
        sid = "__test_v6_live_wiring__"
        try:
            prods = _build_rich_catalog()
            bot.store.by_source["delcom"] = [p for p in prods if p.source == "Delcom"]
            bot.store.by_source["age_xlsx"] = [p for p in prods if p.source == "Age Computers"]
            bot.store.by_source["fortpro"] = [p for p in prods if p.source == "FortPro"]
            bot.store.by_source["r23"] = [p for p in prods if p.source == "R23"]
            bot.store.by_source["age_tg"] = []
            for p in bot.store.by_source["age_xlsx"]:
                p.date = today

            async def _run() -> None:
                before_req = bot.v6_engine.zero_token.get_usage_stats()["today_requests"]
                r1 = await bot.process_smart_query(
                    "800$ ga gaming kompyuter yig'ib ber",
                    session_id=sid,
                    user_id=sid,
                    include_admin=False,
                    record_profit=False,
                )
                self.assertTrue(r1["should_reply"])
                self.assertIsNotNone(bot.v6_engine.memory.get_session(sid))

                # Targeted edit handled by V6 Smart Memory at 0 tokens
                r2 = await bot.process_smart_query(
                    "Yana 2 dona qo'sh",
                    session_id=sid,
                    user_id=sid,
                    include_admin=False,
                    record_profit=False,
                )
                self.assertTrue(r2["should_reply"])
                self.assertEqual(int(r2.get("input_tokens", 0)), 0)

                # Discount floor handled by V6 Smart Profit at 0 tokens
                r3 = await bot.process_smart_query(
                    "3% chegirma qilib bering",
                    session_id=sid,
                    user_id=sid,
                    include_admin=False,
                    record_profit=False,
                )
                self.assertTrue(r3["should_reply"])
                self.assertTrue(r3.get("is_discount"))
                self.assertEqual(int(r3.get("input_tokens", 0)), 0)

                after_req = bot.v6_engine.zero_token.get_usage_stats()["today_requests"]
                self.assertGreaterEqual(after_req, before_req + 3)

                # Live selftest function executes cleanly without leaving temp sessions
                st_res = await bot.run_v6_live_selftest(client=None, send_telegram=False)
                self.assertTrue(st_res["checks"]["age_excel_date"]["ok"])
                self.assertTrue(st_res["checks"]["v6_zero_token_search"]["ok"])
                self.assertTrue(st_res["checks"]["v6_smart_memory"]["ok"])
                self.assertTrue(st_res["checks"]["v6_smart_profit_discount"]["ok"])
                self.assertTrue(st_res["checks"]["v6_smart_tender_doc"]["ok"])
                self.assertTrue(st_res["checks"]["v6_self_healing"]["ok"])
                self.assertIsNone(bot.v6_engine.memory.get_session("__v6_live_selftest__"))

            asyncio.run(_run())
        finally:
            bot.store.chat_sessions.pop(sid, None)
            bot.v6_engine.memory.clear_session(sid)
            for k, v in orig_by_source.items():
                bot.store.by_source[k] = v


class TestV6HTTPBuildMetadataAndSafety(AioHTTPTestCase):
    async def get_client(self, server):
        from unittest.mock import patch
        self.enterContext(patch.dict("os.environ", ADMIN_PIN="fixture-admin"))
        client = await super().get_client(server)
        client.session.headers["X-Admin-Pin"] = "fixture-admin"
        return client

    async def get_application(self):
        return bot.build_web_app(client=None)

    async def test_health_exposes_build_info_and_document_handles_bad_json(self) -> None:
        resp = await self.client.get("/health")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertEqual(data["version"], "7.0.0")
        self.assertIn("build_info", data)
        self.assertIn("commit_id", data)
        self.assertIn("deployed_at", data)
        self.assertEqual(data["build_info"]["version"], "7.0.0")

        # Empty/invalid JSON on /api/v1/document returns 400 (never 500)
        r_doc = await self.client.post("/api/v1/document", data=b"")
        self.assertEqual(r_doc.status, 400)

        # Dashboard also exposes build_info
        r_dash = await self.client.get("/api/v6/admin/dashboard")
        self.assertEqual(r_dash.status, 200)
        d_dash = await r_dash.json()
        self.assertIn("build_info", d_dash)


if __name__ == "__main__":
    unittest.main()
