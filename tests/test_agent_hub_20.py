"""Automated tests for AIDelcom's 20-Agent Hub, MCP JSON-RPC 2.0 Server, and A2A Card."""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from aiohttp.test_utils import AioHTTPTestCase

import bot
from ai_router import SmartModelRouter
from antigravity_agent import AntigravityPriceAgent
from catalog import CatalogStore, Product
from v6.agent_hub import AIDelcomAgentHub
from v6.engine import AIDelcomV6Engine


def _sample_products():
    return [
        Product("INT-12400F", "Intel-Core i5 - 12400F, 2.7 GHz, LGA1700 Delcom", "Intel", "i5-12400F", "6C/12T", 110, "USD", "Bor", "Delcom", "Opt", "2026-12-30", ""),
        Product("AMD-5600", "AMD Ryzen 5 5600 AM4", "AMD", "5600", "6C/12T", 105, "USD", "Bor", "Age Computers", "Opt", "2026-12-30", ""),
        Product("MB-B760", "MB Gigabyte B760M H DDR4 LGA1700", "Gigabyte", "B760M", "DDR4", 82, "USD", "Bor", "Age Computers", "Opt", "2026-12-30", ""),
        Product("RAM-16", "Kingston DDR4 16GB 3200MHz", "Kingston", "DDR4-16", "", 36, "USD", "Bor", "Age Computers", "Opt", "2026-12-30", ""),
        Product("SSD-1TB", "SSD M.2 Kingston 1TB NVMe NV3", "Kingston", "NV3", "", 60, "USD", "Bor", "Age Computers", "Opt", "2026-12-30", ""),
        Product("GPU-5060", "Zotac 8GB GeForce RTX5060 TWIN EDGE FortPro", "Zotac", "RTX5060", "GDDR7", 380, "USD", "Bor", "FortPro", "Opt", "2026-12-30", ""),
        Product("PSU-650", "Deepcool PF650 650W 80+", "Deepcool", "PF650", "", 52, "USD", "Bor", "Age Computers", "Opt", "2026-12-30", ""),
        Product("COOL-AG400", "Кулер Deepcool AG400 Black", "Deepcool", "AG400", "", 22, "USD", "Bor", "Delcom", "Opt", "2026-12-30", ""),
        Product("CASE-CC550", "Корпус Deepcool CC550 4F", "Deepcool", "CC550", "", 38, "USD", "Bor", "Delcom", "Opt", "2026-12-30", ""),
    ]


