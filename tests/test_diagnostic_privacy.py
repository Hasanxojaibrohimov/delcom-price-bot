from unittest.mock import patch

from aiohttp.test_utils import AioHTTPTestCase

import bot


class DiagnosticAccess(AioHTTPTestCase):
    async def get_application(self):
        self.enterContext(patch.dict("os.environ", ADMIN_PIN=""))
        self.enterContext(patch.object(bot, "BOT_API_KEY", "fixture-key"))
        return bot.build_web_app()

    async def test_public_status_has_no_business_fields_or_side_effects(self):
        with patch.object(bot, "run_search_health_probe", side_effect=AssertionError):
            for headers in ({}, {"X-API-Key": "wrong"}, {"X-Admin-Pin": "wrong"}):
                res = await self.client.get("/health?probe_telegram=1", headers=headers)
                self.assertEqual(res.status, 200)
                self.assertEqual(set(await res.json()), {"ok", "version", "commit_id"})
                self.assertIn("no-store", res.headers["Cache-Control"])
        for path in ("/api/v6/admin/dashboard", "/api/admin/monitoring", "/api/v6/admin/system/health"):
            self.assertEqual((await self.client.get(path)).status, 401)
        self.assertEqual((await self.client.post("/api/admin/login", json={"pin": ""})).status, 401)
        good = await self.client.get("/health", headers={"X-API-Key": "fixture-key"})
        self.assertIn("v5_cards", await good.json())
