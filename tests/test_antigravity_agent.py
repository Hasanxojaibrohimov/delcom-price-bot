"""Automated tests for Google Antigravity SDK AI-Agent integration with AIDelcom."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import antigravity_agent as ag_mod
import bot
from catalog import CatalogStore, Product
from tg_bot_api import TelegramBotAPIRunner


def _build_test_store(tmpdir: str) -> CatalogStore:
    store = CatalogStore(state_path=os.path.join(tmpdir, "state.json"))
    store.usd_rate = 12500.0
    store.markup_percent = 10.0
    store.auto_reply_enabled = True
    store.set_source_products(
        "age_xlsx",
        [
            Product(
                "INT-12400F",
                "Intel Core i5-12400F LGA1700 Age Computers",
                "Intel",
                "i5-12400F",
                "6C/12T",
                110.0,
                "USD",
                "Bor",
                "Age Computers",
                "Opt",
                "2026-12-30",
                "",
            ),
            Product(
                "ZOT-5060",
                "Zotac GeForce RTX 5060 8GB Twin Edge",
                "Zotac",
                "RTX5060",
                "8GB GDDR7",
                380.0,
                "USD",
                "Bor",
                "Delcom",
                "Opt",
                "2026-12-30",
                "",
            ),
            Product(
                "TPL-WR841N",
                "TP-Link TL-WR841N Wi-Fi Router 300Mbps",
                "TP-Link",
                "TL-WR841N",
                "300Mbps",
                16.0,
                "USD",
                "Bor",
                "FortPro",
                "Opt",
                "2026-12-30",
                "",
            ),
        ],
        "2026-12-30",
    )
    return store


class _FakeResponse:
    def __init__(self, data=None, text="") -> None:
        self._data = data
        self._text = text

    async def structured_output(self):
        return self._data

    async def text(self):
        return self._text


class _FakeAgentCM:
    captured_configs = []
    next_response = None

    def __init__(self, config=None) -> None:
        self.config = config
        _FakeAgentCM.captured_configs.append(config)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def chat(self, prompt: str):
        return _FakeAgentCM.next_response


class TestAntigravityPriceAgent(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.store = _build_test_store(self.tmpdir.name)
        _FakeAgentCM.captured_configs.clear()

    def test_catalog_tools_return_marked_up_prices_without_supplier_leaks(self) -> None:
        tools = {fn.__name__: fn for fn in ag_mod.build_catalog_tools(self.store)}
        self.assertIn("search_catalog_prices", tools)
        self.assertIn("calculate_markup_price", tools)
        self.assertIn("check_product_analogs", tools)

        search_json = json.loads(tools["search_catalog_prices"]("i5 12400F", limit=3))
        self.assertGreaterEqual(search_json["count"], 1)
        first = search_json["items"][0]
        self.assertIn("12400F", first["name"])
        self.assertNotIn("age computers", first["name"].lower())
        self.assertGreater(first["price_uzs"], 0)

        calc_json = json.loads(tools["calculate_markup_price"](100.0, "USD"))
        self.assertTrue(calc_json["ok"])
        self.assertEqual(calc_json["sell_usd"], 110.0)
        self.assertEqual(calc_json["sell_uzs"], 1375000)

    def test_respects_local_only_and_pii_filters(self) -> None:
        with patch.dict(os.environ, {"V7_LOCAL_ONLY": "1", "ANTIGRAVITY_AGENT_ENABLED": "1", "GEMINI_API_KEY": "fake"}):
            agent = ag_mod.AntigravityPriceAgent(store=self.store)
            self.assertFalse(agent.is_available())

        self.assertTrue(ag_mod.contains_sensitive_pii("Menga +998 90 123 45 67 ga yozing"))
        self.assertTrue(ag_mod.contains_sensitive_pii("Email: test@example.com"))
        self.assertFalse(ag_mod.contains_sensitive_pii("ay5 12400f necha pul?"))

    def test_sanitize_agent_reply_strips_all_supplier_artifacts(self) -> None:
        dirty = "Delcom va Age Computers omborida (FortPro Янгиюль, https://t.me/delcomuz/55) RTX 5060 — 5 225 000 so'm"
        clean = ag_mod.sanitize_agent_reply(dirty)
        for bad in ("delcom", "age computers", "fortpro", "янгиюль", "t.me/"):
            self.assertNotIn(bad, clean.lower())
        self.assertIn("RTX 5060", clean)

    async def test_antigravity_sdk_structured_output_and_config_rules(self) -> None:
        fake_types = SimpleNamespace(
            TemplatedSystemInstructions=lambda identity: {"identity": identity},
            BudgetConfig=lambda **kw: dict(kw),
        )
        _FakeAgentCM.next_response = _FakeResponse(
            data={
                "intent": "price_lookup",
                "normalized_queries": ["Intel Core i5-12400F"],
                "matched_skus": ["INT-12400F"],
                "needs_clarification": False,
                "reply_text": "• Intel Core i5-12400F (Delcom)\n💰 Narxi: 1 513 000 so'm",
            }
        )

        with (
            patch.dict(os.environ, {"V7_LOCAL_ONLY": "0"}, clear=False),
            patch.object(ag_mod, "ANTIGRAVITY_SDK_AVAILABLE", True),
            patch.object(ag_mod, "Agent", _FakeAgentCM),
            patch.object(ag_mod, "LocalAgentConfig", lambda **kw: dict(kw)),
            patch.object(ag_mod, "agy_types", fake_types),
        ):
            agent = ag_mod.AntigravityPriceAgent(
                store=self.store,
                api_key="test-gemini-key",
                enabled=True,
            )
            res = await agent.answer_query("ay5 12400f necha pul boladi aka?", session_id="tg:101")

        self.assertTrue(res["ok"])
        self.assertTrue(res["should_reply"])
        self.assertEqual(res["router_provider"], "antigravity_sdk")
        self.assertIn("1 513 000 so'm", res["reply"])
        self.assertNotIn("delcom", res["reply"].lower())

        # Verify SDK configuration adheres to best practices (default model unset, tools & budget attached)
        cfg = _FakeAgentCM.captured_configs[-1]
        self.assertNotIn("model", cfg)
        self.assertEqual(len(cfg["tools"]), 3)
        self.assertEqual(cfg["response_schema"], ag_mod.AgentPriceResponse)
        self.assertEqual(cfg["budget_config"]["max_model_calls"], 4)

    async def test_telegram_bot_pipeline_integration_with_antigravity_agent(self) -> None:
        """Verify unresolved Telegram customer message escalates cleanly through process_smart_query & tg_bot_api."""
        fake_agent = ag_mod.AntigravityPriceAgent(store=self.store, api_key="k", enabled=True)
        fake_agent.is_available = lambda: True  # type: ignore[method-assign]
        fake_agent.answer_query = AsyncMock(
            return_value={
                "ok": True,
                "should_reply": True,
                "reason": "price_lookup",
                "reply": "Assalomu alaykum! Zotac GeForce RTX 5060 8GB narxi: 5 225 000 so'm.",
                "matches_count": 1,
                "router_level": 1,
                "router_provider": "antigravity_sdk",
            }
        )

        # 1) Direct process_smart_query escalation
        res = await bot.process_smart_query(
            "menga oyin uchun ertex besholti nol video karta necha somga tushadi",
            session_id="bot:9001",
            user_id="bot:9001",
            reply_on_no_match=False,
            target_store=self.store,
            target_agent=fake_agent,
        )
        self.assertTrue(res["should_reply"])
        self.assertEqual(res["router_provider"], "antigravity_sdk")
        self.assertIn("RTX 5060", res["reply"])

        # 2) TelegramBotAPIRunner (DM + Business) forwards delegated queries to smart_query_cb
        search_stub = Mock()
        search_stub.process_message.return_value = SimpleNamespace(mode="delegate_legacy")
        runner = TelegramBotAPIRunner(
            store=self.store,
            storage=Mock(),
            cards_db=Mock(),
            search_engine=search_stub,
            smart_query_cb=AsyncMock(return_value=res),
        )
        runner._api_call = AsyncMock()

        msg = {
            "chat": {"id": 9001, "type": "private"},
            "from": {"id": 9001, "is_bot": False},
            "business_connection_id": "biz_live_1",
            "text": "ertex besholti nol qancha",
        }
        await runner._handle_message(None, "tok", msg, is_business=True)
        runner._api_call.assert_awaited_once()
        method = runner._api_call.await_args.args[2]
        payload = runner._api_call.await_args.args[3]
        self.assertEqual(method, "sendMessage")
        self.assertEqual(payload["business_connection_id"], "biz_live_1")
        self.assertIn("RTX 5060", payload["text"])


if __name__ == "__main__":
    unittest.main()
