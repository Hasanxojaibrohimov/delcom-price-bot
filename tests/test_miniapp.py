"""Automated tests for Aidelcom Mini App backend engine, API, and Admin routes."""

import asyncio
import os
import tempfile
import unittest

from aiohttp.test_utils import AioHTTPTestCase
from aiohttp import web

from catalog import CatalogStore, Product
from miniapp_db import (
    MiniAppStorage,
    build_auto_presets,
    build_catalog_items,
    check_build_compatibility,
    classify_product,
    extract_specs,
)
from miniapp_routes import MiniAppContext, register_miniapp_routes


def _sample_products():
    return [
        Product("i5-12400F", "Intel-Core i5 - 12400F, 2.7 GHz, LGA1700", "Intel", "i5-12400F", "", 110, "USD", "Bor", "Age Computers", "Opt", "2026-12-20", ""),
        Product("i3-12100", "Intel-Core i3 - 12100, 3.3 GHz, LGA1700", "Intel", "i3-12100", "", 105, "USD", "Bor", "Age Computers", "Opt", "2026-12-20", ""),
        Product("7800X3D", "AMD Ryzen 7 7800X3D AM5", "AMD", "7800X3D", "", 380, "USD", "Bor", "Age Computers", "Opt", "2026-12-20", ""),
        Product("MB-B760-D4", "MB Gigabyte B760M H DDR4 LGA1700", "Gigabyte", "B760M", "", 80, "USD", "Bor", "Age Computers", "Opt", "2026-12-20", ""),
        Product("MB-B650-D5", "MB MSI PRO B650M-P AM5 DDR5", "MSI", "B650M", "", 140, "USD", "Bor", "Age Computers", "Opt", "2026-12-20", ""),
        Product("RAM-D4", "Kingston DDR4 16GB 3200MHz", "Kingston", "DDR4-16", "", 36, "USD", "Bor", "Age Computers", "Opt", "2026-12-20", ""),
        Product("RAM-D5", "Adata DDR5 16GB 5600MHz", "Adata", "DDR5-16", "", 68, "USD", "Bor", "Age Computers", "Opt", "2026-12-20", ""),
        Product("RAM-SO", "Adata DDR5 16GB 5600MHz SODIM", "Adata", "SODIM", "", 62, "USD", "Bor", "Age Computers", "Opt", "2026-12-20", ""),
        Product("SSD-1TB", "SSD M.2 Kingston 1TB NVMe NV3", "Kingston", "NV3", "", 60, "USD", "Bor", "Age Computers", "Opt", "2026-12-20", ""),
        Product("GPU-5060", "Zotac 8GB GeForce RTX5060 TWIN EDGE", "Zotac", "RTX5060", "", 380, "USD", "Bor", "Age Computers", "Opt", "2026-12-20", ""),
        Product("PSU-450", "Deepcool PF450 450W 80+", "Deepcool", "PF450", "", 34, "USD", "Bor", "Age Computers", "Opt", "2026-12-20", ""),
        Product("PSU-750", "Deepcool PQ750G 750W 80+ Gold", "Deepcool", "PQ750G", "", 85, "USD", "Bor", "Age Computers", "Opt", "2026-12-20", ""),
        Product("COOL-AG400", "Кулер Deepcool AG400 Black", "Deepcool", "AG400", "", 22, "USD", "Bor", "Age Computers", "Opt", "2026-12-20", ""),
        Product("CASE-CC550", "Корпус Deepcool CC550 4F", "Deepcool", "CC550", "", 35, "USD", "Bor", "Delcom", "Opt", "2026-12-20", ""),
        Product("LAP-1", "Acer Gadget E10 (AMD Ryzen 5-3500/ DDR4 8GB/ SSD 256GB/ 15.6 FHD)", "Acer", "E10", "", 380, "USD", "Bor", "Age Computers", "Opt", "2026-12-20", ""),
    ]