class TestAgentHub20(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.store = CatalogStore(state_path=os.path.join(self.tmpdir.name, "state.json"))
        self.store.usd_rate = 12500.0
        self.store.markup_percent = 10.0
        self.store.auto_reply_enabled = True
        self.store.set_source_products("age_xlsx", _sample_products(), "2026-12-30")
        self.router = SmartModelRouter()
        self.v6 = AIDelcomV6Engine(self.store, data_dir=self.tmpdir.name, ai_switch=self.router.ai_switch)
        self.agy = AntigravityPriceAgent(store=self.store, enabled=False)
        self.hub = AIDelcomAgentHub(
            store=self.store,
            v6_engine=self.v6,
            ai_router=self.router,
            antigravity_agent=self.agy,
            public_base_url="https://example.test",
        )

    def test_exactly_20_agents_registered_and_telegram_summary(self) -> None:
        agents = self.hub.list_agents()
        self.assertEqual(len(agents), 20)
        ids = {a["id"] for a in agents}
        self.assertEqual(len(ids), 20)
        summary = self.hub.format_telegram_summary()
        self.assertIn("20 ta faol agent", summary)
        self.assertIn("https://example.test/mcp", summary)
        self.assertIn("https://example.test/.well-known/agent.json", summary)

    async def test_all_20_agents_execute_safely_without_supplier_leaks(self) -> None:
        sample_inputs = {
            "price_lookup": {"query": "RTX 5060"},
            "typo_fixer": {"query": "i5 12400f"},
            "pc_builder": {"budget_usd": 900, "role": "gaming"},
            "compatibility_guard": {
                "parts": {
                    "cpu": "Intel-Core i5 - 12400F LGA1700",
                    "mb": "MB Gigabyte B760M H DDR4 LGA1700",
                    "ram": "Kingston DDR4 16GB 3200MHz",
                }
            },
            "analog_finder": {"query": "RTX 4060"},
            "price_comparator": {"text": "i5 12400F vs Ryzen 5 5600"},
            "stock_verifier": {"query": "5 ta RTX 5060"},
            "upsell_advisor": {"query": "kompyuter"},
            "profit_negotiator": {"text": "arzonroq qilib bering chegirma"},
            "tender_analyst": {"text": "Intel Core i5-12400F\nKingston DDR4 16GB"},
            "document_reader": {"text": "1. Intel Core i5-12400F\n2. Zotac RTX 5060"},
            "voice_transcriber": {},
            "session_memory": {"session_id": "s1"},
            "demand_tracker": {"query": "RTX 5090 Ti Ultra"},
            "price_watcher": {},
            "crm_profiler": {},
            "proposal_exporter": {"session_id": "s1"},
            "specs_extractor": {"query": "MB Gigabyte B760M H DDR4 LGA1700"},
            "antigravity_consultant": {"text": "i5 12400f narxi"},
            "system_guardian": {},
        }
        self.assertEqual(set(sample_inputs.keys()), set(self.hub.agents.keys()))

        forbidden = ("delcom", "age computer", "fortpro", "buzzshop", "янгиюль")
        for agent_id, payload in sample_inputs.items():
            res = await self.hub.run_agent(agent_id, payload, session_id="s1", include_admin=False)
            self.assertTrue(res.get("ok"), f"Agent {agent_id} failed: {res}")
            self.assertEqual(res.get("agent_id"), agent_id)
            serialized = json.dumps(res, ensure_ascii=False).lower()
            # Exclude our own endpoint URL / product brand metadata check on non-URL text
            cleaned_for_check = serialized.replace("https://example.test", "").replace("aidelcom", "")
            for leak in forbidden:
                self.assertNotIn(leak, cleaned_for_check, f"Agent {agent_id} leaked supplier '{leak}': {res}")

    async def test_multi_agent_dispatcher_routing(self) -> None:
        self.assertEqual(self.hub.pick_agent_for_text("RTX 5060 vs RTX 4060"), "price_comparator")
        self.assertEqual(self.hub.pick_agent_for_text("800$ ga gaming kompyuter yigib ber"), "pc_builder")
        self.assertEqual(self.hub.pick_agent_for_text("RTX 4060 o'rniga analog bormi"), "analog_finder")
        self.assertEqual(self.hub.pick_agent_for_text("LGA1700 soket mos keladimi"), "compatibility_guard")
        self.assertEqual(self.hub.pick_agent_for_text("Tender TZ 10 ta kompyuter"), "tender_analyst")
        self.assertEqual(self.hub.pick_agent_for_text("chegirma qilib bering skidka"), "profit_negotiator")

        disp = await self.hub.dispatch("RTX 5060")
        self.assertTrue(disp.get("ok"))
        self.assertEqual(disp.get("agent_id"), "price_lookup")
        self.assertGreaterEqual(disp.get("count", 0), 1)

    async def test_mcp_jsonrpc_protocol_and_a2a_card(self) -> None:
        init_res = await self.hub.handle_mcp_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init_res["result"]["serverInfo"]["name"], "aidelcom-20-agents-mcp")

        tools_res = await self.hub.handle_mcp_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = tools_res["result"]["tools"]
        self.assertEqual(len(tools), 20)
        self.assertTrue(any(t["name"] == "aidelcom_price_lookup" for t in tools))

        call_res = await self.hub.handle_mcp_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "aidelcom_price_lookup", "arguments": {"query": "i5 12400F"}},
            }
        )
        self.assertFalse(call_res["result"]["isError"])
        body = json.loads(call_res["result"]["content"][0]["text"])
        self.assertGreaterEqual(body["count"], 1)

        bad_res = await self.hub.handle_mcp_jsonrpc({"jsonrpc": "2.0", "id": 4, "method": "unknown/method"})
        self.assertEqual(bad_res["error"]["code"], -32601)

        card = self.hub.build_a2a_agent_card()
        self.assertEqual(len(card["skills"]), 20)
        self.assertTrue(card["capabilities"]["mcp"])


class TestAgentHubHTTPEndpoints(AioHTTPTestCase):
    async def get_client(self, server):
        from unittest.mock import patch
        self.enterContext(patch.dict("os.environ", ADMIN_PIN="fixture-admin"))
        client = await super().get_client(server)
        client.session.headers["X-Admin-Pin"] = "fixture-admin"
        return client

    async def get_application(self):
        return bot.build_web_app(client=None)

    async def test_http_agents_mcp_and_a2a_routes(self) -> None:
        r_list = await self.client.get("/api/v1/agents")
        self.assertEqual(r_list.status, 200)
        d_list = await r_list.json()
        self.assertEqual(d_list["total_agents"], 20)
        self.assertEqual(len(d_list["agents"]), 20)

        r_card = await self.client.get("/.well-known/agent.json")
        self.assertEqual(r_card.status, 200)
        d_card = await r_card.json()
        self.assertEqual(len(d_card["skills"]), 20)

        r_mcp = await self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 10, "method": "tools/list"})
        self.assertEqual(r_mcp.status, 200)
        d_mcp = await r_mcp.json()
        self.assertEqual(len(d_mcp["result"]["tools"]), 20)

        r_run = await self.client.post("/api/v1/agents/system_guardian/run", json={})
        self.assertEqual(r_run.status, 200)
        d_run = await r_run.json()
        self.assertEqual(d_run["agents_connected"], 20)

        r_404 = await self.client.post("/api/v1/agents/does_not_exist/run", json={})
        self.assertEqual(r_404.status, 404)

        r_health = await self.client.get("/health")
        self.assertEqual(r_health.status, 200)
        d_health = await r_health.json()
        self.assertEqual(d_health["agents_hub"]["total_agents"], 20)


if __name__ == "__main__":
    unittest.main()
