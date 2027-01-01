"""Practical tests for AIDelcom V7: Omnigent + CrewAI + LiteLLM Free Orchestration,
20 Internal + 20 Zero-Spend External Agents (with 4 Paid-Blocked Guards),
P0/P1/P2 Audit Fixes, and RAM/Token Optimizations."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from aiohttp.test_utils import AioHTTPTestCase

import bot
from ai_router import SmartModelRouter
from antigravity_agent import AntigravityPriceAgent
from catalog import CatalogStore, Product
from smart_cache import estimate_model_cost
from v6.agent_hub import AIDelcomAgentHub
from v6.engine import AIDelcomV6Engine
from v6.free_model_pool import free_litellm_model, is_paid_provider
from v6.memory_optimizer import (
    BoundedLRUDict,
    ThreadSafeTTLMap,
    compact_json_payload,
    compact_prompt_text,
    estimate_compact_tokens,
    optimize_runtime_memory,
)
from v6.omnigent_orchestrator import OmnigentMetaHarness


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


class TestOmnigentCrewAILiteLLMAndAudit(unittest.IsolatedAsyncioTestCase):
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
        self.omnigent = OmnigentMetaHarness(
            agent_hub=self.hub,
            ai_router=self.router,
            external_registry=self.hub.external_hub,
        )
        self.hub.omnigent = self.omnigent

    def test_40_agent_mesh_counts_and_zero_paid_policy(self) -> None:
        status = self.omnigent.status()
        self.assertEqual(status["internal_agents_count"], 20)
        self.assertEqual(status["external_agents_count"], 20)
        self.assertEqual(status["external_paid_blocked_count"], 4)
        self.assertEqual(status["total_agents_mesh"], 40)
        self.assertTrue(status["policy"]["paid_tier_forbidden"])

    def test_paid_tier_blocked_across_litellm_and_cost_estimator(self) -> None:
        for paid in ("openai", "anthropic", "xai", "mistral", "deepseek", "cohere", "nvidia", "bedrock", "azure"):
            self.assertTrue(is_paid_provider(paid))
            self.assertIsNone(free_litellm_model(paid, "any-model"))
        self.assertIsNone(free_litellm_model("openrouter", "openai/gpt-4o"))
        self.assertEqual(free_litellm_model("openrouter", "openrouter/free"), "openrouter/openrouter/free")
        self.assertEqual(free_litellm_model("groq", "openai/gpt-oss-20b"), "groq/openai/gpt-oss-20b")
        self.assertEqual(free_litellm_model("gemini", "gemini-2.0-flash-lite"), "gemini/gemini-2.0-flash-lite")
        self.assertEqual(free_litellm_model("cloudflare", "@cf/openai/gpt-oss-20b"), "cloudflare/@cf/openai/gpt-oss-20b")
        self.assertEqual(free_litellm_model("ollama", "qwen2.5:7b"), "ollama/qwen2.5:7b")

        self.assertEqual(estimate_model_cost("openrouter/free", 5000, 1000), 0.0)
        self.assertEqual(estimate_model_cost("qwen/qwen3:free", 5000, 1000), 0.0)
        self.assertEqual(estimate_model_cost("@cf/openai/gpt-oss-20b", 5000, 1000), 0.0)

    async def test_omnigent_crewai_litellm_and_external_zero_cost_workflows(self) -> None:
        # 1. All 4 CrewAI crews run cleanly with $0.00 and zero supplier leaks
        forbidden = ("delcom", "age computer", "fortpro", "buzzshop", "янгиюль")
        for crew_id, q in (
            ("sales_consultation", "RTX 5060 narxi"),
            ("pc_build", "900$ ga gaming kompyuter yigib ber"),
            ("tender_rfp", "Tender TZ:\n1. Intel Core i5-12400F\n2. Kingston DDR4 16GB"),
            ("market_intel", "holat"),
        ):
            res = await self.omnigent.orchestrate(q, mode="crewai", crew_id=crew_id, session_id="crew-1")
            self.assertTrue(res["ok"], f"Crew {crew_id} failed: {res}")
            self.assertEqual(res["harness_used"], "crewai")
            self.assertEqual(res["cost_usd"], 0.0)
            body = json.dumps(res, ensure_ascii=False).lower().replace("aidelcom", "").replace("https://example.test", "")
            for leak in forbidden:
                self.assertNotIn(leak, body, f"Crew {crew_id} leaked '{leak}'")

        # 2. All Omnigent modes (auto, litellm_free, internal, external)
        for mode in ("auto", "litellm_free", "internal", "external"):
            res = await self.omnigent.orchestrate("i5 12400F", mode=mode, session_id="omni-1")
            self.assertTrue(res["ok"], f"Mode {mode} failed: {res}")
            self.assertEqual(res["cost_usd"], 0.0)

        # 3. Paid external adapter MUST be blocked
        paid_ext = await self.omnigent.orchestrate(
            "RTX 5060", mode="external", external_agent_id="openai_paid_api"
        )
        self.assertFalse(paid_ext["ok"])
        self.assertTrue(paid_ext["result"]["blocked"])
        self.assertEqual(paid_ext["cost_usd"], 0.0)

        # 4. Paid LiteLLM completion MUST be blocked
        paid_llm = await self.omnigent.litellm.complete_free("RTX 5060", provider="anthropic", model="claude-3-5-sonnet")
        self.assertFalse(paid_llm["ok"])
        self.assertTrue(paid_llm["blocked"])
        self.assertEqual(paid_llm["cost_usd"], 0.0)

        # 5. PII redaction check
        pii_res = await self.omnigent.orchestrate("Telefonim +998901234567 RTX 5060", mode="litellm_free")
        self.assertTrue(pii_res["pii_redacted"])
        self.assertEqual(pii_res["tokens_used"], 0)

    async def test_all_20_zero_spend_external_agents_orchestrated_cleanly(self) -> None:
        zero_spend_ids = [
            aid for aid, spec in self.hub.external_hub.specs.items()
            if not str(spec.free_policy).startswith("paid")
        ]
        self.assertEqual(len(zero_spend_ids), 20)
        for aid in zero_spend_ids:
            res = await self.omnigent.orchestrate(
                "RTX 5060", mode="external", external_agent_id=aid, session_id="ext-check"
            )
            self.assertTrue(res["ok"], f"External agent {aid} failed: {res}")
            self.assertEqual(res["cost_usd"], 0.0)

    async def test_internal_agents_malformed_args_resilience(self) -> None:
        self.assertTrue((await self.hub.run_agent("price_lookup", {"query": "RTX 5060", "limit": "bad"}))["ok"])
        self.assertTrue((await self.hub.run_agent("stock_verifier", {"query": "RTX 5060", "qty": "bad"}))["ok"])
        bad_pc = await self.hub.run_agent("pc_builder", {"budget_usd": "not_a_number"})
        self.assertFalse(bad_pc["ok"])
        self.assertEqual(bad_pc["error"], "invalid_budget_usd")

    def test_ram_and_token_optimizations(self) -> None:
        lru = BoundedLRUDict(maxsize=5)
        for i in range(20):
            lru[f"k{i}"] = i
        self.assertEqual(len(lru), 5)
        self.assertNotIn("k0", lru)
        self.assertIn("k19", lru)

        for i in range(450):
            self.store.chat_sessions[f"s{i}"] = []
        self.assertLessEqual(len(self.store.chat_sessions), 400)

        ttl = ThreadSafeTTLMap(maxsize=10, ttl_seconds=10.0)
        ttl[1] = time.time() - 50.0
        ttl[2] = time.time()
        self.assertEqual(ttl.get(1, 0.0), 0.0)
        self.assertGreater(ttl.get(2, 0.0), 0.0)

        verbose = "RTX   5060   narxi   " + ("   extra   spaces   " * 100)
        compacted = compact_prompt_text(verbose, max_chars=120)
        self.assertLessEqual(len(compacted), 120)
        self.assertLess(estimate_compact_tokens(compacted), estimate_compact_tokens(verbose))
        self.assertLessEqual(len(compact_json_payload({"items": [{"name": "A" * 500}]}, max_chars=100)), 100)

        cd = {("groq", "m1"): time.monotonic() - 10.0, ("groq", "m2"): time.monotonic() + 60.0}
        opt = optimize_runtime_memory(cooldown_map=cd, ttl_maps=[ttl])
        self.assertEqual(opt["pruned_entries"], 1)
        self.assertNotIn(("groq", "m1"), cd)
        self.assertIn(("groq", "m2"), cd)


class TestV7OmnigentAndAuditHTTP(AioHTTPTestCase):
    async def get_client(self, server):
        self.enterContext(patch.dict("os.environ", ADMIN_PIN="audit-pin"))
        client = await super().get_client(server)
        client.session.headers["X-Admin-Pin"] = "audit-pin"
        return client

    async def get_application(self):
        return bot.build_web_app(client=None)

    async def test_omnigent_http_endpoints_and_p0_audit_guards(self) -> None:
        r_st = await self.client.get("/api/v1/orchestrate/status")
        self.assertEqual(r_st.status, 200)
        d_st = await r_st.json()
        self.assertEqual(d_st["internal_agents_count"], 20)
        self.assertEqual(d_st["external_agents_count"], 20)
        self.assertEqual(d_st["total_agents_mesh"], 40)
        self.assertTrue(d_st["policy"]["paid_tier_forbidden"])

        r_orch = await self.client.post("/api/v1/orchestrate", json={"text": "RTX 5060", "mode": "crewai"})
        self.assertEqual(r_orch.status, 200)
        d_orch = await r_orch.json()
        self.assertTrue(d_orch["ok"])
        self.assertEqual(d_orch["harness_used"], "crewai")
        self.assertEqual(d_orch["cost_usd"], 0.0)

        # Invalid JSON on public quote -> 400 (not 500)
        r_bad = await self.client.post("/api/v1/quote", data="not-json", headers={"Content-Type": "application/json"})
        self.assertEqual(r_bad.status, 400)

        # Invalid tender ID -> 400 (not 500)
        r_tid = await self.client.get("/api/v6/admin/tenders/not_an_int")
        self.assertEqual(r_tid.status, 400)

        # Authenticated business endpoints have private no-store & NO wildcard CORS
        r_priv = await self.client.get("/api/profit")
        self.assertIn("no-store", r_priv.headers.get("Cache-Control", ""))
        self.assertNotIn("Access-Control-Allow-Origin", r_priv.headers)


if __name__ == "__main__":
    unittest.main()