class TestMiniAppDomain(unittest.TestCase):
    def test_classification_and_specs(self):
        self.assertEqual(classify_product("Intel-Core i5 - 12400F, LGA1700"), "cpu")
        self.assertEqual(classify_product("MB Gigabyte B760M H DDR4 LGA1700"), "mb")
        self.assertEqual(classify_product("Водяной кулер Deepcool LQ360 ULTRA White ARGB"), "cooler")
        self.assertEqual(classify_product("Acer Gadget E10 (AMD Ryzen 5-3500/ DDR4 8GB/ SSD 256GB)"), "laptop")
        self.assertEqual(extract_specs("Adata DDR5 16GB 5600MHz SODIM", "ram")["form_factor"], "SODIMM")

    def test_compatibility_detects_socket_and_ram_mismatch(self):
        cpu_am5 = {"specs": extract_specs("AMD Ryzen 7 7800X3D AM5", "cpu")}
        mb_1700 = {"specs": extract_specs("MB Gigabyte B760M H DDR4 LGA1700", "mb")}
        ram_d5 = {"specs": extract_specs("Adata DDR5 16GB 5600MHz", "ram")}
        res = check_build_compatibility({"cpu": cpu_am5, "mb": mb_1700, "ram": ram_d5})
        self.assertFalse(res["compatible"])
        self.assertEqual(res["status"], "error")
        self.assertGreaterEqual(len(res["issues"]), 2)


class TestMiniAppAPI(AioHTTPTestCase):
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
        self.store.set_source_products("age_xlsx", _sample_products(), "now")
        self.storage = MiniAppStorage(db_path=os.path.join(self.tmpdir.name, "miniapp.db"))
        app = web.Application()
        self.ctx = MiniAppContext(store=self.store, storage=self.storage, tg_client=None)
        register_miniapp_routes(app, self.ctx)
        return app

    async def tearDownAsync(self):
        await super().tearDownAsync()
        self.tmpdir.cleanup()

    async def test_bootstrap_and_supplier_hidden(self):
        resp = await self.client.get("/api/miniapp/bootstrap")
        self.assertEqual(resp.status, 200)
        data = await resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["presets"]), 4)
        # Ensure supplier names are never exposed in public payload
        raw = await resp.text()
        self.assertNotIn("Age Computers", raw)
        self.assertNotIn("FortPro", raw)

    async def test_order_lifecycle_and_admin_controls(self):
        boot = await (await self.client.get("/api/miniapp/bootstrap")).json()
        first_cpu = boot["builder_pool"]["cpu"][0]

        # Reject invalid phone
        bad = await self.client.post("/api/miniapp/orders", json={"phone": "123", "items": [{"id": first_cpu["id"], "qty": 1}]})
        self.assertEqual(bad.status, 400)

        # Create valid order
        ok = await self.client.post(
            "/api/miniapp/orders",
            json={
                "phone": "+998901234567",
                "customer_name": "Ali",
                "client_token": "tok_1",
                "items": [{"id": first_cpu["id"], "qty": 2}],
            },
        )
        self.assertEqual(ok.status, 201)
        order = (await ok.json())["order"]
        self.assertTrue(order["order_no"].startswith("AD-"))
        self.assertEqual(order["total_uzs"], first_cpu["price_uzs"] * 2)

        # Customer sees own order
        mine = await (await self.client.get("/api/miniapp/orders?client_token=tok_1")).json()
        self.assertEqual(len(mine["orders"]), 1)

        # Admin updates order status
        upd = await self.client.patch(f"/api/admin/orders/{order['id']}", json={"status": "accepted"})
        self.assertEqual(upd.status, 200)
        self.assertEqual((await upd.json())["order"]["status"], "accepted")

        # Admin updates USD rate and it reflects live in store
        st_upd = await self.client.patch("/api/admin/settings", json={"usd_rate": 12500, "markup_percent": 12})
        self.assertEqual(st_upd.status, 200)
        self.assertEqual(self.store.usd_rate, 12500.0)
        self.assertEqual(self.store.markup_percent, 12.0)


if __name__ == "__main__":
    unittest.main()
